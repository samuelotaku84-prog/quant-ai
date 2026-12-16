"""Universo de ativos elegíveis (Binance Futures USDT-M perpétuos).

Duas fontes:
* ``live_universe``     — exchangeInfo + ticker 24h (API ao vivo).
* ``archive_universe``  — arquivo Vision: símbolos com dados recentes e volume suficiente.
  Também serve para montar o universo HISTÓRICO (inclui deslistados) usado nos backtests.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from quant_ai.config import get_settings
from quant_ai.data.rest import BinanceRestClient
from quant_ai.data.vision import BinanceVisionClient

log = logging.getLogger(__name__)

# Excluímos ativos que não são cripto "normais" para o laboratório (ex.: índices/ações tokenizadas),
# mas isso é configurável e fica registrado.
EXCLUDED_UNDERLYING = {"INDEX", "TRADFI", "EQUITY", "COMMODITY"}


def non_crypto_symbols() -> set[str]:
    import json
    from quant_ai.config import ROOT
    p = ROOT / "configuration" / "non_crypto_symbols.json"
    if not p.exists():
        return set()
    d = json.loads(p.read_text())
    return set(d.get("symbols", [])) | set(d.get("uncertain", []))


@dataclass
class Asset:
    symbol: str
    base_asset: str
    status: str
    onboard_date: str | None
    tick_size: float | None
    step_size: float | None
    quote_volume_24h: float | None
    eligible: bool
    reason: str
    source: str

    def dict(self):
        return asdict(self)


async def live_universe(client: BinanceRestClient, min_quote_volume: float | None = None) -> list[Asset]:
    min_qv = get_settings().min_quote_volume_24h if min_quote_volume is None else min_quote_volume
    info, tickers = await asyncio.gather(client.exchange_info(), client.ticker_24h())
    qv = {t["symbol"]: float(t["quoteVolume"]) for t in tickers}
    out = []
    for s in info["symbols"]:
        if s.get("quoteAsset") != "USDT" or s.get("contractType") != "PERPETUAL":
            continue
        filters = {f["filterType"]: f for f in s.get("filters", [])}
        vol = qv.get(s["symbol"])
        reason = "ok"
        eligible = True
        if s.get("status") != "TRADING":
            eligible, reason = False, f"status={s.get('status')}"
        elif s.get("underlyingType") in EXCLUDED_UNDERLYING or s["symbol"] in non_crypto_symbols():
            eligible, reason = False, f"underlying={s.get('underlyingType')}"
        elif vol is None or vol < min_qv:
            eligible, reason = False, f"volume24h<{min_qv:,.0f}"
        out.append(Asset(
            symbol=s["symbol"], base_asset=s["baseAsset"], status=s["status"],
            onboard_date=str(s.get("onboardDate")), tick_size=float(filters.get("PRICE_FILTER", {}).get("tickSize", 0) or 0),
            step_size=float(filters.get("LOT_SIZE", {}).get("stepSize", 0) or 0),
            quote_volume_24h=vol, eligible=eligible, reason=reason, source="live"))
    return out


async def archive_universe(vision: BinanceVisionClient, min_quote_volume: float | None = None,
                           ref_day: date | None = None, symbols: list[str] | None = None) -> list[Asset]:
    """Universo a partir do arquivo: usa o volume em USDT do dia de referência (padrão: ontem-1).

    Ativos sem arquivo no dia de referência são marcados como inativos (provavelmente deslistados).
    """
    min_qv = get_settings().min_quote_volume_24h if min_quote_volume is None else min_quote_volume
    ref_day = ref_day or (date.today() - timedelta(days=2))
    symbols = symbols or [s for s in await vision.list_um_symbols() if s.endswith("USDT")]

    excluded = non_crypto_symbols()

    async def one(sym: str) -> Asset:
        if sym in excluded:
            return Asset(sym, sym[:-4], "NON_CRYPTO", None, None, None, None, False,
                         "subjacente não-cripto (configuration/non_crypto_symbols.json)", "archive")
        df = await vision.klines_day(sym, "1d", ref_day)
        if df.empty:
            return Asset(sym, sym[:-4], "NO_RECENT_DATA", None, None, None, None, False,
                         f"sem arquivo em {ref_day}", "archive")
        qv = float(df["quote_volume"].iloc[-1])
        ok = qv >= min_qv
        return Asset(sym, sym[:-4], "TRADING", None, None, None, qv, ok,
                     "ok" if ok else f"volume({ref_day})<{min_qv:,.0f}", "archive")

    return list(await asyncio.gather(*[one(s) for s in symbols]))


async def resolve_universe(min_quote_volume: float | None = None) -> tuple[list[Asset], str]:
    """Tenta a API ao vivo; se estiver indisponível (ex.: bloqueio geográfico), usa o arquivo."""
    from quant_ai.data.rest import BinanceRestError
    try:
        async with BinanceRestClient() as c:
            return await live_universe(c, min_quote_volume), "live"
    except BinanceRestError as e:
        log.warning("API ao vivo indisponível (%s); usando arquivo Vision", e)
    async with BinanceVisionClient(concurrency=16) as v:
        return await archive_universe(v, min_quote_volume), "archive"
