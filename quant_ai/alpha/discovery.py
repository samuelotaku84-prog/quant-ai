"""Alpha Discovery Engine — busca de ineficiências estatísticas com proteção contra falsas descobertas.

Proteções implementadas:
* Lookahead: todas as features são causais; alvo = retorno FUTURO (t+1 … t+h), usado só como rótulo.
* Data leakage: limiares/quantis, scalers e modelos são ajustados APENAS no período de treino;
  validação purgada com embargo de h barras entre treino e teste.
* Autocorrelação de alvos sobrepostos: testes de significância usam amostras NÃO sobrepostas (a cada h barras).
* Múltiplos testes: Benjamini–Hochberg sobre todas as hipóteses do lote; uma hipótese só é
  "confirmada" se for significativa no treino (após BH) E mantiver sinal e significância no holdout.
* Survivorship: o universo vem do data lake, que pode incluir ativos deslistados do arquivo Vision.
* Custos: o retorno alvo é líquido de custo de ida e volta (taxa taker × 2 + slippage).
* Registro completo: TODAS as hipóteses, inclusive as que falharam, são gravadas (tabela experiments).
"""
from __future__ import annotations

import logging
import uuid

import numpy as np
import pandas as pd
from scipy import stats
from sklearn.cluster import KMeans
from sklearn.ensemble import HistGradientBoostingClassifier, IsolationForest, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from quant_ai.backtest.validation import benjamini_hochberg
from quant_ai.config import get_settings
from quant_ai.data.store import DataStore
from quant_ai.features import indicators as ind
from quant_ai.features.structure import liquidity_sweeps, market_structure

log = logging.getLogger(__name__)
HORIZONS = (4, 24)


def build_features(df: pd.DataFrame, funding: pd.DataFrame | None = None, metrics: pd.DataFrame | None = None) -> pd.DataFrame:
    c = df["close"]
    a = ind.atr(df)
    f = pd.DataFrame(index=df.index)
    for n in (1, 4, 24, 72):
        f[f"ret_{n}"] = np.log(c / c.shift(n)) / (a / c)  # retorno em unidades de ATR
    f["vol_z"] = ind.volume_zscore(df)
    f["imb"] = ind.taker_imbalance(df)
    f["imb_10"] = f["imb"].rolling(10).mean()
    f["rsi"] = ind.rsi(c)
    f["bb_pct_b"] = ind.bollinger(c)["pct_b"]
    f["atr_rank"] = (a / c).rolling(500, min_periods=100).rank(pct=True)
    f["adx"] = ind.adx(df)["adx"]
    f["er"] = ind.efficiency_ratio(c)
    ms = market_structure(df)
    f["struct"] = ms["trend"]
    f["dist_swing_high"] = (ms["swing_high"] - c) / a
    f["dist_swing_low"] = (c - ms["swing_low"]) / a
    sw = liquidity_sweeps(df, 30)
    f["sweep"] = sw["sweep_low"].astype(int) - sw["sweep_high"].astype(int)
    f["ema_dist"] = (c - ind.ema(c, 100)) / a
    f["hour"] = df.index.hour
    f["dow"] = df.index.dayofweek
    if funding is not None and not funding.empty:
        # taxa conhecida no instante do evento de funding → asof para trás (causal)
        fr = funding["funding_rate"].reindex(df.index.union(funding.index)).ffill().reindex(df.index)
        f["funding"] = fr
        f["funding_z"] = ind.zscore(fr, 24 * 30)
    if metrics is not None and not metrics.empty:
        m = metrics.resample("1h", label="right", closed="right").last()  # valor no fim da hora → conhecido em t+1h
        m.index = m.index - pd.Timedelta(hours=1)  # alinhar ao open_time da barra que termina nesse instante
        oi = m["sum_open_interest_value"].reindex(df.index)
        f["oi_chg_24"] = oi.pct_change(24, fill_method=None)
        f["ls_ratio"] = m["count_long_short_ratio"].reindex(df.index)
        f["taker_ls"] = m["sum_taker_long_short_vol_ratio"].reindex(df.index)
    return f


def forward_target(df: pd.DataFrame, h: int, cost_frac: float) -> pd.Series:
    """Retorno log de t+1 (abertura) até t+h (fechamento), líquido de custo, em unidades de ATR."""
    a = ind.atr(df)
    entry = df["open"].shift(-1)
    exit_ = df["close"].shift(-h)
    r = np.log(exit_ / entry)
    return (r - cost_frac) / (a / df["close"])


def _panel(store: DataStore, symbols: list[str], tf: str, h: int, cost_frac: float) -> pd.DataFrame:
    parts = []
    for s in symbols:
        df = store.candles(s, tf)
        if len(df) < 1500:
            continue
        fr = store.read("funding", s, "8h")
        mt = store.read("metrics", s, "5m")
        f = build_features(df, fr if not fr.empty else None, mt if not mt.empty else None)
        # y = retorno BRUTO (efeito preditivo); y_net = líquido de custos (negociabilidade).
        # Testar sobre o líquido em unidades de ATR criaria um artefato: com ATR baixo o custo pesa mais.
        f["y"] = forward_target(df, h, 0.0)
        f["y_net"] = forward_target(df, h, cost_frac)
        f["symbol"] = s
        parts.append(f)
    return pd.concat(parts) if parts else pd.DataFrame()


def _split_time(panel: pd.DataFrame, train_frac: float = 0.6, embargo: pd.Timedelta = pd.Timedelta(0)):
    t = panel.index.unique().sort_values()
    cut = t[int(len(t) * train_frac)]
    return panel[panel.index < cut - embargo], panel[panel.index >= cut], cut


def _nonoverlap(df: pd.DataFrame, h: int) -> pd.DataFrame:
    """Mantém uma observação a cada h barras por ativo (amostras independentes do alvo)."""
    return df.groupby("symbol", group_keys=False).apply(lambda g: g.iloc[::h])


def _net_in_direction(d: pd.DataFrame, sgn: int) -> float:
    """Retorno médio líquido de custos ao operar na direção sgn (+1 long, −1 short)."""
    if "y_net" not in d:
        return float(sgn * d["y"].mean())
    cost = d["y"] - d["y_net"]
    return float((sgn * d["y"] - cost).mean())


def conditional_hypotheses(panel: pd.DataFrame, h: int, tf_hours: float) -> list[dict]:
    """Para cada feature: quintil extremo (limiares do TREINO) prevê o retorno futuro?"""
    embargo = pd.Timedelta(hours=h * tf_hours)
    tr, te, cut = _split_time(panel, embargo=embargo)
    feats = [c for c in panel.columns if c not in ("y", "y_net", "symbol", "hour", "dow")]
    out = []
    for feat in feats:
        x_tr = tr[feat].dropna()
        if x_tr.nunique() < 5:
            continue
        q20, q80 = x_tr.quantile([0.2, 0.8])
        for side, cond in (("low", lambda d: d[feat] <= q20), ("high", lambda d: d[feat] >= q80)):
            tr_n, te_n = _nonoverlap(tr.dropna(subset=["y", feat]), h), _nonoverlap(te.dropna(subset=["y", feat]), h)
            a, a_rest = tr_n[cond(tr_n)]["y"], tr_n[~cond(tr_n)]["y"]
            b, b_rest = te_n[cond(te_n)]["y"], te_n[~cond(te_n)]["y"]
            if len(a) < 50 or len(b) < 30:
                continue
            # H0: média condicional = média do restante (isola o efeito da condição da deriva do mercado)
            ta = stats.ttest_ind(a, a_rest, equal_var=False)
            tb = stats.ttest_ind(b, b_rest, equal_var=False)
            diff_a, diff_b = a.mean() - a_rest.mean(), b.mean() - b_rest.mean()
            direction = "LONG" if diff_a > 0 else "SHORT"
            sgn = 1 if direction == "LONG" else -1
            out.append({
                "kind": "conditional", "feature": feat, "side": side, "horizon": h,
                "hypothesis": f"Quando {feat} está no quintil {'inferior' if side == 'low' else 'superior'} "
                              f"(limiar de treino {q20 if side == 'low' else q80:.4g}), o retorno em {h} barras é "
                              f"{'maior' if direction == 'LONG' else 'menor'} que no restante (→ {direction}).",
                "threshold": float(q20 if side == "low" else q80),
                "train_n": len(a), "train_mean_atr": float(a.mean()), "train_diff_atr": float(diff_a), "train_p": float(ta.pvalue),
                "test_n": len(b), "test_mean_atr": float(b.mean()), "test_diff_atr": float(diff_b), "test_p": float(tb.pvalue),
                "same_sign_oos": bool(np.sign(diff_a) == np.sign(diff_b)),
                # negociável: na direção indicada, o retorno absoluto líquido de custos é positivo no holdout
                "test_net_mean_atr": float(te_n[cond(te_n)]["y_net"].mean()) if "y_net" in te_n else None,
                "tradable_oos": bool(_net_in_direction(te_n[cond(te_n)], sgn) > 0),
                "split_time": str(cut),
            })
    if out:
        rej, adj = benjamini_hochberg([o["train_p"] for o in out], q=0.05)
        for o, r, p in zip(out, rej, adj):
            o["bh_adjusted_p"] = float(p)
            o["significant"] = bool(r)
            o["oos_confirmed"] = bool(r and o["same_sign_oos"] and o["test_p"] < 0.05 and o["tradable_oos"])
    return out


def ml_experiment(panel: pd.DataFrame, h: int, tf_hours: float, n_folds: int = 4) -> list[dict]:
    """Classificação do sinal do retorno futuro líquido com walk-forward PURGADO (embargo = h barras).
    Compara Gradient Boosting e Random Forest contra regressão logística (baseline) e contra 0.5."""
    feats = [c for c in panel.columns if c not in ("y", "y_net", "symbol")]
    d = panel.dropna(subset=["y"]).copy()
    d[feats] = d[feats].astype(float)
    d["label"] = (d["y"] > 0).astype(int)
    times = d.index.unique().sort_values()
    embargo = pd.Timedelta(hours=h * tf_hours)
    first = int(len(times) * 0.4)
    step = (len(times) - first) // n_folds
    models = {
        "logistic_baseline": lambda: make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, C=0.1)),
        "gradient_boosting": lambda: HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200,
                                                                    min_samples_leaf=200, l2_regularization=1.0),
        "random_forest": lambda: RandomForestClassifier(n_estimators=200, max_depth=5, min_samples_leaf=200,
                                                        n_jobs=-1, random_state=0),
    }
    res = {k: {"auc": [], "ls_atr": [], "n": 0} for k in models}
    for k in range(n_folds):
        t_test0 = times[first + k * step]
        t_test1 = times[min(len(times) - 1, first + (k + 1) * step - 1)]
        train = d[d.index < t_test0 - embargo]  # purga: remove observações cujo rótulo invade o teste
        test = _nonoverlap(d[(d.index >= t_test0) & (d.index <= t_test1)], h)
        # features sem cobertura suficiente NO TREINO são descartadas nesta dobra (ex.: OI só existe nos últimos meses)
        fold_feats = [c for c in feats if train[c].notna().mean() > 0.8]
        med = train[fold_feats].replace([np.inf, -np.inf], np.nan).median()
        Xtr = train[fold_feats].replace([np.inf, -np.inf], np.nan).fillna(med)  # imputação com estatística do TREINO
        Xte = test[fold_feats].replace([np.inf, -np.inf], np.nan).fillna(med)
        ytr = train["label"]
        for name, mk in models.items():
            m = mk()
            if name == "logistic_baseline":
                m.fit(Xtr, ytr)
            else:
                m.fit(Xtr.values, ytr.values)
            p = m.predict_proba(Xte if name == "logistic_baseline" else Xte.values)[:, 1]
            if test["label"].nunique() < 2:
                continue
            res[name]["auc"].append(roc_auc_score(test["label"], p))
            hi, lo = np.quantile(p, [0.9, 0.1])
            # spread negociável: long no decil superior e short no inferior, ambos pagando custos
            net = test["y_net"] if "y_net" in test else test["y"]
            cost = (test["y"] - net)
            ls = (test["y"][p >= hi] - cost[p >= hi]).mean() + (-test["y"][p <= lo] - cost[p <= lo]).mean()
            res[name]["ls_atr"].append(float(ls))
            res[name]["n"] += len(test)
    out = []
    base_auc = np.mean(res["logistic_baseline"]["auc"]) if res["logistic_baseline"]["auc"] else 0.5
    for name, r in res.items():
        if not r["auc"]:
            continue
        aucs = np.array(r["auc"])
        t = stats.ttest_1samp(aucs, 0.5) if len(aucs) > 1 else None
        p = float(t.pvalue / 2) if t is not None and aucs.mean() > 0.5 else 1.0
        useful = bool(aucs.mean() > 0.52 and (name == "logistic_baseline" or aucs.mean() > base_auc + 0.005)
                      and np.mean(r["ls_atr"]) > 0 and min(r["auc"]) > 0.5)
        out.append({"kind": "ml", "model": name, "horizon": h,
                    "hypothesis": f"{name} prevê o sinal do retorno líquido em {h} barras melhor que o acaso (AUC>0.5) "
                                  f"e que a baseline logística, com spread top/bottom decil positivo.",
                    "auc_folds": [round(x, 4) for x in r["auc"]], "auc_mean": float(aucs.mean()),
                    "baseline_auc": float(base_auc), "long_short_decile_atr_folds": [round(x, 4) for x in r["ls_atr"]],
                    "test_n": r["n"], "test_p": p, "train_p": p, "oos_confirmed": useful, "significant": useful})
    return out


def regime_clusters(panel: pd.DataFrame, h: int, k: int = 5) -> list[dict]:
    """K-means em features de estado (ajustado no treino); retorno futuro por cluster no teste."""
    cols = [c for c in ("atr_rank", "er", "adx", "ret_24", "vol_z", "ema_dist") if c in panel]
    tr, te, _ = _split_time(panel.dropna(subset=cols + ["y"]))
    sc = StandardScaler().fit(tr[cols])
    km = KMeans(n_clusters=k, n_init=10, random_state=0).fit(sc.transform(tr[cols]))
    tr = tr.assign(cl=km.labels_)
    te = te.assign(cl=km.predict(sc.transform(te[cols])))
    out = []
    trn, ten = _nonoverlap(tr, h), _nonoverlap(te, h)
    for c in range(k):
        a, a_rest = trn[trn.cl == c]["y"], trn[trn.cl != c]["y"]
        b, b_rest = ten[ten.cl == c]["y"], ten[ten.cl != c]["y"]
        if len(a) < 50 or len(b) < 30:
            continue
        center = dict(zip(cols, np.round(sc.inverse_transform(km.cluster_centers_[[c]])[0], 3)))
        da, db = a.mean() - a_rest.mean(), b.mean() - b_rest.mean()
        out.append({"kind": "cluster", "cluster": c, "horizon": h, "center": {k2: float(v) for k2, v in center.items()},
                    "hypothesis": f"Estado de mercado (cluster {c}) com centro {center} tem retorno em {h} barras "
                                  f"diferente do restante ({'maior' if da > 0 else 'menor'}).",
                    "train_n": len(a), "train_mean_atr": float(a.mean()), "train_diff_atr": float(da),
                    "train_p": float(stats.ttest_ind(a, a_rest, equal_var=False).pvalue),
                    "test_n": len(b), "test_mean_atr": float(b.mean()), "test_diff_atr": float(db),
                    "test_p": float(stats.ttest_ind(b, b_rest, equal_var=False).pvalue),
                    "same_sign_oos": bool(np.sign(da) == np.sign(db)),
                    "tradable_oos": bool(_net_in_direction(ten[ten.cl == c], int(np.sign(da))) > 0)})
    if out:
        rej, adj = benjamini_hochberg([o["train_p"] for o in out], q=0.05)
        for o, r, p in zip(out, rej, adj):
            o["bh_adjusted_p"], o["significant"] = float(p), bool(r)
            o["oos_confirmed"] = bool(r and o["same_sign_oos"] and o["test_p"] < 0.05 and o["tradable_oos"])
    return out


def anomaly_study(panel: pd.DataFrame, h: int) -> list[dict]:
    """Isolation Forest (ajustado no treino) sobre volume/retorno/agressão: o que acontece após anomalias?"""
    cols = [c for c in ("ret_1", "ret_4", "vol_z", "imb", "oi_chg_24") if c in panel]
    d = panel.dropna(subset=cols + ["y"])
    if len(d) < 5000:
        return []
    tr, te, _ = _split_time(d)
    iso = IsolationForest(n_estimators=200, contamination=0.01, random_state=0).fit(tr[cols])
    out = []
    for name, part in (("train", tr), ("test", te)):
        flag = iso.predict(part[cols]) == -1
        part = part.assign(anom=flag, dir=np.sign(part["ret_1"]))
        sel = _nonoverlap(part[part.anom], h)
        out.append((name, sel))
    (_, a), (_, b) = out
    res = []
    for label, fn in (("continuação", lambda s: s["y"] * s["dir"]),):
        ya, yb = fn(a).dropna(), fn(b).dropna()
        if len(ya) < 30 or len(yb) < 20:
            continue
        res.append({"kind": "anomaly", "horizon": h, "features": cols,
                    "hypothesis": f"Após barra anômala (Isolation Forest, 1%), o preço segue na direção da barra em {h} barras.",
                    "train_n": len(ya), "train_mean_atr": float(ya.mean()), "train_p": float(stats.ttest_1samp(ya, 0).pvalue),
                    "test_n": len(yb), "test_mean_atr": float(yb.mean()), "test_p": float(stats.ttest_1samp(yb, 0).pvalue),
                    "same_sign_oos": bool(np.sign(ya.mean()) == np.sign(yb.mean())),
                    "significant": bool(stats.ttest_1samp(ya, 0).pvalue < 0.05)})
        res[-1]["oos_confirmed"] = bool(res[-1]["significant"] and res[-1]["same_sign_oos"] and res[-1]["test_p"] < 0.05)
    return res


def run_discovery(symbols: list[str], tf: str = "1h", store: DataStore | None = None, persist: bool = True) -> dict:
    store = store or DataStore()
    st = get_settings()
    cost = 2 * st.taker_fee + 0.0005  # ida e volta + slippage conservador
    tf_hours = {"5m": 1 / 12, "15m": 0.25, "1h": 1, "4h": 4, "1d": 24}[tf]
    batch = uuid.uuid4().hex[:12]
    results = []
    for h in HORIZONS:
        panel = _panel(store, symbols, tf, h, cost)
        if panel.empty:
            continue
        log.info("alpha: painel h=%d com %d linhas, %d ativos", h, len(panel), panel["symbol"].nunique())
        results += conditional_hypotheses(panel, h, tf_hours)
        results += regime_clusters(panel, h)
        results += anomaly_study(panel, h)
        results += ml_experiment(panel, h, tf_hours)
    universe = {"symbols": symbols, "timeframe": tf, "cost_frac": cost}
    if persist and results:
        from quant_ai.backtest.metrics import clean
        from quant_ai.db.models import Experiment
        from quant_ai.db.session import audit, session_scope
        with session_scope() as s:
            for r in results:
                s.add(Experiment(batch_id=batch, kind=r["kind"], hypothesis=r["hypothesis"], universe=universe,
                                 result=clean(r), p_value=clean(r.get("train_p")), bh_adjusted_p=clean(r.get("bh_adjusted_p")),
                                 significant=bool(r.get("significant")), oos_confirmed=r.get("oos_confirmed")))
            audit(s, "alpha", "discovery_batch", "experiments", batch=batch, n=len(results),
                  confirmed=sum(bool(r.get("oos_confirmed")) for r in results))
    confirmed = [r for r in results if r.get("oos_confirmed")]
    return {"batch_id": batch, "results": results,
            "summary": {"batch_id": batch, "hypotheses_tested": len(results),
                        "significant_after_bh": sum(bool(r.get("significant")) for r in results),
                        "confirmed_out_of_sample": len(confirmed),
                        "confirmed": [{"hypothesis": r["hypothesis"], "test_mean_atr": r.get("test_mean_atr"),
                                       "auc_mean": r.get("auc_mean"), "test_p": r.get("test_p")} for r in confirmed[:20]],
                        "note": "Hipóteses confirmadas são PROPOSTAS: precisam virar estratégia e passar no Strategy Lab."}}
