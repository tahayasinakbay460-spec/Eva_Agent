"""Sabit pencereli istek sınırı (rate limit): "dakikada en fazla N istek".

Şimdilik sayaçlar süreç belleğinde tutuluyor; docker-compose kurulunca Redis'li sürüm,
aynı ``RateLimiter`` arayüzünün arkasında ``MemoryRateLimiter``'ın yerini alacak.
"""

import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Protocol

from fastapi import HTTPException, Request, status

from app.core.security import hash_token, request_token


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_s: float) -> bool:
        """Bir isteği say; ``key`` pencere içinde ``limit``'i aştıysa False döndür."""


class MemoryRateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    async def hit(self, key: str, limit: int, window_s: float) -> bool:
        now = time.monotonic()
        bucket = self._hits[key]
        while bucket and now - bucket[0] >= window_s:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True

    def reset(self) -> None:
        self._hits.clear()


def _client_key(request: Request, *, per_ip: bool = False) -> str:
    """Giriş yapmış istek oturumuna, yapmamış istek IP adresine göre sayılır.

    Sınır, kimlik doğrulamadan önce çalışır (pahalı işe gelmeden kessin); bu yüzden kullanıcıyı
    veritabanından değil token'ın özetinden tanır. Uydurma token'la sınırı aşmaya çalışan
    zaten 401 alır ve pahalı işe ulaşamaz."""
    found = None if per_ip else request_token(request)
    if found is not None:
        return f"tok:{hash_token(found[0])[:32]}"
    host = request.client.host if request.client else "unknown"
    return f"ip:{host}"


def rate_limited(
    scope: str, setting: str, *, per_ip: bool = False
) -> Callable[[Request], Awaitable[None]]:
    """Bağımlılık üretir. ``setting``, ``Settings`` içindeki dakikalık limit alanının adıdır.
    ``per_ip``: giriş, kod ve anahtar denemeleri her zaman IP'ye göre sayılır; yoksa her yeni
    oturum çereziyle sayaç sıfırlanır ve kaba kuvvet denemesi sınırsızlaşır."""

    async def dependency(request: Request) -> None:
        settings = request.app.state.settings
        limiter: RateLimiter = request.app.state.rate_limiter
        limit: int = getattr(settings, setting)
        key = f"{scope}:{_client_key(request, per_ip=per_ip)}"
        if not await limiter.hit(key, limit, 60.0):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests",
                headers={"Retry-After": "60"},
            )

    return dependency
