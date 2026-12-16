"""Quant Strategy Lab — pesquisa em grade com validação e aprovação.

Fluxo:
1. Para cada estratégia × timeframe × ativo: validação completa (IS/OOS, walk-forward com grade,
   Monte Carlo, regimes) usando somente dados reais do data lake.
2. Agregação por (estratégia, timeframe): junta os trades FORA DA AMOSTRA do walk-forward de todos
   os ativos. A aprovação é feita nesse nível (amostra maior, menos ajuste a um ativo específico).
3. Correção de múltiplos testes: Benjamini–Hochberg sobre os p-valores de todos os candidatos
   da execução, e Deflated Sharpe usando o nº total de tentativas e a variância dos Sharpe entre elas.
4. Critérios configuráveis (configuration/approval_criteria.json). Tudo é persistido, inclusive
   as estratégias reprovadas (registro completo contra viés de seleção).
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from quant_ai.backtest.engine import CostModel, RiskModel
from quant_ai.backtest.metrics import clean, summarize
from quant_ai.backtest.validation import (ApprovalCriteria, benjamini_hochberg, deflated_sharpe, full_validation,
                                          monte_carlo, regime_breakdown)
from quant_ai.data.store import DataStore
from quant_ai.regime.detector import classify
from quant_ai.strategies.library import REGISTRY

log = logging.getLogger(__name__)


def _data_hash(df: pd.DataFrame) -> str:
    return hashlib.sha1(f"{df.index[0]}|{df.index[-1]}|{len(df)}|{df['close'].sum():.6f}".encode()).hexdigest()[:16]


def _regime_label(df):
    r = classify(df)
    return (r["direction"].fillna("NA") + "|" + r["volatility"].fillna("NA"))


def run_lab(symbols: list[str], timeframes: list[str], strategies: list[str] | None = None, n_folds: int = 5,
            store: DataStore | None = None, persist: bool = True, criteria: ApprovalCriteria | None = None,
            min_bars: int = 2000) -> dict:
    store = store or DataStore()
    criteria = criteria or ApprovalCriteria.load()
    from quant_ai.strategies.library import active_strategies
    names = strategies or active_strategies()  # aposentadas só entram se pedidas explicitamente
    costs, risk = CostModel(), RiskModel()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    combos, pooled = [], {}
    for tf in timeframes:
        for sym in symbols:
            df = store.candles(sym, tf)
            if len(df) < min_bars:
                log.info("lab: %s %s ignorado (%d barras < %d)", sym, tf, len(df), min_bars)
                continue
            fund = store.read("funding", sym, "8h")
            regimes = _regime_label(df)
            for name in names:
                cls = REGISTRY[name]
                try:
                    rep = full_validation(cls, df, sym, costs, risk, fund if not fund.empty else None, regimes, n_folds)
                except Exception:
                    log.exception("lab falhou: %s %s %s", name, sym, tf)
                    continue
                rep["timeframe"] = tf
                rep["data_hash"] = _data_hash(df)
                combos.append(rep)
                oos = rep["_oos_trades"]
                if not oos.empty:
                    oos = oos.assign(symbol=sym)
                    pooled.setdefault((name, tf), []).append(oos)
                log.info("lab %s %s %s: OOS WF trades=%s exp=%.3fR", name, sym, tf,
                         rep["walk_forward"]["oos_summary"].get("trades", 0),
                         rep["walk_forward"]["oos_summary"].get("expectancy_r") or 0)

    # ---------- agregação por (estratégia, timeframe)
    candidates = []
    for (name, tf), parts in pooled.items():
        trades = pd.concat(parts).sort_values("exit_time")
        s = summarize(trades, risk.initial_equity)
        per_symbol = trades.groupby("symbol")["net_r"].agg(["count", "mean", "sum"])
        sym_combos = [c for c in combos if c["strategy"] == name and c["timeframe"] == tf]
        fold_signs = [f["total_r"] > 0 for c in sym_combos for f in c["walk_forward"]["folds"] if f.get("trades")]
        candidates.append({
            "strategy": name, "timeframe": tf, "n_symbols": int(per_symbol.shape[0]),
            "summary": s, "monte_carlo": monte_carlo(trades["net_r"].to_numpy()),
            "regimes": regime_breakdown(trades),
            "per_symbol": {k: {"trades": int(v["count"]), "expectancy_r": float(v["mean"]), "total_r": float(v["sum"])}
                           for k, v in per_symbol.iterrows()},
            "positive_symbol_frac": float((per_symbol["sum"] > 0).mean()),
            "positive_fold_frac": float(np.mean(fold_signs)) if fold_signs else 0.0,
            "n_grid": REGISTRY[name].grid().__len__(), "_trades": trades,
        })
    # ---------- múltiplos testes
    n_trials = sum(c["n_grid"] for c in candidates) or 1
    srs = np.array([c["summary"].get("sharpe_per_trade") or np.nan for c in candidates], float)
    sr_var = float(np.nanvar(srs)) if np.isfinite(srs).sum() > 2 else None
    rej, adj = benjamini_hochberg([c["summary"].get("p_value") for c in candidates], q=criteria.max_bh_adjusted_p)
    for c, a_p in zip(candidates, adj):
        s = c["summary"]
        c["bh_adjusted_p"] = float(a_p)
        c["deflated_sharpe"] = deflated_sharpe(s.get("sharpe_per_trade", np.nan), s.get("trades", 0),
                                               s.get("skew", 0), s.get("kurtosis", 3), n_trials, sr_var)
        report = {"walk_forward": {"oos_summary": s, "positive_fold_frac": c["positive_fold_frac"]},
                  "monte_carlo": c["monte_carlo"], "deflated_sharpe": c["deflated_sharpe"],
                  "bh_adjusted_p": c["bh_adjusted_p"]}
        c["approved"], c["rejection_reasons"] = criteria.evaluate(report)

    summary = {
        "run_id": run_id, "tests": len(combos), "candidates": len(candidates), "n_trials_total": n_trials,
        "approved": [f"{c['strategy']}@{c['timeframe']}" for c in candidates if c["approved"]],
        "table": sorted([{"strategy": c["strategy"], "tf": c["timeframe"], "symbols": c["n_symbols"],
                          "oos_trades": c["summary"].get("trades"),
                          "exp_r": round(c["summary"].get("expectancy_r") or 0, 4),
                          "exp_r_ci": [round(x, 3) for x in c["summary"].get("expectancy_r_ci", [0, 0])],
                          "pf": round(c["summary"].get("profit_factor") or 0, 3),
                          "win_rate": round(c["summary"].get("win_rate") or 0, 3),
                          "p": round(c["summary"].get("p_value") or 1, 4), "p_bh": round(c["bh_adjusted_p"], 4),
                          "dsr": round(c["deflated_sharpe"], 3) if np.isfinite(c["deflated_sharpe"]) else None,
                          "approved": c["approved"], "why_not": c["rejection_reasons"][:3]}
                         for c in candidates], key=lambda r: -(r["exp_r"])),
        "criteria": criteria.dict(),
    }
    if persist:
        _persist(run_id, symbols, timeframes, names, combos, candidates, criteria)
    return {"summary": summary, "combos": combos, "candidates": candidates}


def _persist(run_id, symbols, timeframes, names, combos, candidates, criteria):
    from quant_ai.db.models import BacktestRecord, BacktestTrade, LabRun
    from quant_ai.db.models import Strategy as StrategyRow
    from quant_ai.db.session import audit, session_scope
    with session_scope() as s:
        s.add(LabRun(id=run_id, config={"symbols": symbols, "timeframes": timeframes, "strategies": names,
                                        "criteria": criteria.dict()},
                     n_tests=len(combos), n_approved=sum(c["approved"] for c in candidates)))
        s.flush()
        sid = {}
        for n in names:
            spec = REGISTRY[n].spec
            row = s.query(StrategyRow).filter_by(name=spec.name, version=spec.version).one_or_none()
            if row is None:
                row = StrategyRow(name=spec.name, version=spec.version, family=spec.family, hypothesis=spec.hypothesis,
                                  rules=spec.rules, default_params=spec.default_params,
                                  param_grid={k: list(v) for k, v in spec.param_grid.items()}, status="testing")
                s.add(row)
                s.flush()
            sid[n] = row.id
        cand = {(c["strategy"], c["timeframe"]): c for c in candidates}
        for c in combos:
            pooled = cand.get((c["strategy"], c["timeframe"]))
            rec = BacktestRecord(
                lab_run_id=run_id, strategy_id=sid[c["strategy"]], symbol=c["symbol"], timeframe=c["timeframe"],
                data_start=pd.Timestamp(c["data_start"]).to_pydatetime(), data_end=pd.Timestamp(c["data_end"]).to_pydatetime(),
                data_hash=c["data_hash"], in_sample=clean(c["in_sample"]), out_of_sample=clean(c["out_of_sample"]),
                walk_forward=clean(c["walk_forward"]), monte_carlo=clean(c["monte_carlo"]),
                regimes=clean(c["regimes_oos"]), deflated_sharpe=clean(c["deflated_sharpe"]),
                p_value=clean(c["walk_forward"]["oos_summary"].get("p_value")),
                bh_adjusted_p=None, approved=False, rejection_reasons=[], assumptions=clean(c["assumptions"]))
            s.add(rec)
            s.flush()
            for t in c["_oos_trades"].itertuples():
                s.add(BacktestTrade(backtest_id=rec.id, direction=int(t.direction), entry_time=t.entry_time,
                                    exit_time=t.exit_time, entry=float(t.entry), exit=float(t.exit),
                                    stop=float(t.stop), target=float(t.target), exit_reason=t.exit_reason,
                                    net_r=float(t.net_r), regime=t.regime))
        # registro agregado (symbol='*') = unidade de aprovação
        for c in candidates:
            tr = c["_trades"]
            rec = BacktestRecord(
                lab_run_id=run_id, strategy_id=sid[c["strategy"]], symbol="*", timeframe=c["timeframe"],
                data_start=pd.Timestamp(tr["entry_time"].min()).to_pydatetime(),
                data_end=pd.Timestamp(tr["exit_time"].max()).to_pydatetime(), data_hash="pooled",
                in_sample={}, out_of_sample=clean(c["summary"]),
                walk_forward=clean({"positive_fold_frac": c["positive_fold_frac"], "per_symbol": c["per_symbol"],
                                    "positive_symbol_frac": c["positive_symbol_frac"], "n_symbols": c["n_symbols"]}),
                monte_carlo=clean(c["monte_carlo"]), regimes=clean(c["regimes"]),
                deflated_sharpe=clean(c["deflated_sharpe"]), p_value=clean(c["summary"].get("p_value")),
                bh_adjusted_p=clean(c["bh_adjusted_p"]), approved=c["approved"],
                rejection_reasons=c["rejection_reasons"], assumptions={"n_grid": c["n_grid"]})
            s.add(rec)
            audit(s, "lab", "approved" if c["approved"] else "rejected", f"{c['strategy']}@{c['timeframe']}",
                  run_id=run_id, reasons=c["rejection_reasons"])
