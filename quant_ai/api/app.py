"""API REST do QUANT AI (FastAPI) + servidor do dashboard estático.

Somente leitura de dados + disparo de tarefas de pesquisa. NÃO existe rota de execução de ordens.
Por padrão escuta apenas em 127.0.0.1.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, func

from quant_ai.backtest.metrics import clean
from quant_ai.backtest.validation import ApprovalCriteria
from quant_ai.config import ROOT, get_settings
from quant_ai.data.store import DataStore
from quant_ai.db import models as M
from quant_ai.db.session import init_db, session_scope
from quant_ai.strategies.library import REGISTRY

log = logging.getLogger(__name__)
app = FastAPI(title="QUANT AI", version="0.1.0")
FRONT = ROOT / "frontend"
store = DataStore()


@app.on_event("startup")
def _startup():
    init_db()


def _row(o) -> dict:
    d = {c.name: getattr(o, c.name) for c in o.__table__.columns}
    return clean({k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in d.items()})


def _universe() -> list[dict]:
    p = ROOT / "var" / "universe.json"
    return json.loads(p.read_text()) if p.exists() else []


def _latest_scan(s):
    run = s.query(M.ScannerSnapshot.run_id).order_by(desc(M.ScannerSnapshot.created_at)).limit(1).scalar()
    if not run:
        return None, []
    rows = s.query(M.ScannerSnapshot).filter_by(run_id=run).order_by(desc(M.ScannerSnapshot.score)).all()
    return run, rows


# ------------------------------------------------------------------ dashboard
@app.get("/api/overview")
def overview():
    u = _universe()
    with session_scope() as s:
        run, rows = _latest_scan(s)
        last_lab = s.query(M.LabRun).order_by(desc(M.LabRun.created_at)).first()
        pooled = (s.query(M.BacktestRecord, M.Strategy).join(M.Strategy)
                  .filter(M.BacktestRecord.symbol == "*", M.BacktestRecord.lab_run_id == (last_lab.id if last_lab else ""))
                  .all())
        active = s.query(M.Signal).filter(M.Signal.status == "active").order_by(desc(M.Signal.created_at)).limit(20).all()
        today = pd.Timestamp.now(tz="UTC").floor("D").to_pydatetime()
        sig_today = s.query(func.count(M.Signal.id)).filter(M.Signal.created_at >= today,
                                                           M.Signal.direction.in_(["LONG", "SHORT"])).scalar()
        regimes = defaultdict(int)
        for r in rows:
            for tf, v in (r.data.get("timeframes") or {}).items():
                if tf in ("4h", "1h") and v.get("regime"):
                    regimes[f"{tf}:{v['regime']}"] += 1
        btc = next((r.data for r in rows if r.symbol == "BTCUSDT"), None)
        from quant_ai.paper.broker import paper_summary
        paper = paper_summary()
        return clean({
            "assets_listed": len(u), "assets_eligible": sum(x["eligible"] for x in u),
            "universe_source": (u[0]["source"] if u else None),
            "scan_run": run, "scan_time": rows[0].created_at.isoformat() if rows else None,
            "top_attention": [{"symbol": r.symbol, "score": r.score, "summary": r.data.get("summary")} for r in rows[:8]],
            "regime_breadth": dict(regimes), "btc": btc,
            "lab": {"run_id": last_lab.id if last_lab else None, "tests": last_lab.n_tests if last_lab else 0,
                    "approved": [f"{st.name}@{rec.timeframe}" for rec, st in pooled if rec.approved],
                    "candidates": len(pooled)},
            "active_signals": [_row(x) for x in active], "signals_today": sig_today,
            "paper": {"balance": paper["balance"], "return": paper["return"], "open": len(paper["open"]),
                      "trades": paper["stats"]["trades"]},
            "live_trading_enabled": False,
        })


# ------------------------------------------------------------------ scanner
@app.get("/api/scanner/latest")
def scanner_latest():
    with session_scope() as s:
        run, rows = _latest_scan(s)
        return {"run_id": run, "rows": [clean(r.data) for r in rows],
                "created_at": rows[0].created_at.isoformat() if rows else None}


@app.post("/api/scanner/run")
def scanner_run(top: int = 30, timeframes: str = "15m,1h,4h,1d"):
    from quant_ai.cli import eligible_symbols
    from quant_ai.scanner.scanner import run_scan
    syms = [x for x in eligible_symbols(top) if store.symbols() and x in store.symbols()]
    res = run_scan(syms, timeframes.split(","))
    return {"run_id": res["run_id"], "n": res["n_symbols"], "elapsed_s": res["elapsed_s"]}


@app.get("/api/correlation")
def correlation(top: int = 15):
    from quant_ai.scanner.scanner import correlation_matrix
    syms = [x for x in store.symbols()][:60]
    vol = {x["symbol"]: x["quote_volume_24h"] or 0 for x in _universe()}
    syms = sorted(syms, key=lambda x: -vol.get(x, 0))[:top]
    c = correlation_matrix(store, syms)
    return {"symbols": list(c.columns), "matrix": clean(c.round(3).values.tolist())}


@app.get("/api/candles/{symbol}/{tf}")
def candles(symbol: str, tf: str, limit: int = Query(300, le=2000)):
    df = store.candles(symbol.upper(), tf)
    if df.empty:
        raise HTTPException(404, "sem dados no data lake para este ativo/timeframe")
    df = df.iloc[-limit:]
    return {"symbol": symbol, "tf": tf, "t": [x.isoformat() for x in df.index],
            **{k: clean(df[k].round(10).tolist()) for k in ("open", "high", "low", "close", "volume")}}


# ------------------------------------------------------------------ strategy lab
@app.get("/api/strategies")
def strategies():
    with session_scope() as s:
        latest = {}
        for rec, st in (s.query(M.BacktestRecord, M.Strategy).join(M.Strategy)
                        .filter(M.BacktestRecord.symbol == "*").order_by(desc(M.BacktestRecord.created_at))):
            latest.setdefault((st.name, rec.timeframe), _row(rec))
    out = []
    for name, cls in REGISTRY.items():
        sp = cls.spec
        res = {tf: v for (n, tf), v in latest.items() if n == name}
        out.append({"name": name, "family": sp.family, "hypothesis": sp.hypothesis, "rules": sp.rules,
                    "version": sp.version, "default_params": sp.default_params,
                    "param_grid": sp.param_grid, "n_grid": len(cls.grid()), "results": res,
                    "retired": sp.retired,
                    "status": ("retired" if sp.retired else "approved" if any(v["approved"] for v in res.values()) else
                               "rejected" if res else "hypothesis")})
    return out


@app.get("/api/lab/runs")
def lab_runs():
    with session_scope() as s:
        return [_row(r) for r in s.query(M.LabRun).order_by(desc(M.LabRun.created_at)).limit(50)]


@app.get("/api/backtests")
def backtests(strategy: str | None = None, timeframe: str | None = None, run_id: str | None = None,
              limit: int = Query(300, le=2000)):
    with session_scope() as s:
        q = s.query(M.BacktestRecord, M.Strategy).join(M.Strategy).filter(M.BacktestRecord.symbol != "*")
        if strategy:
            q = q.filter(M.Strategy.name == strategy)
        if timeframe:
            q = q.filter(M.BacktestRecord.timeframe == timeframe)
        if run_id:
            q = q.filter(M.BacktestRecord.lab_run_id == run_id)
        rows = q.order_by(desc(M.BacktestRecord.created_at)).limit(limit).all()
        out = []
        for rec, st in rows:
            wf = rec.walk_forward or {}
            out.append({"id": rec.id, "strategy": st.name, "symbol": rec.symbol, "timeframe": rec.timeframe,
                        "lab_run_id": rec.lab_run_id, "is": rec.in_sample, "oos": rec.out_of_sample,
                        "wf_oos": wf.get("oos_summary"), "wf_folds": wf.get("folds"),
                        "positive_fold_frac": wf.get("positive_fold_frac"), "monte_carlo": rec.monte_carlo,
                        "deflated_sharpe": rec.deflated_sharpe, "regimes": rec.regimes,
                        "data_start": rec.data_start.isoformat(), "data_end": rec.data_end.isoformat()})
        return clean(out)


@app.get("/api/backtests/{bt_id}/trades")
def backtest_trades(bt_id: int):
    with session_scope() as s:
        return [_row(t) for t in s.query(M.BacktestTrade).filter_by(backtest_id=bt_id).order_by(M.BacktestTrade.entry_time)]


# ------------------------------------------------------------------ alpha
@app.get("/api/alpha/experiments")
def alpha(confirmed_only: bool = False, limit: int = Query(500, le=5000)):
    with session_scope() as s:
        q = s.query(M.Experiment)
        if confirmed_only:
            q = q.filter(M.Experiment.oos_confirmed.is_(True))
        return [_row(e) for e in q.order_by(desc(M.Experiment.created_at)).limit(limit)]


# ------------------------------------------------------------------ signals
@app.get("/api/signals")
def signals(direction: str | None = None, limit: int = Query(200, le=2000)):
    with session_scope() as s:
        q = s.query(M.Signal)
        if direction:
            q = q.filter(M.Signal.direction == direction.upper())
        return [_row(x) for x in q.order_by(desc(M.Signal.created_at)).limit(limit)]


@app.post("/api/signals/run")
def signals_run(top: int = 30, timeframes: str = "1h,4h"):
    from quant_ai.cli import eligible_symbols
    from quant_ai.signals.engine import generate_signals, load_approved
    approved = load_approved()
    sigs = generate_signals([x for x in eligible_symbols(top) if x in store.symbols()], timeframes.split(","))
    return {"approved_strategies": [f"{a}@{b}" for a, b in approved], "signals": [clean(x.dict()) for x in sigs],
            "status": "AGUARDAR" if not sigs else "OK"}


# ------------------------------------------------------------------ performance
@app.get("/api/performance")
def performance(run_id: str | None = None):
    """Desempenho FORA DA AMOSTRA (walk-forward) da última execução do Lab, por estratégia/ativo/timeframe."""
    with session_scope() as s:
        if not run_id:
            run_id = s.query(M.LabRun.id).order_by(desc(M.LabRun.created_at)).limit(1).scalar()
        rows = (s.query(M.BacktestRecord, M.Strategy).join(M.Strategy)
                .filter(M.BacktestRecord.lab_run_id == run_id).all())
        by_strategy, by_symbol, by_tf = [], defaultdict(list), defaultdict(list)
        for rec, st in rows:
            if rec.symbol == "*":
                o = rec.out_of_sample or {}
                by_strategy.append({"strategy": st.name, "timeframe": rec.timeframe, "approved": rec.approved,
                                    "reasons": rec.rejection_reasons, "dsr": rec.deflated_sharpe,
                                    "p_bh": rec.bh_adjusted_p, **{k: o.get(k) for k in (
                                        "trades", "win_rate", "profit_factor", "expectancy_r", "expectancy_r_ci",
                                        "max_drawdown_r", "total_r", "sharpe", "sortino", "avg_win_r", "avg_loss_r",
                                        "fees_r", "funding_r", "slippage_r")},
                                    "monte_carlo": rec.monte_carlo, "regimes": rec.regimes})
            else:
                o = (rec.walk_forward or {}).get("oos_summary") or {}
                if o.get("trades"):
                    by_symbol[rec.symbol].append((o["trades"], o["total_r"]))
                    by_tf[rec.timeframe].append((o["trades"], o["total_r"]))

        def agg(d):
            return sorted([{"key": k, "trades": sum(t for t, _ in v), "total_r": sum(r for _, r in v),
                            "expectancy_r": sum(r for _, r in v) / max(1, sum(t for t, _ in v))} for k, v in d.items()],
                          key=lambda x: -x["expectancy_r"])
        from quant_ai.paper.broker import paper_summary
        return clean({"run_id": run_id, "by_strategy": sorted(by_strategy, key=lambda x: -(x["expectancy_r"] or -9)),
                      "by_symbol": agg(by_symbol), "by_timeframe": agg(by_tf), "paper": paper_summary()["stats"]})


# ------------------------------------------------------------------ paper
@app.get("/api/paper")
def paper():
    from quant_ai.paper.broker import paper_summary
    return clean(paper_summary())


@app.post("/api/paper/step")
def paper_step_ep():
    from quant_ai.paper.broker import paper_step
    return clean(paper_step())


# ------------------------------------------------------------------ copy trading / intel
@app.get("/api/copytrading")
def copytrading():
    from quant_ai.intel.copytrading import status
    return status()


@app.get("/api/intel")
def intel():
    from quant_ai.intel.market import market_context
    return clean(market_context(store))


# ------------------------------------------------------------------ settings
@app.get("/api/settings")
def settings():
    s = get_settings()
    from quant_ai.notifications.telegram import is_configured
    return {"database": s.database_url.split("@")[-1], "lake_dir": str(s.lake_dir),
            "binance_rest_url": s.binance_rest_url, "min_quote_volume_24h": s.min_quote_volume_24h,
            "costs": {"taker_fee": s.taker_fee, "maker_fee": s.maker_fee, "slippage_atr_frac": s.slippage_atr_frac},
            "paper": {"initial_balance": s.paper_initial_balance, "risk_per_trade": s.paper_risk_per_trade},
            "telegram_configured": is_configured(), "approval_criteria": ApprovalCriteria.load().dict(),
            "live_trading_enabled": False,
            "security": "Sem chaves de API, sem rotas de ordem, sem permissão de saque. Segredos apenas em .env."}


@app.get("/api/audit")
def audit_log(limit: int = Query(100, le=1000)):
    with session_scope() as s:
        return [_row(a) for a in s.query(M.AuditLog).order_by(desc(M.AuditLog.created_at)).limit(limit)]


# ------------------------------------------------------------------ frontend
if FRONT.exists():
    app.mount("/static", StaticFiles(directory=FRONT), name="static")


@app.get("/")
def index():
    return FileResponse(Path(FRONT) / "index.html")
