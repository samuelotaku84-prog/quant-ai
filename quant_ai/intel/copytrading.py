"""Copy Trading Intelligence — camada COMPLEMENTAR de inteligência. Nunca copia operações.

Fontes usadas (somente públicas, com origem e horário registrados):
1. Posicionamento agregado dos top traders da Binance (arquivo oficial 'metrics':
   count_toptrader_long_short_ratio = razão long/short em CONTAS dos top traders;
   sum_toptrader_long_short_ratio  = razão long/short em POSIÇÃO dos top traders).
   → identifica concentração de interesse por ativo e mudanças bruscas.
2. Estatísticas de traders individuais importadas pelo usuário de páginas públicas
   (JSON em var/traders/*.json com série de ROI/PnL). A Binance não oferece API pública oficial
   para o leaderboard; por isso NÃO fazemos scraping, e não presumimos acesso a posições privadas.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from quant_ai.backtest.metrics import clean
from quant_ai.config import ROOT
from quant_ai.data.store import DataStore

TRADERS_DIR = ROOT / "var" / "traders"


def top_trader_positioning(store: DataStore, symbols: list[str] | None = None) -> list[dict]:
    out = []
    for s in symbols or store.symbols("metrics"):
        m = store.read("metrics", s, "5m")
        if m.empty or "sum_toptrader_long_short_ratio" not in m:
            continue
        pos = m["sum_toptrader_long_short_ratio"].dropna()
        acc = m["count_toptrader_long_short_ratio"].dropna()
        if len(pos) < 300:
            continue
        chg = pos.iloc[-1] / pos.iloc[-289] - 1  # 24h
        hist = pos.pct_change(288).dropna()
        z = (chg - hist.mean()) / hist.std() if hist.std() > 0 else np.nan
        out.append({"symbol": s, "source": "data.binance.vision metrics (oficial Binance)",
                    "as_of": pos.index[-1].isoformat(),
                    "top_position_ls_ratio": float(pos.iloc[-1]), "top_account_ls_ratio": float(acc.iloc[-1]),
                    "position_ratio_change_24h": float(chg), "position_ratio_change_z": float(z),
                    "position_ratio_pctile_180d": float((pos <= pos.iloc[-1]).mean())})
    return sorted(out, key=lambda r: -abs(r["position_ratio_change_z"] if np.isfinite(r["position_ratio_change_z"]) else 0))


def trader_stats(series: pd.Series) -> dict:
    """Métricas a partir de uma série pública de ROI acumulado (fração) indexada por data."""
    eq = (1 + series.astype(float)).clip(lower=1e-9)
    daily = eq.pct_change().dropna()
    peak = eq.cummax()
    return {"days": int(len(series)), "roi_total": float(series.iloc[-1]),
            "max_drawdown": float(((peak - eq) / peak).max()),
            "positive_day_frac": float((daily > 0).mean()) if len(daily) else None,
            "daily_vol": float(daily.std()) if len(daily) > 1 else None,
            "sharpe_daily_ann": float(daily.mean() / daily.std() * np.sqrt(365)) if len(daily) > 1 and daily.std() > 0 else None,
            "consistency": float((daily.rolling(7).sum() > 0).mean()) if len(daily) > 7 else None}


def load_traders() -> list[dict]:
    """Formato esperado de var/traders/<id>.json:
    {"name": ..., "source_url": ..., "retrieved_at": ISO, "reliability": "alta|média|baixa",
     "roi_series": {"2026-01-01": 0.0, ...}, "symbols": {"BTCUSDT": 0.4, ...}, "trades_per_week": 12}"""
    out = []
    if not TRADERS_DIR.exists():
        return out
    for p in sorted(TRADERS_DIR.glob("*.json")):
        d = json.loads(p.read_text())
        ser = pd.Series(d.get("roi_series", {}))
        ser.index = pd.to_datetime(ser.index)
        out.append({"id": p.stem, "name": d.get("name"), "source_url": d.get("source_url"),
                    "retrieved_at": d.get("retrieved_at"), "reliability": d.get("reliability", "não informada"),
                    "symbols": d.get("symbols", {}), "trades_per_week": d.get("trades_per_week"),
                    "stats": trader_stats(ser.sort_index()) if len(ser) > 1 else {}})
    return out


def interest_concentration(traders: list[dict]) -> dict:
    agg: dict[str, float] = {}
    for t in traders:
        for s, w in (t.get("symbols") or {}).items():
            agg[s] = agg.get(s, 0) + float(w)
    tot = sum(agg.values()) or 1
    return dict(sorted(((k, v / tot) for k, v in agg.items()), key=lambda x: -x[1]))


def status() -> dict:
    store = DataStore()
    traders = load_traders()
    return clean({"generated_at": datetime.now(timezone.utc).isoformat(),
                  "top_trader_positioning": top_trader_positioning(store)[:40],
                  "traders": traders, "interest_concentration": interest_concentration(traders),
                  "notes": ["Nenhuma operação é copiada automaticamente.",
                            "Posições privadas não são acessadas nem presumidas.",
                            "Traders individuais: importação manual de estatísticas públicas (var/traders/*.json); "
                            "a Binance não oferece API pública oficial do leaderboard."]})
