"""Data lake em Parquet: var/lake/{dataset}/{SYMBOL}/{timeframe}.parquet

* Escrita idempotente (merge + deduplicação por índice temporal).
* Reamostragem causal de timeframes maiores a partir de menores.
* Verificação de lacunas.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from quant_ai.config import get_settings

TF_PANDAS = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1h", "2h": "2h",
             "4h": "4h", "1d": "1D", "1w": "W-MON"}
TF_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440, "1w": 10080}

OHLCV_AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
             "quote_volume": "sum", "trades": "sum", "taker_buy_base": "sum", "taker_buy_quote": "sum"}


class DataStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or get_settings().lake_dir)

    def path(self, dataset: str, symbol: str, name: str) -> Path:
        return self.root / dataset / symbol / f"{name}.parquet"

    def write(self, dataset: str, symbol: str, name: str, df: pd.DataFrame) -> int:
        if df is None or df.empty:
            return 0
        p = self.path(dataset, symbol, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            old = pd.read_parquet(p)
            df = pd.concat([old, df])
        df = df[~df.index.duplicated(keep="last")].sort_index()
        tmp = p.with_suffix(".tmp")
        df.to_parquet(tmp, compression="zstd")
        tmp.replace(p)  # escrita atômica
        return len(df)

    def read(self, dataset: str, symbol: str, name: str, start=None, end=None) -> pd.DataFrame:
        p = self.path(dataset, symbol, name)
        if not p.exists():
            return pd.DataFrame()
        df = pd.read_parquet(p)
        if start is not None:
            df = df[df.index >= _utc(start)]
        if end is not None:
            df = df[df.index <= _utc(end)]
        return df

    def symbols(self, dataset: str = "klines") -> list[str]:
        d = self.root / dataset
        return sorted(x.name for x in d.iterdir() if x.is_dir()) if d.exists() else []

    def last_timestamp(self, dataset: str, symbol: str, name: str):
        p = self.path(dataset, symbol, name)
        if not p.exists():
            return None
        idx = pd.read_parquet(p, columns=[]).index
        return idx.max() if len(idx) else None

    def candles(self, symbol: str, timeframe: str, base: str = "1h", **kw) -> pd.DataFrame:
        """Lê o timeframe pedido; se não existir, reamostra a partir de `base` (ou 5m/15m)."""
        df = self.read("klines", symbol, timeframe, **kw)
        if not df.empty:
            return df
        for b in (base, "15m", "5m"):
            if TF_MINUTES[b] < TF_MINUTES[timeframe]:
                src = self.read("klines", symbol, b, **kw)
                if not src.empty:
                    return resample_ohlcv(src, timeframe, TF_MINUTES[b])
        return pd.DataFrame()


def _utc(t) -> pd.Timestamp:
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def resample_ohlcv(df: pd.DataFrame, timeframe: str, base_minutes: int | None = None) -> pd.DataFrame:
    """Agrega OHLCV para um timeframe maior. Barras incompletas no final são descartadas
    (uma barra 4h só existe depois que as 4 barras de 1h fecharam → sem lookahead)."""
    rule = TF_PANDAS[timeframe]
    cols = {k: v for k, v in OHLCV_AGG.items() if k in df.columns}
    kw = {"label": "left", "closed": "left"}
    out = df.resample(rule, **kw).agg(cols)
    if base_minutes:
        counts = df["close"].resample(rule, **kw).count()
        expected = TF_MINUTES[timeframe] // base_minutes
        if timeframe == "1w":
            expected = 10080 // base_minutes
        out = out[counts >= expected]
    out = out.dropna(subset=["open", "close"])
    return out


def find_gaps(df: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Retorna intervalos onde faltam barras."""
    if len(df) < 2:
        return pd.DataFrame(columns=["after", "before", "missing_bars"])
    step = pd.Timedelta(minutes=TF_MINUTES[timeframe])
    d = df.index.to_series().diff()
    gaps = d[d > step]
    return pd.DataFrame({"after": gaps.index - gaps, "before": gaps.index,
                         "missing_bars": (gaps / step - 1).astype(int)}).reset_index(drop=True)
