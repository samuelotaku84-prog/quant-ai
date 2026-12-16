"""Cliente do arquivo histórico oficial da Binance (data.binance.vision).

Vantagens frente à API REST para backfill:
* não consome rate limit da API;
* contém ativos DESLISTADOS → permite universo histórico sem survivorship bias;
* cada arquivo tem um .CHECKSUM (SHA-256) — verificamos a integridade de todo download.

Limitação: arquivos diários ficam disponíveis com ~1 dia de atraso.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import re
import zipfile
from datetime import date, timedelta

import httpx
import pandas as pd

from quant_ai.config import get_settings

log = logging.getLogger(__name__)

S3_LIST_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
VALID_INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"}


class ChecksumError(RuntimeError):
    pass


class BinanceVisionClient:
    def __init__(self, client: httpx.AsyncClient | None = None, concurrency: int = 8, verify_checksum: bool = True):
        self.base = get_settings().binance_vision_url
        self._client = client or httpx.AsyncClient(timeout=60.0, follow_redirects=True)
        self._sem = asyncio.Semaphore(concurrency)
        self.verify_checksum = verify_checksum

    async def close(self):
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    # ---------------- listagem ----------------
    async def list_prefixes(self, prefix: str) -> list[str]:
        """Lista 'subpastas' do bucket S3 público (com paginação)."""
        out: list[str] = []
        marker = ""
        while True:
            params = {"prefix": prefix, "delimiter": "/"}
            if marker:
                params["marker"] = marker
            r = await self._client.get(S3_LIST_URL, params=params)
            r.raise_for_status()
            xml = r.text
            found = re.findall(r"<CommonPrefixes><Prefix>([^<]+)</Prefix></CommonPrefixes>", xml)
            out.extend(found)
            nxt = re.search(r"<NextMarker>([^<]+)</NextMarker>", xml)
            if "<IsTruncated>true</IsTruncated>" in xml and nxt:
                marker = nxt.group(1)
            else:
                break
        return out

    async def list_um_symbols(self) -> list[str]:
        """Todos os símbolos USDT-M com klines no arquivo (inclui deslistados)."""
        prefixes = await self.list_prefixes("data/futures/um/daily/klines/")
        return sorted(p.rstrip("/").split("/")[-1] for p in prefixes)

    # ---------------- download ----------------
    async def _fetch_zip_csv(self, path: str) -> bytes | None:
        url = f"{self.base}/{path}"
        async with self._sem:
            for attempt in range(4):
                try:
                    r = await self._client.get(url)
                    if r.status_code == 404:
                        return None
                    r.raise_for_status()
                    content = r.content
                    if self.verify_checksum:
                        c = await self._client.get(url + ".CHECKSUM")
                        if c.status_code == 200:
                            expected = c.text.split()[0].strip().lower()
                            got = hashlib.sha256(content).hexdigest()
                            if expected != got:
                                raise ChecksumError(f"checksum inválido para {path}")
                    with zipfile.ZipFile(io.BytesIO(content)) as z:
                        return z.read(z.namelist()[0])
                except (httpx.TransportError, httpx.HTTPStatusError) as e:
                    log.warning("falha %s (%s) tentativa %d", path, e, attempt + 1)
                    await asyncio.sleep(2 ** attempt)
        raise RuntimeError(f"não foi possível baixar {path}")

    async def klines_day(self, symbol: str, interval: str, day: date) -> pd.DataFrame:
        p = f"data/futures/um/daily/klines/{symbol}/{interval}/{symbol}-{interval}-{day.isoformat()}.zip"
        raw = await self._fetch_zip_csv(p)
        return parse_klines_csv(raw) if raw else pd.DataFrame()

    async def klines_month(self, symbol: str, interval: str, year: int, month: int) -> pd.DataFrame:
        p = f"data/futures/um/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{year:04d}-{month:02d}.zip"
        raw = await self._fetch_zip_csv(p)
        return parse_klines_csv(raw) if raw else pd.DataFrame()

    async def klines_range(self, symbol: str, interval: str, start: date, end: date) -> pd.DataFrame:
        """Baixa [start, end] usando arquivos mensais para meses completos e diários para o resto."""
        if interval not in VALID_INTERVALS:
            raise ValueError(interval)
        tasks = []
        cur = start
        today = date.today()
        while cur <= end:
            month_end = (cur.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            if cur.day == 1 and month_end <= end and month_end < today.replace(day=1):
                tasks.append(self.klines_month(symbol, interval, cur.year, cur.month))
                cur = month_end + timedelta(days=1)
            else:
                tasks.append(self.klines_day(symbol, interval, cur))
                cur += timedelta(days=1)
        frames = [f for f in await asyncio.gather(*tasks) if not f.empty]
        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames)
        df = df[~df.index.duplicated(keep="last")].sort_index()
        return df

    async def metrics_range(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        """Open interest e razões long/short (granularidade 5m)."""
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        raws = await asyncio.gather(*[
            self._fetch_zip_csv(f"data/futures/um/daily/metrics/{symbol}/{symbol}-metrics-{d.isoformat()}.zip")
            for d in days])
        frames = [pd.read_csv(io.BytesIO(r)) for r in raws if r]
        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames)
        df["create_time"] = pd.to_datetime(df["create_time"], utc=True)
        df = df.drop(columns=["symbol"]).set_index("create_time").sort_index()
        df = df[~df.index.duplicated(keep="last")]
        return df.astype(float)

    async def funding_range(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        months = []
        cur = start.replace(day=1)
        while cur <= end:
            months.append(cur)
            cur = (cur + timedelta(days=32)).replace(day=1)
        raws = await asyncio.gather(*[
            self._fetch_zip_csv(f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{m:%Y-%m}.zip")
            for m in months])
        frames = [pd.read_csv(io.BytesIO(r)) for r in raws if r]
        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames)
        df["calc_time"] = pd.to_datetime(df["calc_time"], unit="ms", utc=True)
        df = df.set_index("calc_time").sort_index()
        return df.rename(columns={"last_funding_rate": "funding_rate"})[["funding_rate", "funding_interval_hours"]]


def parse_klines_csv(raw: bytes) -> pd.DataFrame:
    """Aceita CSV com ou sem cabeçalho (arquivos antigos não têm)."""
    names = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
             "trades", "taker_buy_base", "taker_buy_quote", "ignore"]
    first = raw[:20].decode(errors="ignore")
    header = 0 if first.startswith("open_time") else None
    df = pd.read_csv(io.BytesIO(raw), header=header, names=names)
    df = df.drop(columns=["ignore"])
    df["open_time"] = pd.to_datetime(df["open_time"].astype("int64"), unit="ms", utc=True)
    df["close_time"] = pd.to_datetime(df["close_time"].astype("int64"), unit="ms", utc=True)
    df["trades"] = df["trades"].astype("int64")
    return df.set_index("open_time").sort_index()
