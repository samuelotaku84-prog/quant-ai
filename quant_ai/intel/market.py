"""Market Intelligence — contexto geral do mercado a partir de dados públicos.

Implementado com dados reais do data lake: regime do BTC multi-timeframe, correlação BTC↔altcoins
(30d vs 90d), amplitude de regimes, volatilidade agregada, funding e open interest agregados,
movimentos anormais. Notícias: leitor de feeds RSS configuráveis (configuration/news_feeds.json)
registrando origem, horário e confiabilidade. Notícias e sentimento NUNCA confirmam operações
automaticamente — são exibidos apenas como contexto.
"""
from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx
import numpy as np
import pandas as pd

from quant_ai.config import ROOT
from quant_ai.data.store import DataStore
from quant_ai.features import indicators as ind
from quant_ai.regime.detector import current_regime

log = logging.getLogger(__name__)


def btc_alt_correlation(store: DataStore, symbols: list[str]) -> dict:
    btc = store.candles("BTCUSDT", "1h")
    if btc.empty:
        return {}
    br = ind.log_returns(btc["close"])
    c30, c90 = [], []
    for s in symbols:
        if s == "BTCUSDT":
            continue
        df = store.candles(s, "1h")
        if df.empty:
            continue
        r = ind.log_returns(df["close"])
        j = pd.concat([r, br], axis=1, join="inner").dropna()
        if len(j) > 24 * 90:
            c30.append(j.iloc[-24 * 30:].corr().iloc[0, 1])
            c90.append(j.iloc[-24 * 90:].corr().iloc[0, 1])
    return {"avg_corr_30d": float(np.mean(c30)) if c30 else None, "avg_corr_90d": float(np.mean(c90)) if c90 else None,
            "n_alts": len(c30)}


def market_context(store: DataStore, symbols: list[str] | None = None) -> dict:
    symbols = symbols or store.symbols()
    out: dict = {"generated_at": datetime.now(timezone.utc).isoformat(), "btc": {}}
    for tf in ("1h", "4h", "1d"):
        df = store.candles("BTCUSDT", tf)
        if len(df) > 200:
            out["btc"][tf] = {**current_regime(df), "close": float(df["close"].iloc[-1]), "bar_time": df.index[-1].isoformat()}
    out["btc_alt_correlation"] = btc_alt_correlation(store, symbols)
    breadth = {"TREND_UP": 0, "TREND_DOWN": 0, "RANGE": 0}
    vol = {"HIGH_VOL": 0, "LOW_VOL": 0, "NORMAL_VOL": 0}
    fundings, movers = [], []
    for s in symbols:
        df = store.candles(s, "4h")
        if len(df) < 300:
            continue
        r = current_regime(df)
        if r.get("direction") in breadth:
            breadth[r["direction"]] += 1
        if r.get("volatility") in vol:
            vol[r["volatility"]] += 1
        f = store.read("funding", s, "8h")
        if not f.empty:
            fundings.append(float(f["funding_rate"].iloc[-1]))
        d1 = store.candles(s, "1h")
        if len(d1) > 200:
            ret = ind.log_returns(d1["close"])
            z = (ret.iloc[-24:].sum()) / (ret.iloc[-24 * 60:].std() * np.sqrt(24))
            movers.append({"symbol": s, "ret_24h": float(np.exp(ret.iloc[-24:].sum()) - 1), "z": float(z)})
    out["regime_breadth_4h"] = breadth
    out["volatility_breadth_4h"] = vol
    out["funding"] = {"mean": float(np.mean(fundings)) if fundings else None,
                      "share_positive": float(np.mean(np.array(fundings) > 0)) if fundings else None}
    out["abnormal_moves"] = sorted([m for m in movers if abs(m["z"]) > 2], key=lambda m: -abs(m["z"]))[:10]
    out["news"] = load_cached_news()
    out["disclaimer"] = "Contexto informativo. Notícias e sentimento não confirmam operações."
    return out


# ------------------------------------------------------------------ notícias (RSS)
FEEDS_FILE = ROOT / "configuration" / "news_feeds.json"
NEWS_CACHE = ROOT / "var" / "news.json"


def parse_rss(xml_text: str, source: str, reliability: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        try:
            ts = parsedate_to_datetime(pub).astimezone(timezone.utc).isoformat() if pub else None
        except (TypeError, ValueError):
            ts = None
        items.append({"title": title, "link": link, "published_at": ts, "source": source,
                      "reliability": reliability, "retrieved_at": datetime.now(timezone.utc).isoformat()})
    return items


def fetch_news() -> list[dict]:
    if not FEEDS_FILE.exists():
        return []
    feeds = json.loads(FEEDS_FILE.read_text()).get("feeds", [])
    out = []
    for f in feeds:
        try:
            r = httpx.get(f["url"], timeout=15, follow_redirects=True)
            r.raise_for_status()
            out += parse_rss(r.text, f["name"], f.get("reliability", "não informada"))
        except Exception as e:
            log.warning("feed %s indisponível: %s", f.get("name"), type(e).__name__)
    out.sort(key=lambda x: x["published_at"] or "", reverse=True)
    NEWS_CACHE.parent.mkdir(exist_ok=True)
    NEWS_CACHE.write_text(json.dumps(out[:200], ensure_ascii=False))
    return out


def load_cached_news() -> list[dict]:
    return json.loads(NEWS_CACHE.read_text())[:30] if NEWS_CACHE.exists() else []
