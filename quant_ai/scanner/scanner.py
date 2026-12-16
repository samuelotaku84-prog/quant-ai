"""Market Scanner — análise multi-timeframe de todos os ativos elegíveis.

Produz, por ativo e timeframe: preço, variação, volume e anomalias de volume, ATR/volatilidade,
regime (tendência/volatilidade), estrutura de mercado (HH/HL, BOS/CHoCH), rompimentos, liquidity
sweeps, suportes/resistências, momentum, desequilíbrio comprador/vendedor; e, por ativo,
open interest, funding e correlação/beta com o BTC.

O ``attention_score`` (0–100) mede o quanto o ativo está FORA DO NORMAL agora (anomalias +
eventos + alinhamento entre timeframes). Ele NÃO é sinal de compra/venda nem probabilidade de lucro;
os sinais operacionais vêm do Signal Engine, que só usa estratégias validadas.
"""
from __future__ import annotations

import logging
import time
import uuid

import numpy as np
import pandas as pd

from quant_ai.data.store import TF_MINUTES, DataStore
from quant_ai.features import indicators as ind
from quant_ai.features.structure import liquidity_sweeps, market_structure, support_resistance
from quant_ai.regime.detector import classify

log = logging.getLogger(__name__)
LOOKBACK_BARS = 600


def _f(x, nd=4):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if np.isfinite(x) else None


def analyze_timeframe(df: pd.DataFrame, tf: str) -> dict:
    """Retrato do ativo num timeframe, usando somente barras FECHADAS."""
    df = df.iloc[-LOOKBACK_BARS:]
    if len(df) < 120:
        return {"timeframe": tf, "insufficient_data": True, "bars": len(df)}
    c = df["close"]
    a = ind.atr(df)
    reg = classify(df).iloc[-1]
    ms = market_structure(df).iloc[-1]
    sw = liquidity_sweeps(df, 30)
    don = ind.donchian(df, 20).iloc[-1]
    ret = ind.log_returns(c)
    ret_z = (ret.iloc[-1] - ret.iloc[-200:].mean()) / ret.iloc[-200:].std()
    vz = ind.volume_zscore(df).iloc[-1]
    imb = ind.taker_imbalance(df)
    bars_day = 1440 / TF_MINUTES[tf]
    last = float(c.iloc[-1])
    levels = support_resistance(df.iloc[-300:], atr_series=a.iloc[-300:])
    sup = max((l["price"] for l in levels if l["price"] < last), default=None)
    res = min((l["price"] for l in levels if l["price"] > last), default=None)
    n_day = max(1, int(bars_day))
    return {
        "timeframe": tf, "bar_time": df.index[-1].isoformat(), "close": last,
        "change_1d": _f(c.iloc[-1] / c.iloc[-min(n_day, len(c) - 1) - 1] - 1),
        "change_bar": _f(c.iloc[-1] / c.iloc[-2] - 1),
        "quote_volume_bar": _f(df["quote_volume"].iloc[-1], 0),
        "volume_z": _f(vz, 2), "return_z": _f(ret_z, 2),
        "taker_imbalance": _f(imb.iloc[-1], 3), "taker_imbalance_avg10": _f(imb.iloc[-10:].mean(), 3),
        "atr": _f(a.iloc[-1], 8), "atr_pct": _f(a.iloc[-1] / last, 5),
        "realized_vol_ann": _f(ind.realized_vol(c, 50, bars_day * 365).iloc[-1], 3),
        "rsi": _f(ind.rsi(c).iloc[-1], 1), "adx": _f(ind.adx(df)["adx"].iloc[-1], 1),
        "momentum_20": _f(c.iloc[-1] / c.iloc[-21] - 1),
        "regime": reg["direction"], "volatility": reg["volatility"], "vol_dynamics": reg["vol_dynamics"],
        "atr_pct_rank": _f(reg["atr_pct_rank"], 2),
        "structure_trend": int(ms["trend"]), "bos_up": bool(ms["bos_up"]), "bos_dn": bool(ms["bos_dn"]),
        "choch_up": bool(ms["choch_up"]), "choch_dn": bool(ms["choch_dn"]),
        "swing_high": _f(ms["swing_high"], 8), "swing_low": _f(ms["swing_low"], 8),
        "breakout_up": bool(last > don["upper"]) if np.isfinite(don["upper"]) else False,
        "breakout_dn": bool(last < don["lower"]) if np.isfinite(don["lower"]) else False,
        "sweep_high": bool(sw["sweep_high"].iloc[-1]), "sweep_low": bool(sw["sweep_low"].iloc[-1]),
        "nearest_support": _f(sup, 8), "nearest_resistance": _f(res, 8),
        "dist_support_atr": _f((last - sup) / a.iloc[-1], 2) if sup else None,
        "dist_resistance_atr": _f((res - last) / a.iloc[-1], 2) if res else None,
    }


def derivatives_context(store: DataStore, symbol: str) -> dict:
    """Open interest (arquivo 'metrics', 5m) e funding mais recentes disponíveis no data lake."""
    out = {}
    m = store.read("metrics", symbol, "5m")
    if not m.empty and "sum_open_interest_value" in m:
        oi = m["sum_open_interest_value"].dropna()
        if len(oi) > 300:
            out["oi_usdt"] = _f(oi.iloc[-1], 0)
            out["oi_change_24h"] = _f(oi.iloc[-1] / oi.iloc[-289] - 1)
            ch = oi.pct_change(288).dropna()
            out["oi_change_z"] = _f((ch.iloc[-1] - ch.mean()) / ch.std(), 2) if len(ch) > 30 else None
            out["oi_time"] = oi.index[-1].isoformat()
        if "sum_taker_long_short_vol_ratio" in m:
            out["taker_ls_ratio"] = _f(m["sum_taker_long_short_vol_ratio"].iloc[-1], 3)
        if "count_long_short_ratio" in m:
            out["long_short_account_ratio"] = _f(m["count_long_short_ratio"].iloc[-1], 3)
    f = store.read("funding", symbol, "8h")
    if not f.empty:
        out["funding_rate"] = _f(f["funding_rate"].iloc[-1], 6)
        out["funding_avg_30"] = _f(f["funding_rate"].iloc[-90:].mean(), 6)
        out["funding_time"] = f.index[-1].isoformat()
    return out


def btc_relation(store: DataStore, symbol: str, btc_ret: pd.Series | None, days: int = 30) -> dict:
    if btc_ret is None or symbol == "BTCUSDT":
        return {}
    df = store.candles(symbol, "1h")
    if df.empty:
        return {}
    r = ind.log_returns(df["close"]).iloc[-days * 24:]
    j = pd.concat([r, btc_ret], axis=1, join="inner").dropna()
    if len(j) < 100:
        return {}
    corr = j.iloc[:, 0].corr(j.iloc[:, 1])
    beta = j.cov().iloc[0, 1] / j.iloc[:, 1].var()
    return {"btc_corr_30d": _f(corr, 3), "btc_beta_30d": _f(beta, 3)}


def attention_score(tfs: dict, deriv: dict) -> tuple[float, list[str]]:
    """Pontuação de anomalia/atenção, composta e limitada a 0–100. Pesos documentados em FORMULAS.md."""
    pts, why = 0.0, []
    valid = [v for v in tfs.values() if not v.get("insufficient_data")]
    for v in valid:
        tf = v["timeframe"]
        if (v.get("volume_z") or 0) > 2:
            pts += 8; why.append(f"volume anormal {tf} (z={v['volume_z']})")
        if abs(v.get("return_z") or 0) > 3:
            pts += 8; why.append(f"movimento incomum {tf} (z={v['return_z']})")
        if v.get("breakout_up") or v.get("breakout_dn"):
            pts += 6; why.append(f"rompimento {'alta' if v['breakout_up'] else 'baixa'} {tf}")
        if v.get("sweep_low") or v.get("sweep_high"):
            pts += 6; why.append(f"liquidity sweep {'fundo' if v['sweep_low'] else 'topo'} {tf}")
        if v.get("bos_up") or v.get("bos_dn"):
            pts += 4; why.append(f"BOS {'alta' if v['bos_up'] else 'baixa'} {tf}")
        if v.get("vol_dynamics") == "EXPANSION":
            pts += 3
    dirs = [1 if v.get("regime") == "TREND_UP" else -1 if v.get("regime") == "TREND_DOWN" else 0 for v in valid]
    if len(dirs) >= 3 and (all(d == 1 for d in dirs) or all(d == -1 for d in dirs)):
        pts += 12; why.append("tendência alinhada em todos os timeframes")
    if abs(deriv.get("oi_change_z") or 0) > 2:
        pts += 8; why.append(f"variação anormal de open interest (z={deriv['oi_change_z']})")
    fr = deriv.get("funding_rate")
    if fr is not None and abs(fr) > 0.0005:
        pts += 6; why.append(f"funding extremo ({fr:.4%})")
    return min(100.0, pts), why


def scan_symbol(store: DataStore, symbol: str, timeframes: list[str], btc_ret=None) -> dict:
    tfs = {}
    for tf in timeframes:
        df = store.candles(symbol, tf)
        tfs[tf] = analyze_timeframe(df, tf) if not df.empty else {"timeframe": tf, "insufficient_data": True, "bars": 0}
    deriv = derivatives_context(store, symbol)
    rel = btc_relation(store, symbol, btc_ret)
    score, why = attention_score(tfs, deriv)
    return {"symbol": symbol, "timeframes": tfs, "derivatives": deriv, "btc": rel,
            "attention_score": score, "reasons": why, "summary": "; ".join(why[:4]) or "sem anomalias"}


def correlation_matrix(store: DataStore, symbols: list[str], days: int = 30) -> pd.DataFrame:
    rets = {}
    for s in symbols:
        df = store.candles(s, "1h")
        if not df.empty:
            rets[s] = ind.log_returns(df["close"]).iloc[-days * 24:]
    return pd.DataFrame(rets).corr(min_periods=100)


def run_scan(symbols: list[str], timeframes: list[str], store: DataStore | None = None, persist: bool = True) -> dict:
    t0 = time.time()
    store = store or DataStore()
    btc = store.candles("BTCUSDT", "1h")
    btc_ret = ind.log_returns(btc["close"]).iloc[-30 * 24:] if not btc.empty else None
    rows = []
    for s in symbols:
        try:
            rows.append(scan_symbol(store, s, timeframes, btc_ret))
        except Exception:
            log.exception("scanner falhou em %s", s)
    rows.sort(key=lambda r: -r["attention_score"])
    run_id = uuid.uuid4().hex[:12]
    if persist:
        from quant_ai.backtest.metrics import clean
        from quant_ai.db.models import ScannerSnapshot
        from quant_ai.db.session import session_scope
        with session_scope() as sess:
            for r in rows:
                bt = next((v.get("bar_time") for v in r["timeframes"].values() if v.get("bar_time")), None)
                if bt:
                    sess.add(ScannerSnapshot(run_id=run_id, symbol=r["symbol"], timeframe=",".join(timeframes),
                                             bar_time=pd.Timestamp(bt).to_pydatetime(), data=clean(r),
                                             score=r["attention_score"]))
    return {"run_id": run_id, "ranking": rows, "n_symbols": len(rows), "elapsed_s": time.time() - t0}
