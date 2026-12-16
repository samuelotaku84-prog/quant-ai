"""Detecção de regime de mercado — regras transparentes e causais.

Dois eixos independentes:
* Direção:   TREND_UP / TREND_DOWN / RANGE
    - inclinação da EMA longa normalizada pelo ATR e Efficiency Ratio de Kaufman.
* Volatilidade: HIGH_VOL / LOW_VOL / NORMAL_VOL  (percentil do ATR% numa janela longa)
    e dinâmica: EXPANSION / CONTRACTION / STABLE (ATR curto vs. ATR longo).

Os limiares são parâmetros explícitos (não otimizados em silêncio). Ver docs/FORMULAS.md.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from quant_ai.features.indicators import atr, efficiency_ratio, ema


@dataclass(frozen=True)
class RegimeParams:
    ema_len: int = 100
    slope_len: int = 20
    slope_thr: float = 0.02   # inclinação mínima da EMA longa, em ATRs por barra
    er_len: int = 30
    er_thr: float = 0.25      # eficiência mínima para considerar tendência
    vol_window: int = 500     # janela do percentil de volatilidade
    vol_hi: float = 0.80
    vol_lo: float = 0.20
    atr_fast: int = 10
    atr_slow: int = 50
    exp_thr: float = 1.15
    con_thr: float = 0.85


def classify(df: pd.DataFrame, p: RegimeParams = RegimeParams()) -> pd.DataFrame:
    c = df["close"]
    a = atr(df, 14)
    e = ema(c, p.ema_len)
    slope = (e - e.shift(p.slope_len)) / (a * p.slope_len)  # ATRs por barra
    er = efficiency_ratio(c, p.er_len)
    direction = pd.Series("RANGE", index=df.index, dtype=object)
    up = (slope > p.slope_thr) & (er > p.er_thr) & (c > e)
    dn = (slope < -p.slope_thr) & (er > p.er_thr) & (c < e)
    direction[up] = "TREND_UP"
    direction[dn] = "TREND_DOWN"

    atr_pct = a / c
    # janela fixa (min_periods=100) → o valor em t não depende do tamanho total da série
    pct = atr_pct.rolling(p.vol_window, min_periods=100).rank(pct=True)
    vol = pd.Series("NORMAL_VOL", index=df.index, dtype=object)
    vol[pct >= p.vol_hi] = "HIGH_VOL"
    vol[pct <= p.vol_lo] = "LOW_VOL"

    ratio = atr(df, p.atr_fast) / atr(df, p.atr_slow)
    dyn = pd.Series("STABLE", index=df.index, dtype=object)
    dyn[ratio >= p.exp_thr] = "EXPANSION"
    dyn[ratio <= p.con_thr] = "CONTRACTION"

    invalid = e.isna() | er.isna() | a.isna()
    direction[invalid] = None
    vol[pct.isna()] = None
    dyn[ratio.isna()] = None
    return pd.DataFrame({"direction": direction, "volatility": vol, "vol_dynamics": dyn,
                         "slope_atr": slope, "efficiency": er, "atr_pct_rank": pct, "atr_ratio": ratio})


def current_regime(df: pd.DataFrame, p: RegimeParams = RegimeParams()) -> dict:
    r = classify(df, p).iloc[-1]
    return {k: (None if (isinstance(v, float) and not np.isfinite(v)) else
                (round(float(v), 4) if isinstance(v, (float, np.floating)) else v)) for k, v in r.items()}
