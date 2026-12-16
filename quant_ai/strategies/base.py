"""Interface de estratégia + utilidades multi-timeframe causais."""
from __future__ import annotations

import hashlib
import itertools
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quant_ai.data.store import TF_MINUTES, resample_ohlcv
from quant_ai.features.indicators import atr, ema


@dataclass
class StrategySpec:
    name: str
    family: str
    hypothesis: str
    rules: list[str]
    default_params: dict
    param_grid: dict = field(default_factory=dict)
    version: str = "1.0"
    # Motivo da aposentadoria. Estratégia aposentada não entra no Lab padrão nem gera sinais:
    # reavaliá-la nos mesmos dados que a originaram seria teste contaminado.
    retired: str | None = None


class Strategy(ABC):
    spec: StrategySpec

    def __init__(self, **params):
        self.params = {**self.spec.default_params, **params}

    @property
    def name(self) -> str:
        return self.spec.name

    def param_hash(self) -> str:
        return hashlib.sha1(json.dumps(self.params, sort_keys=True).encode()).hexdigest()[:10]

    @abstractmethod
    def generate(self, df: pd.DataFrame) -> pd.DataFrame:
        """Retorna DataFrame com colunas signal (+1/−1/0), stop, target e reason, indexado como df.
        Deve usar apenas dados ≤ t para a linha t."""

    def max_bars(self) -> int:
        return int(self.params.get("max_bars", 96))

    @classmethod
    def grid(cls) -> list[dict]:
        g = cls.spec.param_grid
        if not g:
            return [dict(cls.spec.default_params)]
        keys = list(g)
        return [{**cls.spec.default_params, **dict(zip(keys, vals))} for vals in itertools.product(*g.values())]

    # helpers -----------------------------------------------------------
    @staticmethod
    def _frame(df, long_mask, short_mask, long_stop, short_stop, rr, reason_long, reason_short,
               long_target=None, short_target=None):
        out = pd.DataFrame(index=df.index)
        c = df["close"]
        sig = np.where(long_mask, 1, np.where(short_mask, -1, 0))
        out["signal"] = sig
        stop = np.where(sig == 1, long_stop, np.where(sig == -1, short_stop, np.nan))
        out["stop"] = stop
        risk = (c - out["stop"]).abs()
        tgt_l = c + rr * risk if long_target is None else long_target
        tgt_s = c - rr * risk if short_target is None else short_target
        out["target"] = np.where(sig == 1, tgt_l, np.where(sig == -1, tgt_s, np.nan))
        out["reason"] = np.where(sig == 1, reason_long, np.where(sig == -1, reason_short, ""))
        return out


def htf_feature(df: pd.DataFrame, base_tf: str, htf: str, fn) -> pd.Series:
    """Calcula ``fn(htf_df)`` no timeframe maior e alinha ao timeframe base SEM lookahead.

    A barra HTF que começa em T só é conhecida em T+H. A decisão na barra base t acontece em t+tf.
    Usa-se o último valor HTF com T+H ≤ t+tf (merge_asof para trás).
    """
    base_min = TF_MINUTES[base_tf]
    h = resample_ohlcv(df, htf, base_min)
    if h.empty:
        return pd.Series(np.nan, index=df.index)
    val = fn(h)
    known_at = val.index + pd.Timedelta(minutes=TF_MINUTES[htf])
    left = pd.DataFrame({"t": df.index + pd.Timedelta(minutes=base_min)})
    right = pd.DataFrame({"t": known_at, "v": val.to_numpy()}).dropna()
    m = pd.merge_asof(left, right, on="t", direction="backward")
    return pd.Series(m["v"].to_numpy(), index=df.index)


def htf_trend(df: pd.DataFrame, base_tf: str, htf: str, n: int = 50) -> pd.Series:
    """+1 se close HTF > EMA(n) HTF e a EMA sobe; −1 no oposto; 0 caso contrário."""
    def f(h):
        e = ema(h["close"], n)
        return pd.Series(np.where((h["close"] > e) & (e.diff() > 0), 1,
                                  np.where((h["close"] < e) & (e.diff() < 0), -1, 0)), index=h.index).where(e.notna())
    return htf_feature(df, base_tf, htf, f)


def atr_stop(df: pd.DataFrame, mult: float) -> tuple[pd.Series, pd.Series]:
    a = atr(df, 14)
    return df["close"] - mult * a, df["close"] + mult * a
