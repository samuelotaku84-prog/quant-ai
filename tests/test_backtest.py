import numpy as np
import pandas as pd
import pytest

from quant_ai.backtest.engine import CostModel, RiskModel, run_backtest
from quant_ai.backtest.metrics import max_drawdown, max_drawdown_r, summarize, wilson_ci
from quant_ai.backtest.validation import benjamini_hochberg, deflated_sharpe, monte_carlo, walk_forward_windows


def bars(rows, start="2024-01-01"):
    idx = pd.date_range(start, periods=len(rows), freq="1h", tz="UTC")
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float)
    df["volume"] = 1.0
    return df


def sig(df, i, d, stop, target):
    s = pd.DataFrame({"signal": 0, "stop": np.nan, "target": np.nan}, index=df.index)
    s.iloc[i] = [d, stop, target]
    return s


ZERO = CostModel(taker_fee=0, maker_fee=0, slippage_atr_frac=0, assumed_funding_8h=0)
RISK = RiskModel(risk_per_trade=0.01, max_leverage=100, initial_equity=10_000)
FLAT = [[100, 101, 99, 100]] * 20  # 20 barras de aquecimento do ATR


def test_entry_next_open_and_target_hit():
    df = bars(FLAT + [[100, 100.5, 99.5, 100], [100, 100.5, 99.5, 100.2], [100.2, 104.5, 100, 104]])
    t = run_backtest(df, sig(df, 20, 1, 98, 104), costs=ZERO, risk=RISK).trades.iloc[0]
    assert t.entry == 100.0 and t.entry_time == df.index[21]
    assert t.exit_reason == "target" and t.exit == 104
    assert t.net_r == pytest.approx(2.0)
    assert t.pnl == pytest.approx(200.0)  # 1% de 10k = 100 por R


def test_stop_first_when_both_touched_same_bar():
    df = bars(FLAT + [[100, 100, 100, 100], [100, 100, 100, 100], [100, 105, 97, 101]])
    t = run_backtest(df, sig(df, 20, 1, 98, 104), costs=ZERO, risk=RISK).trades.iloc[0]
    assert t.exit_reason == "stop" and t.net_r == pytest.approx(-1.0)


def test_gap_through_stop_fills_at_open():
    df = bars(FLAT + [[100, 100, 100, 100], [100, 100.5, 99.5, 100], [95, 96, 94, 95]])
    t = run_backtest(df, sig(df, 20, 1, 98, 104), costs=ZERO, risk=RISK).trades.iloc[0]
    assert t.exit == 95 and t.net_r == pytest.approx(-2.5)


def test_short_and_fees():
    costs = CostModel(taker_fee=0.001, maker_fee=0, slippage_atr_frac=0, assumed_funding_8h=0)
    df = bars(FLAT + [[100, 100, 100, 100], [100, 100.2, 99.8, 100], [100, 100, 95.5, 96]])
    t = run_backtest(df, sig(df, 20, -1, 102, 96), costs=costs, risk=RISK).trades.iloc[0]
    assert t.direction == -1 and t.exit_reason == "target"
    assert t.gross_r == pytest.approx(2.0)
    # qty = 100/2 = 50; taxas = 50*100*0.001 + 50*96*0.001 = 9.8 → 0.098 R
    assert t.fees_r == pytest.approx(0.098)
    assert t.net_r == pytest.approx(2.0 - 0.098)


def test_liquidation_before_stop_with_high_leverage():
    # Só ocorre com risco > 100% do capital: 150% de risco, stop a 25% → alavancagem 6x,
    # liquidação ~16,2% abaixo da entrada (83,8), antes do stop (75).
    risk = RiskModel(risk_per_trade=1.5, max_leverage=20, initial_equity=10_000)
    df = bars(FLAT + [[100, 100, 100, 100], [100, 100, 100, 100], [100, 100, 80, 85]])
    t = run_backtest(df, sig(df, 20, 1, 75, 150), costs=ZERO, risk=risk).trades.iloc[0]
    assert t.exit_reason == "liquidation"
    assert t.leverage == pytest.approx(6)
    assert t.pnl == pytest.approx(-10_000)  # margem inteira perdida


def test_normal_sizing_never_liquidates():
    risk = RiskModel(risk_per_trade=0.02, max_leverage=20, initial_equity=10_000)
    df = bars(FLAT + [[100, 100, 100, 100], [100, 100, 100, 100], [100, 100, 80, 85]])
    t = run_backtest(df, sig(df, 20, 1, 99, 150), costs=ZERO, risk=risk).trades.iloc[0]
    assert t.exit_reason == "stop"


def test_time_exit_and_no_overlap():
    df = bars(FLAT + [[100, 100.5, 99.5, 100]] * 10)
    s = sig(df, 20, 1, 90, 120)
    s.iloc[22] = [1, 90, 120]  # sinal durante a posição aberta deve ser ignorado
    res = run_backtest(df, s, costs=ZERO, risk=RISK, max_bars=4)
    assert res.n == 1 and res.trades.iloc[0].exit_reason == "time" and res.trades.iloc[0].bars_held == 4


def test_real_funding_is_charged_to_long():
    df = bars(FLAT + [[100, 100.5, 99.5, 100]] * 12)
    funding = pd.DataFrame({"funding_rate": [0.001]}, index=[df.index[25]])
    res = run_backtest(df, sig(df, 20, 1, 90, 120), costs=ZERO, risk=RISK, funding=funding, max_bars=8)
    t = res.trades.iloc[0]
    # notional = 10 * 100 = 1000 ; funding = 1 USDT = 0.01 R
    assert t.funding_r == pytest.approx(0.01)
    assert res.assumptions["funding_source"] == "binance_archive"


def test_metrics():
    assert max_drawdown([100, 120, 90, 130]) == pytest.approx(0.25)
    assert max_drawdown_r(np.array([1, -1, -1, 2])) == pytest.approx(2)
    lo, hi = wilson_ci(50, 100)
    assert lo < 0.5 < hi
    tr = pd.DataFrame({"net_r": [1, -1, 2, -1], "pnl": [100, -100, 200, -100], "fees_r": 0.0, "funding_r": 0.0,
                       "slippage_r": 0.0, "exit_reason": ["target", "stop", "target", "stop"],
                       "entry_time": pd.date_range("2024", periods=4, freq="1D", tz="UTC"),
                       "exit_time": pd.date_range("2024-01-01 12:00", periods=4, freq="1D", tz="UTC")})
    s = summarize(tr)
    assert s["win_rate"] == 0.5 and s["profit_factor"] == pytest.approx(1.5) and s["expectancy_r"] == 0.25


def test_bh_and_dsr_and_mc():
    rej, adj = benjamini_hochberg([0.001, 0.02, 0.5, 0.9], q=0.05)
    assert list(rej) == [True, True, False, False]
    assert adj[0] == pytest.approx(0.004)
    # Mais tentativas → DSR menor para o mesmo SR
    assert deflated_sharpe(0.15, 200, 0, 3, 1) > deflated_sharpe(0.15, 200, 0, 3, 100)
    mc = monte_carlo(np.array([1.0, -1.0] * 50 + [2.0] * 10))
    assert 0 <= mc["prob_total_r_le_0"] <= 1 and mc["max_dd_r_p95"] >= mc["max_dd_r_p50"]


def test_walk_forward_windows_do_not_overlap():
    idx = pd.date_range("2024", periods=1000, freq="1h", tz="UTC")
    w = walk_forward_windows(idx, 5)
    assert len(w) == 5
    for (_, tr_e, te_s, te_e) in w:
        assert tr_e < te_s <= te_e
    for a, b in zip(w, w[1:]):
        assert a[3] < b[2]


def test_random_walk_has_no_edge(ohlcv):
    """Sanidade: em passeio aleatório, nenhuma estratégia deve parecer significativa após custos."""
    from quant_ai.strategies.library import REGISTRY
    for name, cls in REGISTRY.items():
        res = run_backtest(ohlcv, cls().generate(ohlcv), costs=CostModel(), risk=RISK, max_bars=48)
        if res.n >= 30:
            s = summarize(res.trades)
            assert s["p_value"] > 0.001, name
