"""Cliente REST assíncrono para Binance Futures USDT-M (somente endpoints públicos).

* Controle de peso (token bucket + cabeçalho X-MBX-USED-WEIGHT-1M).
* Backoff exponencial; respeita Retry-After em 429/418.
* Cache TTL em memória para endpoints pouco voláteis (exchangeInfo).
* NÃO contém nenhuma rota de ordens: esta versão não executa operações.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
import pandas as pd

from quant_ai.config import get_settings
from quant_ai.data.ratelimit import WeightLimiter

log = logging.getLogger(__name__)

KLINE_COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore",
]

# Pesos oficiais (docs Binance USDT-M)
def _kline_weight(limit: int) -> int:
    if limit < 100:
        return 1
    if limit < 500:
        return 2
    if limit <= 1000:
        return 5
    return 10


class BinanceRestError(RuntimeError):
    pass


class GeoRestrictedError(BinanceRestError):
    """A Binance recusou o IP por restrição geográfica (HTTP 451 / 403)."""


class BinanceRestClient:
    def __init__(self, base_url: str | None = None, limiter: WeightLimiter | None = None,
                 client: httpx.AsyncClient | None = None, max_retries: int = 5):
        s = get_settings()
        self.base_url = base_url or s.binance_rest_url
        self.limit_per_min = s.binance_weight_limit_per_min
        self.limiter = limiter or WeightLimiter(s.binance_weight_limit_per_min, s.binance_weight_safety)
        self._client = client or httpx.AsyncClient(base_url=self.base_url, timeout=20.0)
        self._sem = asyncio.Semaphore(s.http_concurrency)
        self.max_retries = max_retries
        self._cache: dict[str, tuple[float, Any]] = {}

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def _get(self, path: str, params: dict | None = None, weight: int = 1,
                   cache_ttl: float = 0.0) -> Any:
        key = f"{path}?{sorted((params or {}).items())}"
        if cache_ttl and key in self._cache and time.monotonic() - self._cache[key][0] < cache_ttl:
            return self._cache[key][1]
        delay = 1.0
        for attempt in range(self.max_retries):
            await self.limiter.acquire(weight)
            async with self._sem:
                try:
                    r = await self._client.get(path, params=params)
                except httpx.ProxyError as e:
                    # proxy/firewall local recusou o host: não adianta repetir
                    raise GeoRestrictedError(f"host bloqueado pela rede local: {e}") from e
                except httpx.TransportError as e:
                    log.warning("erro de transporte %s (%s), tentativa %d", path, e, attempt + 1)
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
            used = r.headers.get("x-mbx-used-weight-1m")
            if used:
                self.limiter.sync_used_weight(int(used), self.limit_per_min)
            if r.status_code in (429, 418):
                retry_after = float(r.headers.get("retry-after", delay * 10))
                log.error("rate limit %s: aguardando %.0fs", r.status_code, retry_after)
                self.limiter.block_for(retry_after)
                delay *= 2
                continue
            if r.status_code in (451, 403) or (r.status_code == 200 and isinstance(_safe_json(r), dict)
                                              and "restricted location" in str(_safe_json(r).get("msg", ""))):
                raise GeoRestrictedError(f"Binance indisponível a partir deste IP ({r.status_code}): {r.text[:200]}")
            if r.status_code >= 500:
                await asyncio.sleep(delay)
                delay *= 2
                continue
            if r.status_code != 200:
                raise BinanceRestError(f"{path} {r.status_code}: {r.text[:300]}")
            data = r.json()
            if cache_ttl:
                self._cache[key] = (time.monotonic(), data)
            return data
        raise BinanceRestError(f"{path}: excedeu {self.max_retries} tentativas")

    # ---------------- endpoints ----------------
    async def ping(self) -> bool:
        await self._get("/fapi/v1/ping")
        return True

    async def exchange_info(self) -> dict:
        return await self._get("/fapi/v1/exchangeInfo", weight=1, cache_ttl=600)

    async def ticker_24h(self) -> list[dict]:
        return await self._get("/fapi/v1/ticker/24hr", weight=40)

    async def premium_index(self) -> list[dict]:
        """Mark price + funding rate atual de todos os ativos."""
        return await self._get("/fapi/v1/premiumIndex", weight=10)

    async def open_interest(self, symbol: str) -> dict:
        return await self._get("/fapi/v1/openInterest", {"symbol": symbol}, weight=1)

    async def open_interest_hist(self, symbol: str, period: str = "1h", limit: int = 200) -> pd.DataFrame:
        data = await self._get("/futures/data/openInterestHist",
                               {"symbol": symbol, "period": period, "limit": limit}, weight=1)
        df = pd.DataFrame(data)
        if df.empty:
            return df
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        for c in ("sumOpenInterest", "sumOpenInterestValue"):
            df[c] = df[c].astype(float)
        return df

    async def funding_history(self, symbol: str, start_ms: int | None = None, limit: int = 1000) -> pd.DataFrame:
        params: dict = {"symbol": symbol, "limit": limit}
        if start_ms:
            params["startTime"] = start_ms
        df = pd.DataFrame(await self._get("/fapi/v1/fundingRate", params, weight=1))
        if df.empty:
            return df
        df["fundingTime"] = pd.to_datetime(df["fundingTime"], unit="ms", utc=True)
        df["fundingRate"] = df["fundingRate"].astype(float)
        return df

    async def klines(self, symbol: str, interval: str, limit: int = 500,
                     start_ms: int | None = None, end_ms: int | None = None) -> pd.DataFrame:
        params: dict = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_ms is not None:
            params["startTime"] = start_ms
        if end_ms is not None:
            params["endTime"] = end_ms
        raw = await self._get("/fapi/v1/klines", params, weight=_kline_weight(limit))
        return klines_to_frame(raw)


def _safe_json(r: httpx.Response):
    try:
        return r.json()
    except Exception:
        return None


def klines_to_frame(raw: list[list]) -> pd.DataFrame:
    """Converte o formato de klines da Binance em DataFrame tipado e indexado por open_time (UTC)."""
    df = pd.DataFrame(raw, columns=KLINE_COLUMNS[: len(raw[0])] if raw else KLINE_COLUMNS)
    if df.empty:
        return df
    df = df.drop(columns=[c for c in ("ignore",) if c in df.columns])
    for c in ("open", "high", "low", "close", "volume", "quote_volume", "taker_buy_base", "taker_buy_quote"):
        df[c] = df[c].astype(float)
    df["trades"] = df["trades"].astype("int64")
    df["open_time"] = pd.to_datetime(df["open_time"].astype("int64"), unit="ms", utc=True)
    df["close_time"] = pd.to_datetime(df["close_time"].astype("int64"), unit="ms", utc=True)
    return df.set_index("open_time").sort_index()
