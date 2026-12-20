"""``AvatarProvider`` için kendi yüz sunucumuzun adaptörü (``face_server/``, ADR 0014).

Sunucu bizim LiveKit odamıza "eva-avatar" olarak katılır, sesi odanın standart avatar
kanalından (data stream) alır, konuşan yüzü ve sesi odaya basar. Model bizim GPU'muzda çalışır
(tek fotoğraftan; adaylar AVTR-1 ve Ditto, 2026-11-28).

- ``POST {api_url}/sessions``: çok parçalı; ``payload`` (oda adresi, avatar token'ı, süreler)
  + kullanıcının rızalı fotoğrafı (bizim şifreli depomuzdan, yalnızca bu görüşme için; sunucu
  diske yazmaz). Cevap: ``session_id``.
- ``POST {api_url}/sessions/{id}/control`` ``{"event": "terminate"}``: görüşme bitince.
- Ses 16 kHz PCM; sunucu "başladım / bitirdim" bildirimlerini yollar.
- Serverless (RunPod): ``warmup()`` sayfa açılınca GPU'yu uyandırır; soğuk açılışta sunucu
  ``503 warming_up`` der, burada ``warm_wait_s`` boyunca yeniden denenir. Görüşme sırasında
  sunucuya HTTP isteği gitmediği için RunPod worker'ı boşta sanıp kapatabilir: oturum açıkken
  ``keepalive_s`` aralıkla ``GET /status`` atılır.

Sunucuya erişim ortak gizli anahtarla (``FACE_SERVER_API_KEY``); asla loglanmaz, istemciye
gitmez. Sunucu yerelde de çalışabildiği için LiveKit adresinin herkese açık olması gerekmez;
ama sunucu başka makinedeyse (kiralık GPU) LiveKit adresine oradan ulaşılabilmelidir.
"""

import asyncio
import contextlib
import itertools
import json
import logging
import time
from collections.abc import Sequence
from typing import Any, Literal

import httpx

from app.providers.base import (
    AudioFormat,
    AvatarSessionRequest,
    EnrollmentSample,
    GpuState,
    ProviderAssetRef,
    ProviderError,
)
from app.providers.eva_gpu import gpu_headers
from app.providers.http import ssl_context

log = logging.getLogger(__name__)

PCM_16K = AudioFormat(sample_rate=16_000)
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
# GPU durum sorgusu: bu kadar saniyede cevap yoksa "açılıyor"; sonuç bu kadar saniye saklanır.
STATE_PROBE_S = 4.0
STATE_CACHE_S = 3.0


class _UnavailableError(ProviderError):
    """Sunucu dolu ya da hiç ulaşılamadı: istek ona hiç varmadı, başkası denenebilir."""


class _WarmingUpError(_UnavailableError):
    """Sunucu (serverless worker) açılıyor, model yükleniyor: biraz sonra yeniden denenir."""


class EvaFaceProvider:
    name = "eva_face"
    accepts_image = True

    def __init__(
        self,
        *,
        api_url: str | Sequence[str] = "http://localhost:8100",
        timeout_s: float = 30.0,
        warm_wait_s: float = 0.0,
        keepalive_s: float = 0.0,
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
        # Serverless soğuk açılışta en çok bu kadar beklenir (0 = beklenmez, pod/yerel).
        self._warm_wait = warm_wait_s
        # Görüşme sırasında canlı tutma aralığı (0 = kapalı).
        self.keepalive_s = keepalive_s
        self._transport = transport
        # Durum sorgusu kısa süre önbellekte: sayfası açık her kullanıcı GPU'yu ayrı yoklamasın.
        self._state: tuple[float, GpuState] | None = None
        self._state_lock = asyncio.Lock()

    async def warmup(self) -> None:
        """GPU'yu uyandır: ``/ping`` isteği serverless worker'ı başlatır. Hata yutulur."""
        for base in self._urls:
            try:
                await self._get(base, "/ping", limit_s=5.0)
            except (ProviderError, httpx.HTTPError):
                pass

    async def gpu_state(self) -> GpuState:
        """İlk sunucunun durumu (``GET /status``, anahtarla).

        RunPod yük dengeleyicisi hazır worker yoksa isteği ~2 dk bekletir, bu sırada worker'ı
        başlatır; burada birkaç saniyede kesilir ve "açılıyor" sayılır. Sorgu böylece aynı
        zamanda uyandırma işi görür."""
        async with self._state_lock:
            now = time.monotonic()
            if self._state is not None and now - self._state[0] < STATE_CACHE_S:
                return self._state[1]
            state = await self._probe(self._urls[0])
            self._state = (time.monotonic(), state)
            return state

    async def _probe(self, base: str) -> GpuState:
        try:
            async with httpx.AsyncClient(
                verify=ssl_context(),
                headers=gpu_headers(),
                timeout=STATE_PROBE_S,
                transport=self._transport,
            ) as client:
                r = await client.get(f"{base}/status")
                if r.status_code == 200:
                    # /status yalnızca yüzü anlatır. Ses ayrı süreçteyse (Modal) ondan ~30 sn geç
                    # hazır olur; /ping ikisi de hazır olana kadar 204 döner. Beklenmezse görüşme
                    # sessiz açılır (ölçüm 2026-12-20: yüz 18. sn, ses 51. sn).
                    ping = await client.get(f"{base}/ping")
                    return "starting" if ping.status_code == 204 else "ready"
        except httpx.TimeoutException:
            # Serverless'ta zaman aşımı = worker henüz hazır değil. Pod/yerelde = sorun.
            return "starting" if self._warm_wait > 0 else "unavailable"
        except (httpx.HTTPError, ProviderError):
            return "unavailable"
        if r.status_code == 503 and _error_reason(r) == " (warming_up)":
            return "starting"
        if self._warm_wait > 0 and r.status_code in (429, 502, 503, 504):
            # Yük dengeleyicinin "worker yok / hazır değil" cevapları.
            return "starting"
        log.warning("eva_face status probe failed: %s", r.status_code)
        return "unavailable"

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
        deadline = time.monotonic() + self._warm_wait
        while True:
            first = next(self._next) % len(self._urls)
            last_error: ProviderError | None = None
            for i in range(len(self._urls)):
                base = self._urls[(first + i) % len(self._urls)]
                try:
                    data = await self._post(base, "/sessions", files=files)
                except _UnavailableError as exc:
                    # Yalnızca "dolu", "açılıyor" ya da "hiç bağlanılamadı" durumunda başka
                    # sunucu denenir. Zaman aşımında denenmez: ilk sunucu geç de olsa odaya
                    # katılabilir, iki yüz olurdu.
                    last_error = exc
                    continue
                session_id = data.get("session_id")
                if not isinstance(session_id, str) or not session_id:
                    raise ProviderError("eva_face returned no session id", retryable=False)
                return EvaFaceSession(self, base, session_id, request.max_duration_s)
            assert last_error is not None
            # Sunucu açılıyorsa (soğuk açılış) süre dolana kadar bekleyip yeniden dene.
            if not isinstance(last_error, _WarmingUpError) or time.monotonic() >= deadline:
                raise last_error
            await asyncio.sleep(3.0)

    async def _post(
        self,
        base: str,
        path: str,
        *,
        files: dict[str, tuple[str | None, bytes | str, str]] | None = None,
        body: dict[str, Any] | None = None,
        missing_ok: bool = False,
    ) -> dict[str, Any]:
        headers = gpu_headers()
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
            if _error_reason(r) == " (warming_up)":
                raise _WarmingUpError("eva_face server warming up", retryable=True)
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

    async def _get(self, base: str, path: str, *, limit_s: float | None = None) -> int:
        async with httpx.AsyncClient(
            verify=ssl_context(),
            headers=gpu_headers(),
            timeout=limit_s or self._timeout,
            transport=self._transport,
        ) as client:
            r = await client.get(f"{base}{path}")
        return r.status_code

    async def keepalive(self, base: str) -> None:
        # Hata önemli değil: amaç RunPod'a "bu worker kullanılıyor" demek.
        try:
            await self._get(base, "/status", limit_s=10.0)
        except (ProviderError, httpx.HTTPError):
            log.warning("eva_face keepalive failed")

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

    def __init__(
        self, provider: EvaFaceProvider, base: str, session_id: str, max_duration_s: int = 1800
    ) -> None:
        self._provider = provider
        self._base = base  # oturumu açan sunucu; kapatma da ona gider
        self.session_id = session_id
        self.closed = False
        self._keepalive: asyncio.Task[None] | None = None
        if provider.keepalive_s > 0:
            self._keepalive = asyncio.create_task(self._keep(max_duration_s))

    async def _keep(self, max_duration_s: int) -> None:
        # Görüşmenin en uzun süresiyle sınırlı: oturum hiç kapatılmasa da sonsuza dek dönmez.
        end = time.monotonic() + max_duration_s
        while not self.closed and time.monotonic() < end:
            await asyncio.sleep(self._provider.keepalive_s)
            if not self.closed:
                await self._provider.keepalive(self._base)

    async def close(self) -> None:
        # GPU yuvası boşalsın diye oda kapanmayı beklemeden hemen bitir.
        if self.closed:
            return
        self.closed = True
        if self._keepalive is not None:
            self._keepalive.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._keepalive
        await self._provider.terminate(self._base, self.session_id)


class EvaFaceAvatarEnrollmentProvider:
    """Yüz "kaydı": hiçbir yere bir şey gönderilmez.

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
