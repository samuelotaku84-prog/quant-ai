"""Estrutura de mercado: pivôs (swing highs/lows), BOS/CHoCH, suportes/resistências e liquidity sweeps.

CAUSALIDADE: um pivô com janela k só é CONFIRMADO k barras depois do extremo. Todas as séries
retornadas aqui ficam disponíveis apenas a partir da barra de confirmação (shift aplicado), de modo
que nenhuma decisão no instante t usa informação posterior a t.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def pivots(df: pd.DataFrame, k: int = 3) -> pd.DataFrame:
    """Marca swing highs/lows. ``ph``/``pl`` = preço do pivô, publicado na barra de confirmação (t+k)."""
    h, l = df["high"], df["low"]
    win = 2 * k + 1
    is_ph = h == h.rolling(win, center=True, min_periods=win).max()
    is_pl = l == l.rolling(win, center=True, min_periods=win).min()
    ph = h.where(is_ph).shift(k)  # conhecido somente k barras depois
    pl = l.where(is_pl).shift(k)
    return pd.DataFrame({"ph": ph, "pl": pl}, index=df.index)


def market_structure(df: pd.DataFrame, k: int = 3) -> pd.DataFrame:
    """Última máxima/mínima de swing confirmadas e tendência estrutural.

    * trend = +1 quando as duas últimas máximas E mínimas são ascendentes (HH+HL);
      −1 quando descendentes (LH+LL); 0 caso contrário.
    * bos_up / bos_dn: fechamento rompe a última swing high/low confirmada (Break of Structure).
    * choch: BOS contra a tendência estrutural vigente (Change of Character).
    """
    pv = pivots(df, k)
    last_ph = pv["ph"].ffill()
    last_pl = pv["pl"].ffill()
    prev_ph = pv["ph"].dropna().shift(1).reindex(df.index).ffill()
    prev_pl = pv["pl"].dropna().shift(1).reindex(df.index).ffill()
    hh = last_ph > prev_ph
    hl = last_pl > prev_pl
    lh = last_ph < prev_ph
    ll = last_pl < prev_pl
    trend = pd.Series(0, index=df.index, dtype=int)
    trend[hh & hl] = 1
    trend[lh & ll] = -1
    c = df["close"]
    bos_up = (c > last_ph) & (c.shift(1) <= last_ph.shift(1))
    bos_dn = (c < last_pl) & (c.shift(1) >= last_pl.shift(1))
    prev_trend = trend.shift(1)
    return pd.DataFrame({
        "swing_high": last_ph, "swing_low": last_pl, "trend": trend,
        "bos_up": bos_up.fillna(False), "bos_dn": bos_dn.fillna(False),
        "choch_up": (bos_up & (prev_trend == -1)).fillna(False),
        "choch_dn": (bos_dn & (prev_trend == 1)).fillna(False),
    }, index=df.index)


def liquidity_sweeps(df: pd.DataFrame, lookback: int = 20, k: int = 3) -> pd.DataFrame:
    """Liquidity sweep: a barra ultrapassa um nível de liquidez (máx./mín. de swing recente)
    e FECHA de volta dentro dele — sinal de captura de stops e rejeição.

    * sweep_low  (altista): low < nível de suporte e close > nível.
    * sweep_high (baixista): high > nível de resistência e close < nível.
    O nível é o extremo dos pivôs confirmados nas últimas ``lookback`` barras (antes de t).
    """
    pv = pivots(df, k)
    res = pv["ph"].rolling(lookback, min_periods=1).max().shift(1)
    sup = pv["pl"].rolling(lookback, min_periods=1).min().shift(1)
    sweep_high = (df["high"] > res) & (df["close"] < res)
    sweep_low = (df["low"] < sup) & (df["close"] > sup)
    return pd.DataFrame({"sweep_high": sweep_high.fillna(False), "sweep_low": sweep_low.fillna(False),
                         "liq_high": res, "liq_low": sup}, index=df.index)


def support_resistance(df: pd.DataFrame, k: int = 3, tolerance_atr: float = 0.5,
                       atr_series: pd.Series | None = None, max_levels: int = 6) -> list[dict]:
    """Níveis de S/R a partir de clusters de pivôs confirmados (uso no instante final do df).

    Pivôs a menos de ``tolerance_atr``×ATR entre si formam um nível. Força = nº de toques.
    """
    pv = pivots(df, k)
    pts = pd.concat([pv["ph"].dropna(), pv["pl"].dropna()]).sort_values()
    if pts.empty:
        return []
    from quant_ai.features.indicators import atr as _atr
    a = float((atr_series if atr_series is not None else _atr(df)).iloc[-1])
    tol = tolerance_atr * a if np.isfinite(a) and a > 0 else pts.std() * 0.1
    levels: list[list[float]] = []
    for p in pts.to_numpy():
        if levels and abs(p - np.mean(levels[-1])) <= tol:
            levels[-1].append(p)
        else:
            levels.append([p])
    last = float(df["close"].iloc[-1])
    out = [{"price": float(np.mean(g)), "touches": len(g),
            "type": "resistance" if np.mean(g) > last else "support"} for g in levels]
    out.sort(key=lambda d: (-d["touches"], abs(d["price"] - last)))
    return sorted(out[:max_levels], key=lambda d: d["price"])
