"""``AvatarProvider`` için kendi yüz sunucumuzun adaptörü (``face_server/``, ADR 0014).

LemonSlice'la aynı biçimde çalışır: sunucu bizim LiveKit odamıza "eva-avatar" olarak katılır,
sesi odanın standart avatar kanalından (data stream) alır, konuşan yüzü ve sesi odaya basar.
Fark, modelin bizim GPU'muzda çalışmasıdır (şimdilik SoulX-FlashHead hedefleniyor).

- ``POST {api_url}/sessions``: çok parçalı; ``payload`` (oda adresi, avatar token'ı, süreler)
  + kullanıcının rızalı fotoğrafı (bizim şifreli depomuzdan, yalnızca bu görüşme için; sunucu
  diske yazmaz). Cevap: ``session_id``.
- ``POST {api_url}/sessions/{id}/control`` ``{"event": "terminate"}``: görüşme bitince.
- Ses 16 kHz PCM; sunucu "başladım / bitirdim" bildirimlerini yollar.

Sunucuya erişim ortak gizli anahtarla (``FACE_SERVER_API_KEY``); asla loglanmaz, istemciye
gitmez. Sunucu yerelde de çalışabildiği için LiveKit adresinin herkese açık olması gerekmez;
ama sunucu başka makinedeyse (kiralık GPU) LiveKit adresine oradan ulaşılabilmelidir.
"""

import itertools
import json
import os
from collections.abc import Sequence
from typing import Any, Literal

import httpx

from app.providers.base import (
    AudioFormat,
    AvatarSessionRequest,
    EnrollmentSample,
    ProviderAssetRef,
    ProviderError,
)
from app.providers.http import ssl_context

PCM_16K = AudioFormat(sample_rate=16_000)
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})


class _UnavailableError(ProviderError):
    """Sunucu dolu ya da hiç ulaşılamadı: istek ona hiç varmadı, başkası denenebilir."""


def _api_key() -> str:
    key = os.environ.get("FACE_SERVER_API_KEY")
    if not key:
        raise ProviderError("FACE_SERVER_API_KEY is not set", retryable=False)
    return key


class EvaFaceProvider:
    name = "eva_face"
    accepts_image = True

    def __init__(
        self,
        *,
        api_url: str | Sequence[str] = "http://localhost:8100",
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Birden çok yüz sunucusu (her biri bir GPU makinesi) verilebilir: görüşmeler sırayla
        # dağıtılır, dolu (503) ya da ulaşılamayan sunucu atlanıp sıradakine geçilir.
        urls = [api_url] if isinstance(api_url, str) else list(api_url)
        if not urls:
            raise ValueError("eva_face needs at least one api_url")
        self._urls = [u.rstrip("/") for u in urls]
        self._next = itertools.count()
        self._timeout = timeout_s
        self._transport = transport

    async def start_session(self, request: AvatarSessionRequest) -> "EvaFaceSession":
        room = request.room
        if room is None:
            raise ProviderError("eva_face needs our media room", retryable=False)
        payload = {
            "livekit_url": room.url,
            "livekit_token": room.token,
            "idle_timeout": request.idle_timeout_s,
            "max_duration": request.max_duration_s,
        }
        files: dict[str, tuple[str | None, bytes | str, str]] = {
            "payload": (None, json.dumps(payload), "application/json")
        }
        image = request.image
        if image is not None:
            if image.media_type not in IMAGE_TYPES:
                raise ProviderError("eva_face needs a png/jpeg/webp image", retryable=False)
            ext = image.media_type.split("/", 1)[1]
            files["image"] = (f"face.{ext}", image.data, image.media_type)
        # Fotoğraf yoksa sunucu kendi varsayılan yüzünü kullanır (EVA'nın stok yüzü).
        first = next(self._next) % len(self._urls)
        last_error: ProviderError | None = None
        for i in range(len(self._urls)):
            base = self._urls[(first + i) % len(self._urls)]
            try:
                data = await self._post(base, "/sessions", files=files)
            except _UnavailableError as exc:
                # Yalnızca "dolu" ya da "hiç bağlanılamadı" durumunda başka sunucu denenir. Zaman
                # aşımında denenmez: ilk sunucu geç de olsa odaya katılabilir, iki yüz olurdu.
                last_error = exc
                continue
            session_id = data.get("session_id")
            if not isinstance(session_id, str) or not session_id:
                raise ProviderError("eva_face returned no session id", retryable=False)
            return EvaFaceSession(self, base, session_id)
        assert last_error is not None
        raise last_error

    async def _post(
        self,
        base: str,
        path: str,
        *,
        files: dict[str, tuple[str | None, bytes | str, str]] | None = None,
        body: dict[str, Any] | None = None,
        missing_ok: bool = False,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {_api_key()}"}
        try:
            async with httpx.AsyncClient(
                verify=ssl_context(),
                headers=headers,
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                r = await client.post(f"{base}{path}", files=files, json=body)
        except httpx.ConnectError as exc:
            raise _UnavailableError("eva_face server unreachable", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("eva_face connection error", retryable=True) from exc
        if missing_ok and r.status_code == 404:
            return {}
        if r.status_code == 503:
            raise _UnavailableError("eva_face request failed: 503 (capacity_full)", retryable=True)
        if r.status_code >= 400:
            # 502/504: sunucu odaya katılamadı · 401: anahtar · 403: LiveKit adresi izinsiz.
            raise ProviderError(
                f"eva_face request failed: {r.status_code}{_error_reason(r)}",
                retryable=r.status_code >= 500,
            )
        data = r.json()
        if not isinstance(data, dict):
            raise ProviderError("eva_face returned unexpected body", retryable=False)
        return data

    async def terminate(self, base: str, session_id: str) -> None:
        # 404 = oturum zaten bitmiş (ör. boşta kalma sınırı doldu): sorun değil.
        await self._post(
            base, f"/sessions/{session_id}/control", body={"event": "terminate"}, missing_ok=True
        )


def _error_reason(r: httpx.Response) -> str:
    """Sunucunun kısa hata kodu (``detail``); başka bir şey alınmaz."""
    try:
        data = r.json()
    except ValueError:
        return ""
    detail = data.get("detail") if isinstance(data, dict) else None
    return f" ({detail[:60]})" if isinstance(detail, str) else ""


class EvaFaceSession:
    audio_via_room: Literal[True] = True
    input_format = PCM_16K
    reports_playback = True

    def __init__(self, provider: EvaFaceProvider, base: str, session_id: str) -> None:
        self._provider = provider
        self._base = base  # oturumu açan sunucu; kapatma da ona gider
        self.session_id = session_id
        self.closed = False

    async def close(self) -> None:
        # GPU yuvası boşalsın diye oda kapanmayı beklemeden hemen bitir.
        if self.closed:
            return
        self.closed = True
        await self._provider.terminate(self._base, self.session_id)


class EvaFaceAvatarEnrollmentProvider:
    """Yüz "kaydı": hiçbir yere bir şey gönderilmez (LemonSlice'takiyle aynı mantık).

    Model tek fotoğraftan çalışır; onaylanan kaydın fotoğrafı bizim şifreli depomuzda kalır
    ve her görüşmede oradan gönderilir. Burada yalnızca uygun bir fotoğraf olduğu kontrol
    edilir. Silinecek bir klon yok: ham fotoğrafı imha etmek işçinin işi (§11.3).
    """

    name = "eva_face"

    async def create_avatar(
        self, samples: Sequence[EnrollmentSample], *, label: str
    ) -> ProviderAssetRef:
        if not samples:
            raise ValueError("at least one sample is required")
        if not any(s.media_type in IMAGE_TYPES for s in samples):
            raise ProviderError("eva_face needs a face photo sample", retryable=False)
        return ProviderAssetRef(provider=self.name, asset_id=label)

    async def delete_avatar(self, asset_id: str) -> None:
        return None
