"""Controle de rate limit por peso (modelo da Binance: peso por minuto por IP).

Token bucket com reposição contínua + sincronização com o cabeçalho
``X-MBX-USED-WEIGHT-1M`` devolvido pela Binance.
"""
from __future__ import annotations

import asyncio
import time


class WeightLimiter:
    def __init__(self, limit_per_min: int, safety: float = 0.8, clock=time.monotonic):
        self.capacity = max(1.0, limit_per_min * safety)
        self.rate = self.capacity / 60.0  # peso reposto por segundo
        self.tokens = self.capacity
        self._clock = clock
        self._last = clock()
        self._lock = asyncio.Lock()
        self.blocked_until = 0.0

    def _refill(self) -> None:
        now = self._clock()
        self.tokens = min(self.capacity, self.tokens + (now - self._last) * self.rate)
        self._last = now

    def wait_time(self, weight: float) -> float:
        """Segundos necessários até haver ``weight`` disponível (sem consumir)."""
        self._refill()
        now = self._clock()
        if now < self.blocked_until:
            return self.blocked_until - now
        if self.tokens >= weight:
            return 0.0
        return (weight - self.tokens) / self.rate

    async def acquire(self, weight: float) -> None:
        weight = min(weight, self.capacity)
        async with self._lock:
            while True:
                wt = self.wait_time(weight)
                if wt <= 0:
                    self.tokens -= weight
                    return
                await asyncio.sleep(wt)

    def sync_used_weight(self, used_1m: int, limit_per_min: int) -> None:
        """Ajusta o bucket ao peso que a própria Binance diz que já usamos."""
        # Peso ainda disponível dentro do teto de segurança.
        remaining = self.capacity - used_1m
        self._refill()
        self.tokens = min(self.tokens, max(0.0, remaining))

    def block_for(self, seconds: float) -> None:
        self.blocked_until = max(self.blocked_until, self._clock() + seconds)
