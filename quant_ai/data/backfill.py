"""Backfill do data lake a partir do arquivo oficial (e da API REST para o trecho mais recente, se disponível)."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta

import pandas as pd

from quant_ai.data.rest import BinanceRestClient, BinanceRestError, GeoRestrictedError
from quant_ai.data.store import TF_MINUTES, DataStore
from quant_ai.data.vision import BinanceVisionClient

log = logging.getLogger(__name__)


async def backfill_symbol(vision: BinanceVisionClient, store: DataStore, symbol: str, timeframes: list[str],
                          start: date, end: date, with_metrics: bool = True, with_funding: bool = True) -> dict:
    report: dict = {"symbol": symbol}
    for tf in timeframes:
        last = store.last_timestamp("klines", symbol, tf)
        s = max(start, (last + pd.Timedelta(minutes=1)).date()) if last is not None else start
        if s > end:
            report[tf] = "atualizado"
            continue
        df = await vision.klines_range(symbol, tf, s, end)
        report[tf] = store.write("klines", symbol, tf, df)
    if with_metrics:
        last = store.last_timestamp("metrics", symbol, "5m")
        s = max(start, last.date() + timedelta(days=1)) if last is not None else start
        if s <= end:
            report["metrics"] = store.write("metrics", symbol, "5m", await vision.metrics_range(symbol, s, end))
    if with_funding:
        report["funding"] = store.write("funding", symbol, "8h", await vision.funding_range(symbol, start, end))
    return report


async def backfill(symbols: list[str], timeframes: list[str], days: int, store: DataStore | None = None,
                   with_metrics: bool = True, with_funding: bool = True, concurrency: int = 3) -> list[dict]:
    store = store or DataStore()
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    sem = asyncio.Semaphore(concurrency)
    async with BinanceVisionClient(concurrency=12) as v:
        async def one(sym):
            async with sem:
                try:
                    r = await backfill_symbol(v, store, sym, timeframes, start, end, with_metrics, with_funding)
                    log.info("backfill %s", r)
                    return r
                except Exception as e:  # registra e segue com os outros ativos
                    log.exception("falha no backfill de %s", sym)
                    return {"symbol": sym, "error": str(e)}
        reports = await asyncio.gather(*[one(s) for s in symbols])
    await top_up_recent(symbols, timeframes, store)
    return list(reports)


async def top_up_recent(symbols: list[str], timeframes: list[str], store: DataStore) -> None:
    """Completa as últimas horas pela API REST (o arquivo tem ~1 dia de atraso). Ignora se bloqueado."""
    try:
        async with BinanceRestClient() as c:
            await c.ping()
            for sym in symbols:
                for tf in timeframes:
                    last = store.last_timestamp("klines", sym, tf)
                    start_ms = int(last.timestamp() * 1000) if last is not None else None
                    # pede só o necessário: barras faltantes + folga (peso 1 na Binance quando < 100)
                    if last is not None:
                        missing = int((pd.Timestamp.now(tz="UTC") - last) / pd.Timedelta(minutes=TF_MINUTES[tf])) + 2
                        limit = max(2, min(1000, missing))
                    else:
                        limit = 1000
                    try:
                        df = await c.klines(sym, tf, limit=limit, start_ms=start_ms)
                    except GeoRestrictedError:
                        raise
                    except BinanceRestError as e:  # um ativo com problema não para os demais
                        log.warning("REST %s %s: %s", sym, tf, e)
                        continue
                    if df.empty:
                        continue
                    # descarta a barra ainda em formação
                    df = df[df["close_time"] < pd.Timestamp.now(tz="UTC")]
                    store.write("klines", sym, tf, df)
    except BinanceRestError as e:
        log.info("complemento via REST ignorado: %s", e)
