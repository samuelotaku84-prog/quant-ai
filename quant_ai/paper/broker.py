"""Paper Trading — simulação em tempo real com o MESMO modelo de execução do backtest.

* Sinal na barra t (fechada) → entrada na abertura da barra t+1 (+ slippage), quando ela existir.
* Stop/alvo verificados barra a barra; stop prevalece se ambos forem tocados na mesma barra.
* Taxas taker, slippage proporcional ao ATR e funding real (quando disponível) são descontados.
* Nenhuma ordem real é enviada. Não existe código de execução real neste projeto.

``live_loop`` atualiza o data lake pela API ao vivo (REST), gera sinais e avança a simulação.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from quant_ai.backtest.engine import CostModel
from quant_ai.config import get_settings
from quant_ai.data.store import DataStore
from quant_ai.features.indicators import atr

log = logging.getLogger(__name__)


def _account(s):
    from quant_ai.db.models import PaperAccount
    acc = s.get(PaperAccount, 1)
    if acc is None:
        bal = get_settings().paper_initial_balance
        acc = PaperAccount(id=1, initial_balance=bal, balance=bal)
        s.add(acc)
        s.flush()
    return acc


def _closed_bars_after(store: DataStore, symbol: str, tf: str, after: pd.Timestamp) -> pd.DataFrame:
    df = store.candles(symbol, tf)
    return df[df.index > after] if not df.empty else df


def paper_step(store: DataStore | None = None, costs: CostModel | None = None, signal_max_age_bars: int = 1) -> dict:
    """Um passo da simulação: abre posições de sinais novos e atualiza/encerra as abertas."""
    from quant_ai.db.models import PaperPosition, Signal
    from quant_ai.db.session import audit, session_scope
    store = store or DataStore()
    costs = costs or CostModel()
    st = get_settings()
    opened, closed = [], []
    with session_scope() as s:
        acc = _account(s)
        # ---- abrir posições
        busy = {(p.symbol, p.timeframe) for p in s.query(PaperPosition).filter_by(status="open")}
        for sig in s.query(Signal).filter(Signal.status == "active", Signal.direction.in_(["LONG", "SHORT"])):
            if (sig.symbol, sig.timeframe) in busy:
                sig.status = "skipped_busy"
                continue
            nxt = _closed_bars_after(store, sig.symbol, sig.timeframe, pd.Timestamp(sig.bar_time))
            full = store.candles(sig.symbol, sig.timeframe)
            if nxt.empty:
                continue  # barra de entrada ainda não existe → aguarda
            if len(nxt) > signal_max_age_bars:
                sig.status = "expired"  # sinal velho: não entra atrasado
                continue
            d = 1 if sig.direction == "LONG" else -1
            a = float(atr(full[full.index <= pd.Timestamp(sig.bar_time)]).iloc[-1])
            entry = float(nxt["open"].iloc[0]) + d * costs.slippage_atr_frac * a
            risk_unit = (entry - sig.stop) * d
            if risk_unit <= 0 or (sig.target - entry) * d <= 0:
                sig.status = "invalidated_gap"
                continue
            qty = acc.balance * st.paper_risk_per_trade / risk_unit
            fee = qty * entry * costs.taker_fee
            pos = PaperPosition(signal_id=sig.id, symbol=sig.symbol, timeframe=sig.timeframe, direction=d, qty=qty,
                                entry=entry, stop=sig.stop, target=sig.target, opened_at=nxt.index[0].to_pydatetime(),
                                fees=fee, max_bars=96)
            s.add(pos)
            sig.status = "executed_paper"
            busy.add((sig.symbol, sig.timeframe))
            opened.append(f"{sig.symbol} {sig.direction} @ {entry:.6g}")
        s.flush()
        # ---- atualizar posições abertas
        for p in s.query(PaperPosition).filter_by(status="open"):
            bars = store.candles(p.symbol, p.timeframe)
            bars = bars[bars.index >= pd.Timestamp(p.opened_at)]
            if bars.empty:
                continue
            a = float(atr(store.candles(p.symbol, p.timeframe)).iloc[-1])
            slip = costs.slippage_atr_frac * a
            exit_px, reason, when = None, None, None
            for k, (t, row) in enumerate(bars.iterrows()):
                hit_stop = row["low"] <= p.stop if p.direction == 1 else row["high"] >= p.stop
                hit_tgt = row["high"] >= p.target if p.direction == 1 else row["low"] <= p.target
                if hit_stop:
                    px = row["open"] if k > 0 and (row["open"] - p.stop) * p.direction < 0 else p.stop
                    exit_px, reason, when = px - p.direction * slip, "stop", t
                    break
                if hit_tgt:
                    exit_px, reason, when = p.target, "target", t
                    break
                if k + 1 >= p.max_bars:
                    exit_px, reason, when = row["close"] - p.direction * slip, "time", t
                    break
            if exit_px is None:
                continue
            f = store.read("funding", p.symbol, "8h")
            fund = 0.0
            if not f.empty:
                ev = f[(f.index > pd.Timestamp(p.opened_at)) & (f.index <= when)]["funding_rate"]
                fund = float(ev.sum()) * p.qty * p.entry * p.direction
            p.fees += p.qty * exit_px * costs.taker_fee
            p.funding = fund
            p.exit, p.exit_reason, p.closed_at, p.status = float(exit_px), reason, when.to_pydatetime(), "closed"
            p.pnl = (exit_px - p.entry) * p.direction * p.qty - p.fees - fund
            p.net_r = p.pnl / (p.qty * abs(p.entry - p.stop))
            acc.balance += p.pnl
            closed.append(f"{p.symbol} {reason} {p.net_r:+.2f}R")
        if opened or closed:
            audit(s, "paper", "step", "paper_positions", opened=opened, closed=closed, balance=acc.balance)
        return {"opened": opened, "closed": closed, "balance": acc.balance, "initial": acc.initial_balance,
                "time": datetime.now(timezone.utc).isoformat()}


def paper_summary() -> dict:
    from quant_ai.db.models import PaperPosition
    from quant_ai.db.session import session_scope
    with session_scope() as s:
        acc = _account(s)
        rows = s.query(PaperPosition).order_by(PaperPosition.opened_at.desc()).all()
        closed = [p for p in rows if p.status == "closed"]
        r = np.array([p.net_r for p in closed], float)
        return {
            "balance": acc.balance, "initial_balance": acc.initial_balance,
            "return": acc.balance / acc.initial_balance - 1,
            "open": [_pos(p) for p in rows if p.status == "open"],
            "closed": [_pos(p) for p in closed[:200]],
            "stats": {"trades": len(r), "win_rate": float((r > 0).mean()) if len(r) else None,
                      "expectancy_r": float(r.mean()) if len(r) else None,
                      "total_pnl": float(sum(p.pnl for p in closed)) if closed else 0.0},
        }


def _pos(p) -> dict:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in
            {c.name: getattr(p, c.name) for c in p.__table__.columns}.items()}


async def live_loop(symbols: list[str], timeframes: list[str] | None = None, interval_s: int = 60,
                    base_tf: str = "1h", lab_every_days: int = 7):
    """Tempo real: a cada ``interval_s`` segundos atualiza os candles fechados pela API da Binance,
    gera sinais (Telegram só para sinais NOVOS) e avança o paper trading. Reavalia as estratégias
    (Strategy Lab) a cada ``lab_every_days`` dias. Timeframes maiores são reamostrados do ``base_tf``."""
    from datetime import timedelta

    from quant_ai.data.backfill import top_up_recent
    from quant_ai.data.rest import BinanceRestClient, GeoRestrictedError
    from quant_ai.notifications.telegram import send_message
    from quant_ai.signals.engine import generate_signals, load_strategies
    store = DataStore()
    try:
        async with BinanceRestClient() as c:
            await c.ping()
    except GeoRestrictedError as e:
        raise SystemExit(f"A Binance recusou esta conexão ({e}). O modo ao vivo precisa de uma rede onde a Binance é permitida.")
    tfs = timeframes or sorted({tf for (_, tf) in load_strategies()}) or ["4h"]
    send_message(f"🟢 QUANT AI ligado: monitorando {len(symbols)} ativos em {', '.join(tfs)}. "
                 f"Sinais chegam aqui assim que um candle fecha com setup válido.")
    log.info("ao vivo: %d ativos, timeframes de sinal %s", len(symbols), tfs)
    last_lab = datetime.now(timezone.utc)
    while True:
        try:
            await top_up_recent(symbols, [base_tf], store)
            generate_signals(symbols, tfs, persist=True, notify=True, store=store)
            step = paper_step(store)
            if step["opened"] or step["closed"]:
                log.info("paper: %s", step)
                if step["closed"]:
                    send_message("📒 Paper trading: " + "; ".join(step["closed"]) + f" | saldo virtual {step['balance']:.2f}")
            if datetime.now(timezone.utc) - last_lab > timedelta(days=lab_every_days):
                from quant_ai.lab.runner import run_lab
                send_message("🔬 Reavaliação semanal das estratégias em andamento (Strategy Lab)…")
                run_lab(symbols, ["1h", "4h"])
                last_lab = datetime.now(timezone.utc)
                tfs = timeframes or sorted({tf for (_, tf) in load_strategies()}) or ["4h"]
        except Exception:
            log.exception("erro no loop ao vivo")
        await asyncio.sleep(interval_s)
