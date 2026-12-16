"""Indicadores técnicos — funções puras e CAUSAIS (valor em t usa apenas dados ≤ t).

As fórmulas estão documentadas em docs/FORMULAS.md.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """ATR de Wilder: média móvel exponencial com alfa = 1/n do True Range."""
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    """ADX de Wilder com +DI e −DI."""
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    pdi = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    mdi = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({"adx": dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean(), "pdi": pdi, "mdi": mdi})


def bollinger(s: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    m = sma(s, n)
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return pd.DataFrame({"mid": m, "upper": m + k * sd, "lower": m - k * sd,
                         "width": (2 * k * sd) / m, "pct_b": (s - (m - k * sd)) / (2 * k * sd)})


def zscore(s: pd.Series, n: int) -> pd.Series:
    m = s.rolling(n, min_periods=n).mean()
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return (s - m) / sd.replace(0, np.nan)


def log_returns(s: pd.Series) -> pd.Series:
    return np.log(s / s.shift(1))


def realized_vol(s: pd.Series, n: int, bars_per_year: float) -> pd.Series:
    """Volatilidade realizada anualizada: desvio-padrão dos log-retornos × sqrt(barras/ano)."""
    return log_returns(s).rolling(n, min_periods=n).std() * np.sqrt(bars_per_year)


def rolling_percentile(s: pd.Series, n: int) -> pd.Series:
    """Percentil (0–1) do valor atual dentro da janela [t-n+1, t]. Causal."""
    return s.rolling(n, min_periods=n).rank(pct=True)


def donchian(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """Canal de Donchian das n barras ANTERIORES (exclui a barra atual → rompimento sem lookahead)."""
    return pd.DataFrame({"upper": df["high"].rolling(n, min_periods=n).max().shift(1),
                         "lower": df["low"].rolling(n, min_periods=n).min().shift(1)})


def volume_zscore(df: pd.DataFrame, n: int = 50) -> pd.Series:
    """Z-score do log do volume em USDT — detecta volume anormal."""
    return zscore(np.log1p(df["quote_volume"]), n)


def taker_imbalance(df: pd.DataFrame) -> pd.Series:
    """Desequilíbrio comprador/vendedor agressor: (buy − sell)/total ∈ [−1, 1].
    taker_buy_base = volume comprado a mercado; vendedor = volume − comprador."""
    buy = df["taker_buy_base"]
    sell = df["volume"] - buy
    return ((buy - sell) / df["volume"].replace(0, np.nan)).fillna(0.0)


def vwap_rolling(df: pd.DataFrame, n: int) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    return (tp * df["volume"]).rolling(n, min_periods=n).sum() / df["volume"].rolling(n, min_periods=n).sum()


def efficiency_ratio(s: pd.Series, n: int = 20) -> pd.Series:
    """Kaufman Efficiency Ratio: |P_t − P_{t−n}| / Σ|ΔP|. 1 = tendência limpa, 0 = ruído."""
    change = (s - s.shift(n)).abs()
    noise = s.diff().abs().rolling(n, min_periods=n).sum()
    return change / noise.replace(0, np.nan)


def volume_profile(df: pd.DataFrame, bins: int = 50) -> pd.DataFrame:
    """Perfil de volume (distribuição do volume por faixa de preço) da janela fornecida.
    Retorna POC (point of control) e value area (70%) via ``value_area``."""
    lo, hi = df["low"].min(), df["high"].max()
    if not np.isfinite(lo) or hi <= lo:
        return pd.DataFrame(columns=["price", "volume"])
    edges = np.linspace(lo, hi, bins + 1)
    tp = ((df["high"] + df["low"] + df["close"]) / 3).to_numpy()
    idx = np.clip(np.digitize(tp, edges) - 1, 0, bins - 1)
    vol = np.bincount(idx, weights=df["volume"].to_numpy(), minlength=bins)
    return pd.DataFrame({"price": (edges[:-1] + edges[1:]) / 2, "volume": vol})


def value_area(profile: pd.DataFrame, pct: float = 0.7) -> dict:
    if profile.empty:
        return {"poc": np.nan, "val": np.nan, "vah": np.nan}
    p = profile.reset_index(drop=True)
    poc_i = int(p["volume"].idxmax())
    total = p["volume"].sum()
    lo = hi = poc_i
    acc = p["volume"].iloc[poc_i]
    while acc < pct * total and (lo > 0 or hi < len(p) - 1):
        down = p["volume"].iloc[lo - 1] if lo > 0 else -1
        up = p["volume"].iloc[hi + 1] if hi < len(p) - 1 else -1
        if up >= down:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += down
    return {"poc": p["price"].iloc[poc_i], "val": p["price"].iloc[lo], "vah": p["price"].iloc[hi]}
