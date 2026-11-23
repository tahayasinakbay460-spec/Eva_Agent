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

PCM_16K = AudioFormat(sample_rate=16_000)
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})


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
        api_url: str = "http://localhost:8100",
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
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
        data = await self._post("/sessions", files=files)
        session_id = data.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            raise ProviderError("eva_face returned no session id", retryable=False)
        return EvaFaceSession(self, session_id)

    async def _post(
        self,
        path: str,
        *,
        files: dict[str, tuple[str | None, bytes | str, str]] | None = None,
        body: dict[str, Any] | None = None,
        missing_ok: bool = False,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {_api_key()}"}
        try:
            async with httpx.AsyncClient(
                headers=headers, timeout=self._timeout, transport=self._transport
            ) as client:
                r = await client.post(f"{self._api_url}{path}", files=files, json=body)
        except httpx.HTTPError as exc:
            raise ProviderError("eva_face connection error", retryable=True) from exc
        if missing_ok and r.status_code == 404:
            return {}
        if r.status_code >= 400:
            # 503 capacity_full: GPU dolu · 502/504: sunucu odaya katılamadı · 401: anahtar.
            raise ProviderError(
                f"eva_face request failed: {r.status_code}{_error_reason(r)}",
                retryable=r.status_code >= 500,
            )
        data = r.json()
        if not isinstance(data, dict):
            raise ProviderError("eva_face returned unexpected body", retryable=False)
        return data

    async def terminate(self, session_id: str) -> None:
        # 404 = oturum zaten bitmiş (ör. boşta kalma sınırı doldu): sorun değil.
        await self._post(
            f"/sessions/{session_id}/control", body={"event": "terminate"}, missing_ok=True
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

    def __init__(self, provider: EvaFaceProvider, session_id: str) -> None:
        self._provider = provider
        self.session_id = session_id
        self.closed = False

    async def close(self) -> None:
        # GPU yuvası boşalsın diye oda kapanmayı beklemeden hemen bitir.
        if self.closed:
            return
        self.closed = True
        await self._provider.terminate(self.session_id)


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
