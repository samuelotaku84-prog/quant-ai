"""Backtesting Engine — simulação trade a trade, conservadora e sem lookahead.

Convenções (documentadas em docs/FORMULAS.md e docs/VALIDATION.md):
* A estratégia decide no FECHAMENTO da barra t usando dados ≤ t.
* A entrada ocorre na ABERTURA da barra t+1 (+ slippage contra nós).
* Stop/alvo são verificados a partir da barra de entrada. Se stop E alvo forem tocados na mesma
  barra, assume-se o STOP (pior caso, pois a ordem intrabarra é desconhecida).
* Gap através do stop: execução no preço de abertura (pior que o stop).
* Taxas: taker na entrada e no stop; alvo como taker por padrão (conservador; configurável).
* Funding: cobrado/recebido a cada evento de funding durante a posição, usando a taxa REAL do
  arquivo da Binance quando disponível; caso contrário, uma suposição explícita registrada no resultado.
* Alavancagem simulada (margem isolada): se o preço de liquidação for atingido antes do stop,
  a operação é encerrada como liquidação e a margem é perdida.
* Uma posição por ativo por vez (sem piramidação).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from quant_ai.config import get_settings
from quant_ai.features.indicators import atr as _atr


@dataclass
class CostModel:
    taker_fee: float = field(default_factory=lambda: get_settings().taker_fee)
    maker_fee: float = field(default_factory=lambda: get_settings().maker_fee)
    slippage_atr_frac: float = field(default_factory=lambda: get_settings().slippage_atr_frac)
    target_as_maker: bool = False
    assumed_funding_8h: float = 0.0001  # usado SOMENTE se não houver série real de funding


@dataclass
class RiskModel:
    risk_per_trade: float = 0.01    # fração do capital arriscada até o stop
    max_leverage: float = 10.0
    maintenance_margin: float = 0.005
    initial_equity: float = 10_000.0
    compounding: bool = False       # False → métricas em R não dependem da ordem dos trades


@dataclass
class Trade:
    symbol: str
    strategy: str
    direction: int
    signal_time: pd.Timestamp
    entry_time: pd.Timestamp
    entry: float
    stop: float
    target: float
    exit_time: pd.Timestamp
    exit: float
    exit_reason: str
    bars_held: int
    risk_per_unit: float
    gross_r: float
    fees_r: float
    slippage_r: float
    funding_r: float
    net_r: float
    notional: float
    leverage: float
    pnl: float
    regime: str | None = None

    def dict(self):
        d = asdict(self)
        for k in ("signal_time", "entry_time", "exit_time"):
            d[k] = pd.Timestamp(d[k]).isoformat()
        return d


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    equity: pd.Series
    assumptions: dict

    @property
    def n(self) -> int:
        return len(self.trades)


def _funding_events(funding: pd.DataFrame | None, start, end) -> pd.Series | None:
    if funding is None or funding.empty:
        return None
    f = funding["funding_rate"]
    return f[(f.index > start) & (f.index <= end)]


def run_backtest(df: pd.DataFrame, signals: pd.DataFrame, symbol: str = "?", strategy: str = "?",
                 costs: CostModel | None = None, risk: RiskModel | None = None,
                 funding: pd.DataFrame | None = None, max_bars: int = 96,
                 regimes: pd.Series | None = None) -> BacktestResult:
    """Executa o backtest.

    ``signals`` deve ter colunas ``signal`` (+1/−1/0), ``stop`` e ``target`` (preços absolutos),
    calculadas no fechamento de cada barra com dados ≤ t.
    """
    costs = costs or CostModel()
    risk = risk or RiskModel()
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    idx = df.index
    a = _atr(df, 14).to_numpy(float)
    sig = signals["signal"].reindex(idx).fillna(0).to_numpy(int)
    stops = signals["stop"].reindex(idx).to_numpy(float)
    targets = signals["target"].reindex(idx).to_numpy(float)
    n = len(df)
    trades: list[Trade] = []
    equity = risk.initial_equity
    i = 0
    funding_src = "binance_archive" if funding is not None and not funding.empty else \
        f"assumed_{costs.assumed_funding_8h:.4%}_per_8h"
    while i < n - 1:
        d = sig[i]
        if d == 0 or not np.isfinite(stops[i]) or not np.isfinite(targets[i]) or not np.isfinite(a[i]):
            i += 1
            continue
        e_i = i + 1
        slip = costs.slippage_atr_frac * a[i]
        entry = o[e_i] + d * slip
        stop, target = stops[i], targets[i]
        risk_unit = (entry - stop) * d
        # Sinal inválido após a abertura (gap passou do stop ou do alvo): descartado, sem trade.
        if risk_unit <= 0 or (target - entry) * d <= 0:
            i += 1
            continue
        # Dimensionamento: arrisca risk_per_trade do capital até o stop; limitado pela alavancagem.
        base_equity = equity if risk.compounding else risk.initial_equity
        qty = base_equity * risk.risk_per_trade / risk_unit
        notional = qty * entry
        lev = notional / base_equity
        if lev > risk.max_leverage:
            qty *= risk.max_leverage / lev
            notional = qty * entry
            lev = risk.max_leverage
        margin = notional / lev
        # Preço de liquidação aproximado (margem isolada)
        liq = entry * (1 - d * (1 / lev - risk.maintenance_margin))

        exit_px, reason, x_i = None, None, None
        last = min(n - 1, e_i + max_bars - 1)
        for j in range(e_i, last + 1):
            if d == 1:
                hit_liq = l[j] <= liq and liq > stop   # liquidação só importa se vier antes do stop
                hit_stop = l[j] <= stop
                hit_tgt = h[j] >= target
            else:
                hit_liq = h[j] >= liq and liq < stop
                hit_stop = h[j] >= stop
                hit_tgt = l[j] <= target
            if hit_liq:
                exit_px, reason, x_i = liq, "liquidation", j
                break
            if hit_stop:
                gap_px = o[j] if j > e_i and (o[j] - stop) * d < 0 else stop
                exit_px, reason, x_i = gap_px - d * slip, "stop", j
                break
            if hit_tgt:
                px = o[j] if j > e_i and (o[j] - target) * d > 0 else target
                exit_px, reason, x_i = px, "target", j
                break
        if exit_px is None:
            x_i = last
            exit_px, reason = c[x_i] - d * slip, ("time" if x_i == e_i + max_bars - 1 else "end_of_data")

        gross = (exit_px - entry) * d * qty
        exit_fee_rate = costs.maker_fee if (reason == "target" and costs.target_as_maker) else costs.taker_fee
        fees = notional * costs.taker_fee + qty * exit_px * exit_fee_rate
        # funding: posição comprada paga taxa positiva; vendida recebe
        fev = _funding_events(funding, idx[e_i], idx[x_i])
        if fev is not None:
            fund = float(fev.sum()) * notional * d
        else:
            hours = (idx[x_i] - idx[e_i]).total_seconds() / 3600 + _bar_hours(idx)
            fund = costs.assumed_funding_8h * (hours // 8) * notional  # suposição conservadora: sempre paga
        pnl = gross - fees - fund
        if reason == "liquidation":
            pnl = -margin - fees
        r_cash = qty * risk_unit
        slip_cash = 2 * slip * qty if reason != "target" else slip * qty
        t = Trade(symbol, strategy, d, idx[i], idx[e_i], entry, stop, target, idx[x_i], exit_px, reason,
                  x_i - e_i + 1, risk_unit, gross / r_cash + slip_cash / r_cash, fees / r_cash, slip_cash / r_cash,
                  fund / r_cash, pnl / r_cash, notional, lev, pnl,
                  regime=(str(regimes.iloc[i]) if regimes is not None else None))
        trades.append(t)
        equity += pnl
        i = x_i + 1  # sem sobreposição: próximo sinal só após a saída
    tdf = pd.DataFrame([t.__dict__ for t in trades])
    eq = pd.Series(dtype=float)
    if not tdf.empty:
        eq = risk.initial_equity + tdf.set_index("exit_time")["pnl"].cumsum()
    return BacktestResult(tdf, eq, {"costs": asdict(costs), "risk": asdict(risk), "funding_source": funding_src,
                                     "max_bars": max_bars, "fill_model": "next_open; stop-first on ambiguous bars"})


def _bar_hours(idx: pd.DatetimeIndex) -> float:
    return (idx[1] - idx[0]).total_seconds() / 3600 if len(idx) > 1 else 0.0
