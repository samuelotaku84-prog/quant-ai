"""Validação estatística: IS/OOS, walk-forward, Monte Carlo, Deflated Sharpe, Benjamini–Hochberg,
análise por regime e critérios de aprovação configuráveis. Ver docs/VALIDATION.md."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from quant_ai.backtest.engine import BacktestResult, CostModel, RiskModel, run_backtest
from quant_ai.backtest.metrics import max_drawdown_r, summarize
from quant_ai.config import ROOT
from quant_ai.strategies.base import Strategy

EULER_GAMMA = 0.5772156649


# ---------------------------------------------------------------- Monte Carlo
def monte_carlo(r: np.ndarray, n_sims: int = 5000, seed: int = 11, mode: str = "bootstrap") -> dict:
    """Distribuição de resultado e drawdown (em R) reamostrando a sequência de trades.

    * bootstrap: amostra com reposição → incerteza do resultado total e do drawdown.
    * shuffle:   permuta a ordem → risco de sequência (mesmo total, drawdowns diferentes).
    """
    r = np.asarray(r, float)
    if len(r) < 5:
        return {}
    rng = np.random.default_rng(seed)
    if mode == "shuffle":
        sims = np.array([rng.permutation(r) for _ in range(n_sims)])
    else:
        sims = rng.choice(r, size=(n_sims, len(r)), replace=True)
    totals = sims.sum(axis=1)
    cum = np.concatenate([np.zeros((n_sims, 1)), np.cumsum(sims, axis=1)], axis=1)
    dds = (np.maximum.accumulate(cum, axis=1) - cum).max(axis=1)
    return {"mode": mode, "sims": n_sims,
            "total_r_p05": float(np.quantile(totals, 0.05)), "total_r_p50": float(np.median(totals)),
            "total_r_p95": float(np.quantile(totals, 0.95)), "prob_total_r_le_0": float((totals <= 0).mean()),
            "max_dd_r_p50": float(np.median(dds)), "max_dd_r_p95": float(np.quantile(dds, 0.95))}


# ---------------------------------------------------------------- Deflated Sharpe
def deflated_sharpe(sr: float, n_obs: int, skew: float, kurt: float, n_trials: int, sr_var: float | None = None) -> float:
    """Deflated Sharpe Ratio (Bailey & López de Prado, 2014). SR por observação (não anualizado).

    Probabilidade de o SR verdadeiro superar o máximo esperado entre ``n_trials`` estratégias sem
    habilidade. ``sr_var`` = variância dos SR entre as tentativas (se None, usa a variância
    assintótica do estimador)."""
    if not (np.isfinite(sr) and n_obs > 2):
        return float("nan")
    skew = 0.0 if not np.isfinite(skew) else skew
    kurt = 3.0 if not np.isfinite(kurt) else kurt
    if sr_var is None or not np.isfinite(sr_var) or sr_var <= 0:
        sr_var = (1 + 0.5 * sr * sr) / (n_obs - 1)
    n_trials = max(1, int(n_trials))
    if n_trials == 1:
        sr0 = 0.0
    else:
        sr0 = math.sqrt(sr_var) * ((1 - EULER_GAMMA) * stats.norm.ppf(1 - 1 / n_trials)
                                   + EULER_GAMMA * stats.norm.ppf(1 - 1 / (n_trials * math.e)))
    den = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if den <= 0:
        return float("nan")
    return float(stats.norm.cdf((sr - sr0) * math.sqrt(n_obs - 1) / math.sqrt(den)))


# ---------------------------------------------------------------- Benjamini–Hochberg
def benjamini_hochberg(pvals: list[float], q: float = 0.10) -> tuple[np.ndarray, np.ndarray]:
    """Controle da taxa de falsas descobertas. Retorna (rejeita_H0, p_ajustado)."""
    p = np.asarray([1.0 if (v is None or not np.isfinite(v)) else v for v in pvals], float)
    m = len(p)
    if m == 0:
        return np.array([], bool), np.array([])
    order = np.argsort(p)
    ranked = p[order] * m / np.arange(1, m + 1)
    adj = np.minimum.accumulate(ranked[::-1])[::-1].clip(max=1.0)
    out = np.empty(m)
    out[order] = adj
    return out <= q, out


# ---------------------------------------------------------------- splits
def split_is_oos(df: pd.DataFrame, oos_frac: float = 0.3) -> tuple[pd.Timestamp, pd.Timestamp]:
    cut = df.index[int(len(df) * (1 - oos_frac))]
    return df.index[0], cut


def walk_forward_windows(index: pd.DatetimeIndex, n_folds: int = 5, train_frac: float = 0.5) -> list[tuple]:
    """Janelas ancoradas no início: treino cresce, teste avança sem sobreposição.
    Retorna [(train_start, train_end, test_start, test_end)]."""
    n = len(index)
    first_test = int(n * train_frac)
    step = (n - first_test) // n_folds
    out = []
    for k in range(n_folds):
        ts = first_test + k * step
        te = n - 1 if k == n_folds - 1 else ts + step - 1
        if te - ts < 10:
            continue
        out.append((index[0], index[ts - 1], index[ts], index[te]))
    return out


def _bt(strategy: Strategy, df, sigs, symbol, costs, risk, funding, regimes, start, end) -> BacktestResult:
    """Backtest restrito a sinais em [start, end]. Os indicadores foram calculados na série inteira,
    o que é seguro porque todos são causais (verificado em tests/test_causality.py)."""
    s = sigs.copy()
    mask = (s.index < start) | (s.index > end)
    s.loc[mask, "signal"] = 0
    sub = df[df.index <= end]  # nenhuma barra após o fim da janela entra na simulação
    return run_backtest(sub, s.loc[sub.index], symbol, strategy.name, costs, risk, funding,
                        strategy.max_bars(), regimes.reindex(sub.index) if regimes is not None else None)


def walk_forward(strategy_cls, grid: list[dict], df: pd.DataFrame, symbol: str, costs: CostModel, risk: RiskModel,
                 funding=None, regimes=None, n_folds: int = 5, min_trades_train: int = 15,
                 objective: str = "expectancy_r") -> dict:
    """Walk-forward: em cada dobra escolhe os parâmetros SOMENTE pelo treino e aplica no teste seguinte.
    Os trades de teste concatenados formam a amostra fora da amostra 'honesta'."""
    sig_cache = {}
    folds, oos_trades = [], []
    for (tr_s, tr_e, te_s, te_e) in walk_forward_windows(df.index, n_folds):
        best, best_val = None, -np.inf
        for params in grid:
            key = json.dumps(params, sort_keys=True)
            if key not in sig_cache:
                sig_cache[key] = strategy_cls(**params).generate(df)
            res = _bt(strategy_cls(**params), df, sig_cache[key], symbol, costs, risk, funding, regimes, tr_s, tr_e)
            if res.n < min_trades_train:
                continue
            val = summarize(res.trades, risk.initial_equity).get(objective, -np.inf)
            if val > best_val:
                best, best_val = params, val
        if best is None:
            folds.append({"test_start": str(te_s), "test_end": str(te_e), "params": None, "trades": 0})
            continue
        key = json.dumps(best, sort_keys=True)
        test = _bt(strategy_cls(**best), df, sig_cache[key], symbol, costs, risk, funding, regimes, te_s, te_e)
        sm = summarize(test.trades, risk.initial_equity)
        folds.append({"test_start": str(te_s), "test_end": str(te_e), "params": best, "train_objective": best_val,
                      "trades": sm.get("trades", 0), "expectancy_r": sm.get("expectancy_r"),
                      "total_r": sm.get("total_r")})
        if test.n:
            oos_trades.append(test.trades)
    oos = pd.concat(oos_trades) if oos_trades else pd.DataFrame()
    with_trades = [f for f in folds if f["trades"]]
    return {"folds": folds, "oos_trades": oos,
            "oos_summary": summarize(oos, risk.initial_equity),
            "positive_fold_frac": (np.mean([f["total_r"] > 0 for f in with_trades]) if with_trades else 0.0),
            "param_stability": _param_stability([f["params"] for f in folds if f["params"]])}


def _param_stability(chosen: list[dict]) -> float:
    """Fração de dobras que escolheram o conjunto de parâmetros mais frequente (1 = estável)."""
    if not chosen:
        return 0.0
    keys = [json.dumps(c, sort_keys=True) for c in chosen]
    return max(keys.count(k) for k in set(keys)) / len(keys)


def regime_breakdown(trades: pd.DataFrame) -> dict:
    if trades.empty or "regime" not in trades or trades["regime"].isna().all():
        return {}
    g = trades.groupby("regime")["net_r"]
    return {k: {"trades": int(v.count()), "expectancy_r": float(v.mean()), "win_rate": float((v > 0).mean())}
            for k, v in g}


# ---------------------------------------------------------------- critérios de aprovação
@dataclass
class ApprovalCriteria:
    min_oos_trades: int = 30
    min_oos_expectancy_r: float = 0.05
    min_oos_profit_factor: float = 1.10
    require_ci_lower_above_zero: bool = False
    min_positive_fold_frac: float = 0.6
    max_mc_prob_loss: float = 0.20
    min_deflated_sharpe: float = 0.90
    max_bh_adjusted_p: float = 0.10
    max_liquidations: int = 0

    @classmethod
    def load(cls, path: Path | None = None) -> ApprovalCriteria:
        path = path or ROOT / "configuration" / "approval_criteria.json"
        if path.exists():
            return cls(**json.loads(path.read_text()))
        return cls()

    def evaluate(self, report: dict) -> tuple[bool, list[str]]:
        """Retorna (aprovada, motivos_de_reprovação). Todos os critérios precisam passar."""
        s = report.get("walk_forward", {}).get("oos_summary", {})
        fails = []
        if s.get("trades", 0) < self.min_oos_trades:
            fails.append(f"trades OOS {s.get('trades', 0)} < {self.min_oos_trades}")
            return False, fails
        if (s.get("expectancy_r") or -1) < self.min_oos_expectancy_r:
            fails.append(f"expectativa OOS {s.get('expectancy_r'):.3f}R < {self.min_oos_expectancy_r}R")
        if (s.get("profit_factor") or 0) < self.min_oos_profit_factor:
            fails.append(f"profit factor OOS {s.get('profit_factor'):.2f} < {self.min_oos_profit_factor}")
        if self.require_ci_lower_above_zero and (s.get("expectancy_r_ci") or [-1])[0] <= 0:
            fails.append("IC 95% da expectativa OOS inclui zero")
        if report.get("walk_forward", {}).get("positive_fold_frac", 0) < self.min_positive_fold_frac:
            fails.append(f"dobras walk-forward positivas {report['walk_forward']['positive_fold_frac']:.0%} "
                         f"< {self.min_positive_fold_frac:.0%}")
        mc = report.get("monte_carlo", {})
        if mc and mc.get("prob_total_r_le_0", 1) > self.max_mc_prob_loss:
            fails.append(f"Monte Carlo: P(resultado ≤ 0) {mc['prob_total_r_le_0']:.0%} > {self.max_mc_prob_loss:.0%}")
        dsr = report.get("deflated_sharpe")
        if dsr is None or not np.isfinite(dsr) or dsr < self.min_deflated_sharpe:
            fails.append(f"Deflated Sharpe {dsr if dsr is None else round(dsr, 3)} < {self.min_deflated_sharpe}")
        bh = report.get("bh_adjusted_p")
        if bh is not None and bh > self.max_bh_adjusted_p:
            fails.append(f"p ajustado (Benjamini–Hochberg) {bh:.3f} > {self.max_bh_adjusted_p}")
        if s.get("liquidations", 0) > self.max_liquidations:
            fails.append(f"{s['liquidations']} liquidações")
        return not fails, fails

    def dict(self):
        return asdict(self)


def full_validation(strategy_cls, df: pd.DataFrame, symbol: str, costs: CostModel | None = None,
                    risk: RiskModel | None = None, funding=None, regimes=None, n_folds: int = 5,
                    oos_frac: float = 0.3) -> dict:
    """Relatório completo de uma estratégia em um ativo/timeframe:
    IS/OOS com parâmetros padrão, walk-forward com a grade, Monte Carlo e DSR sobre os trades OOS do WF."""
    costs, risk = costs or CostModel(), risk or RiskModel()
    grid = strategy_cls.grid()
    default = strategy_cls()
    sigs = default.generate(df)
    _, cut = split_is_oos(df, oos_frac)
    is_res = _bt(default, df, sigs, symbol, costs, risk, funding, regimes, df.index[0], cut)
    oos_res = _bt(default, df, sigs, symbol, costs, risk, funding, regimes, cut + pd.Timedelta(seconds=1), df.index[-1])
    wf = walk_forward(strategy_cls, grid, df, symbol, costs, risk, funding, regimes, n_folds)
    oos_t = wf["oos_trades"]
    s = wf["oos_summary"]
    r = oos_t["net_r"].to_numpy() if not oos_t.empty else np.array([])
    return {
        "symbol": symbol, "strategy": strategy_cls.spec.name, "n_grid": len(grid),
        "data_start": str(df.index[0]), "data_end": str(df.index[-1]), "bars": len(df),
        "default_params": default.params,
        "in_sample": summarize(is_res.trades, risk.initial_equity),
        "out_of_sample": summarize(oos_res.trades, risk.initial_equity),
        "walk_forward": {k: v for k, v in wf.items() if k != "oos_trades"},
        "monte_carlo": monte_carlo(r),
        "deflated_sharpe": deflated_sharpe(s.get("sharpe_per_trade", float("nan")), s.get("trades", 0),
                                           s.get("skew", 0), s.get("kurtosis", 3), n_trials=len(grid)),
        "regimes_oos": regime_breakdown(oos_t),
        "max_dd_r_oos": max_drawdown_r(r),
        "assumptions": is_res.assumptions,
        "_oos_trades": oos_t,
    }
