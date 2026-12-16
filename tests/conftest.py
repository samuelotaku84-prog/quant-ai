"""Fixtures. ATENÇÃO: as séries sintéticas aqui servem SOMENTE para verificar fórmulas e a
mecânica do código. Nenhum resultado de pesquisa do sistema usa dados sintéticos."""
import numpy as np
import pandas as pd
import pytest


def make_ohlcv(n=3000, seed=1, freq="1h", drift=0.0, vol=0.01, start="2024-01-01"):
    rng = np.random.default_rng(seed)
    ret = rng.normal(drift, vol, n)
    close = 100 * np.exp(np.cumsum(ret))
    open_ = np.concatenate([[100], close[:-1]])
    spread = np.abs(rng.normal(0, vol / 2, n)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.lognormal(10, 0.5, n)
    idx = pd.date_range(start, periods=n, freq=freq, tz="UTC")
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume,
                       "quote_volume": volume * close, "trades": 100,
                       "taker_buy_base": volume * rng.uniform(0.3, 0.7, n)}, index=idx)
    df["taker_buy_quote"] = df["taker_buy_base"] * close
    return df


@pytest.fixture
def ohlcv():
    return make_ohlcv()
