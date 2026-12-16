"""Métricas de desempenho com intervalos de confiança. Fórmulas em docs/FORMULAS.md."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats


def max_drawdown(equity: pd.Series | np.ndarray) -> float:
    """Maior queda relativa pico→vale da curva de capital (fração positiva)."""
    e = np.asarray(equity, float)
    if e.size == 0:
        return 0.0
    peak = np.maximum.accumulate(e)
    return float(np.max((peak - e) / peak))


def max_drawdown_r(r: np.ndarray) -> float:
    """Drawdown máximo em R (soma acumulada de resultados em R)."""
    if len(r) == 0:
        return 0.0
    cum = np.concatenate([[0.0], np.cumsum(r)])
    return float(np.max(np.maximum.accumulate(cum) - cum))


def bootstrap_ci(x: np.ndarray, fn=np.mean, n_boot: int = 2000, alpha: float = 0.05, seed: int = 7) -> tuple[float, float]:
    x = np.asarray(x, float)
    if len(x) < 2:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    samples = rng.choice(x, size=(n_boot, len(x)), replace=True)
    vals = np.apply_along_axis(fn, 1, samples) if fn is not np.mean else samples.mean(axis=1)
    return float(np.quantile(vals, alpha / 2)), float(np.quantile(vals, 1 - alpha / 2))


def wilson_ci(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = wins / n
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return center - half, center + half


def sharpe_sortino_daily(trades: pd.DataFrame, initial_equity: float) -> tuple[float, float]:
    """Sharpe/Sortino anualizados (√365) sobre retornos DIÁRIOS do capital (dias sem trade = 0)."""
    if trades.empty:
        return float("nan"), float("nan")
    pnl = trades.set_index(pd.to_datetime(trades["exit_time"]))["pnl"].resample("1D").sum()
    days = pd.date_range(pd.to_datetime(trades["entry_time"]).min().floor("D"), pnl.index.max(), freq="1D")
    pnl = pnl.reindex(days, fill_value=0.0)
    eq = initial_equity + pnl.cumsum().shift(1, fill_value=0.0)
    ret = pnl / eq
    if len(ret) < 2 or ret.std() == 0:
        return float("nan"), float("nan")
    sharpe = ret.mean() / ret.std(ddof=1) * math.sqrt(365)
    downside = np.sqrt(np.mean(np.minimum(ret, 0) ** 2))
    sortino = ret.mean() / downside * math.sqrt(365) if downside > 0 else float("nan")
    return float(sharpe), float(sortino)


def summarize(trades: pd.DataFrame, initial_equity: float = 10_000.0) -> dict:
    """Resumo estatístico. Expectativa em R é a métrica principal (independe do tamanho de posição)."""
    if trades is None or trades.empty:
        return {"trades": 0}
    r = trades["net_r"].to_numpy(float)
    n = len(r)
    wins = r > 0
    gw, gl = r[wins].sum(), -r[~wins].sum()
    t_stat, p_two = (stats.ttest_1samp(r, 0.0) if n > 2 else (float("nan"), float("nan")))
    p_one = (p_two / 2 if t_stat > 0 else 1 - p_two / 2) if np.isfinite(p_two) else float("nan")
    eq = initial_equity + np.cumsum(trades["pnl"].to_numpy(float))
    sharpe, sortino = sharpe_sortino_daily(trades, initial_equity)
    exp_lo, exp_hi = bootstrap_ci(r)
    wr_lo, wr_hi = wilson_ci(int(wins.sum()), n)
    span_days = max(1.0, (pd.to_datetime(trades["exit_time"]).max() - pd.to_datetime(trades["entry_time"]).min()).total_seconds() / 86400)
    sr_per_trade = float(r.mean() / r.std(ddof=1)) if n > 1 and r.std(ddof=1) > 0 else float("nan")
    return {
        "trades": n,
        "trades_per_day": n / span_days,
        "win_rate": float(wins.mean()),
        "win_rate_ci": [wr_lo, wr_hi],
        "profit_factor": float(gw / gl) if gl > 0 else float("inf"),
        "expectancy_r": float(r.mean()),
        "expectancy_r_ci": [exp_lo, exp_hi],
        "median_r": float(np.median(r)),
        "avg_win_r": float(r[wins].mean()) if wins.any() else 0.0,
        "avg_loss_r": float(r[~wins].mean()) if (~wins).any() else 0.0,
        "total_r": float(r.sum()),
        "max_drawdown_r": max_drawdown_r(r),
        "net_return": float(eq[-1] / initial_equity - 1),
        "max_drawdown": max_drawdown(np.concatenate([[initial_equity], eq])),
        "sharpe": sharpe,
        "sortino": sortino,
        "sharpe_per_trade": sr_per_trade,
        "skew": float(stats.skew(r)) if n > 2 else float("nan"),
        "kurtosis": float(stats.kurtosis(r, fisher=False)) if n > 3 else float("nan"),
        "t_stat": float(t_stat),
        "p_value": float(p_one),  # H0: expectativa ≤ 0 (unicaudal)
        "fees_r": float(trades["fees_r"].mean()),
        "funding_r": float(trades["funding_r"].mean()),
        "slippage_r": float(trades["slippage_r"].mean()),
        "liquidations": int((trades["exit_reason"] == "liquidation").sum()),
        "exit_reasons": trades["exit_reason"].value_counts().to_dict(),
        "span_days": span_days,
    }


def clean(d):
    """Converte NaN/inf para None (JSON)."""
    if isinstance(d, dict):
        return {k: clean(v) for k, v in d.items()}
    if isinstance(d, (list, tuple)):
        return [clean(v) for v in d]
    if isinstance(d, (float, np.floating)):
        return float(d) if math.isfinite(d) else None
    if isinstance(d, np.integer):
        return int(d)
    return d
