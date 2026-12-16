"""WebSocket da Binance Futures (fstream) com reconexão automática.

Streams usados:
* ``!miniTicker@arr``  — preço/volume de TODOS os ativos em uma conexão (scanner ao vivo).
* ``<symbol>@kline_<tf>`` — candles em tempo real (paper trading), agrupados em streams combinados.

A Binance encerra conexões a cada 24h e limita 1024 streams/conexão e 10 mensagens/s de entrada;
reconectamos com backoff e dividimos as assinaturas em lotes.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

import websockets

from quant_ai.config import get_settings

log = logging.getLogger(__name__)
MAX_STREAMS_PER_CONN = 200  # bem abaixo do limite de 1024


def combined_url(streams: list[str]) -> str:
    return f"{get_settings().binance_ws_url}/stream?streams=" + "/".join(streams)


async def stream(streams: list[str], max_backoff: float = 60.0) -> AsyncIterator[dict]:
    """Itera mensagens do stream combinado para sempre, reconectando quando necessário."""
    if len(streams) > MAX_STREAMS_PER_CONN:
        raise ValueError("divida as assinaturas em lotes (use multi_stream)")
    backoff = 1.0
    while True:
        try:
            async with websockets.connect(combined_url(streams), ping_interval=180, close_timeout=5) as ws:
                backoff = 1.0
                async for raw in ws:
                    msg = json.loads(raw)
                    yield msg.get("data", msg)
        except (OSError, websockets.WebSocketException) as e:
            log.warning("WebSocket caiu (%s); reconectando em %.0fs", e, backoff)
            await asyncio.sleep(backoff)
            backoff = min(max_backoff, backoff * 2)


async def multi_stream(streams: list[str]) -> AsyncIterator[dict]:
    """Abre várias conexões (lotes) e intercala as mensagens numa única fila."""
    q: asyncio.Queue = asyncio.Queue(maxsize=10_000)

    async def pump(batch):
        async for m in stream(batch):
            await q.put(m)

    tasks = [asyncio.create_task(pump(streams[i:i + MAX_STREAMS_PER_CONN]))
             for i in range(0, len(streams), MAX_STREAMS_PER_CONN)]
    try:
        while True:
            yield await q.get()
    finally:
        for t in tasks:
            t.cancel()


def parse_kline_event(ev: dict) -> dict | None:
    """Converte evento kline; retorna apenas quando a barra FECHOU (x=True) → evita usar barra parcial."""
    if ev.get("e") != "kline":
        return None
    k = ev["k"]
    if not k.get("x"):
        return None
    return {"symbol": k["s"], "interval": k["i"], "open_time": k["t"], "open": float(k["o"]),
            "high": float(k["h"]), "low": float(k["l"]), "close": float(k["c"]), "volume": float(k["v"]),
            "quote_volume": float(k["q"]), "trades": int(k["n"]), "taker_buy_base": float(k["V"]),
            "taker_buy_quote": float(k["Q"])}
