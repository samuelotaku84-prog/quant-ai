"""Testes anti-lookahead: calcular sobre a série truncada em t deve produzir EXATAMENTE os mesmos
valores até t que calcular sobre a série completa. Se uma função olhar o futuro, o teste falha."""
import numpy as np
import pandas as pd
import pytest

from quant_ai.features import indicators as ind
from quant_ai.features import structure as st
from quant_ai.regime.detector import classify
from quant_ai.strategies.library import REGISTRY

CUTS = [700, 1300, 2222]


def _same(a, b):
    if isinstance(a, pd.DataFrame):
        for c in a.columns:
            _same(a[c], b[c])
        return
    a, b = a.to_numpy(), b.to_numpy()
    if a.dtype == object or b.dtype == object:
        assert list(map(str, a)) == list(map(str, b))
    else:
        np.testing.assert_allclose(a.astype(float), b.astype(float), rtol=1e-9, atol=1e-9, equal_nan=True)


FUNCS = {
    "atr": lambda d: ind.atr(d), "rsi": lambda d: ind.rsi(d["close"]), "adx": lambda d: ind.adx(d),
    "bb": lambda d: ind.bollinger(d["close"]), "donchian": lambda d: ind.donchian(d, 20),
    "volz": lambda d: ind.volume_zscore(d), "er": lambda d: ind.efficiency_ratio(d["close"]),
    "pivots": lambda d: st.pivots(d, 3), "structure": lambda d: st.market_structure(d, 3),
    "sweeps": lambda d: st.liquidity_sweeps(d, 20), "regime": lambda d: classify(d),
}


@pytest.mark.parametrize("name", list(FUNCS))
def test_feature_is_causal(ohlcv, name):
    f = FUNCS[name]
    full = f(ohlcv)
    for cut in CUTS:
        part = f(ohlcv.iloc[:cut])
        _same(full.iloc[:cut], part)


@pytest.mark.parametrize("name", list(REGISTRY))
def test_strategy_signals_are_causal(ohlcv, name):
    strat = REGISTRY[name]()
    full = strat.generate(ohlcv)[["signal", "stop", "target"]]
    for cut in CUTS:
        part = strat.generate(ohlcv.iloc[:cut])[["signal", "stop", "target"]]
        _same(full.iloc[:cut - 1], part.iloc[:cut - 1])


def test_pivot_published_only_after_confirmation():
    idx = pd.date_range("2024", periods=11, freq="1h", tz="UTC")
    high = pd.Series([1, 2, 3, 4, 5, 9, 5, 4, 3, 2, 1], index=idx, dtype=float)
    df = pd.DataFrame({"high": high, "low": high - 0.5})
    pv = st.pivots(df, k=3)
    # pico na barra 5 só pode aparecer na barra 8 (5 + k)
    assert pv["ph"].iloc[:8].isna().all()
    assert pv["ph"].iloc[8] == 9
