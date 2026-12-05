"""Yüz sunucusunun HTTP arayüzü. Yalnızca backend çağırır (ortak gizli anahtarla).

- ``POST /sessions``: çok parçalı istek; ``payload`` (JSON: oda adresi, token, süreler) +
  isteğe bağlı ``image`` (kullanıcının rızalı fotoğrafı, yalnızca bu görüşme için; diske
  yazılmaz, oturum bitince bellekten gider). Cevap: ``{"session_id": ...}``.
- ``POST /sessions/{id}/control``: ``{"event": "terminate"}`` görüşmeyi bitirir.
- ``GET /health``: yalnızca "ayakta" (kimlik doğrulamasız).
- ``GET /ping``: RunPod serverless sağlık kontrolü: model yüklenirken 204, hazırsa 200.
  Modeller yüklenene kadar diğer uçlar 503 ``warming_up`` döner.
- ``GET /status``: GPU sayısı, yük, kapasite, açılışta ölçülen kare hızı (anahtarla).
- ``FACE_VOICE`` açıksa ses uçları da burada: ``/voices``, ``/tts`` (bkz. ``eva_face.voice``).

Loglara token, fotoğraf ya da oda adresi yazılmaz (§2 kural 6).
"""

import asyncio
import hmac
import io
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

from eva_face.config import FPS, Settings, load_settings
from eva_face.generators import FaceModel, load_model
from eva_face.sessions import CapacityFullError, Connector, SessionManager, SessionRequest
from eva_face.voice import VoiceEngine, VoiceStore, load_engine, voice_router

# Sihirli baytlar: dosyanın gerçek türü (adına ya da başlığa güvenilmez, §11.7).
_MAGIC = {
    b"\x89PNG\r\n\x1a\n": "png",
    b"\xff\xd8\xff": "jpeg",
}

_bearer = HTTPBearer(auto_error=False)
log = logging.getLogger("eva_face.api")


class SessionPayload(BaseModel):
    livekit_url: str = Field(pattern=r"^wss?://", max_length=500)
    livekit_token: str = Field(min_length=1, max_length=4000)
    idle_timeout: int = Field(default=60, ge=5, le=3600)
    max_duration: int = Field(default=600, ge=10, le=7200)


class ControlRequest(BaseModel):
    event: Literal["terminate"]


class SessionCreated(BaseModel):
    session_id: str


def _image_kind(data: bytes) -> str | None:
    for magic, kind in _MAGIC.items():
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _decode_image(data: bytes, max_bytes: int, max_pixels: int) -> Image.Image:
    if len(data) > max_bytes:
        raise HTTPException(413, "image_too_large")
    if _image_kind(data) is None:
        raise HTTPException(415, "unsupported_image")
    try:
        image = Image.open(io.BytesIO(data))
        # Boyut başlıktan okunur, pikseller henüz açılmadı: küçük dosyada dev görüntü
        # (sıkıştırma bombası) belleği doldurmadan reddedilir.
        width, height = image.size
        if width * height > max_pixels:
            raise HTTPException(413, "image_too_large")
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(415, "unsupported_image") from exc
    # Kopyalanan görüntüde EXIF (konum vb.) taşınmaz.
    return image.convert("RGB")


def _host_allowed(url: str, allowed: tuple[str, ...]) -> bool:
    """LiveKit adresi izinli mi? ``allowed`` boşsa kısıt yok; ``.alan`` alt adresleri kapsar."""
    if not allowed:
        return True
    host = (urlsplit(url).hostname or "").lower()
    return any(host == a or (a.startswith(".") and host.endswith(a)) for a in allowed)


def _keep_logs() -> None:
    """Yüz modelleri yüklenirken kendi log ayarlarını kuruyor; bu, bizim loglarımızı kapatıp
    seviyesini yükseltebiliyor ("tts first audio" ölçümü görünmüyordu, 2026-12-04). Yüklemeden
    sonra eva_face loglarını yeniden açar."""
    root = logging.getLogger("eva_face")
    root.disabled = False
    root.setLevel(logging.INFO)
    for name, item in logging.Logger.manager.loggerDict.items():
        if name.startswith("eva_face.") and isinstance(item, logging.Logger):
            item.disabled = False
            item.setLevel(logging.NOTSET)
    if not logging.getLogger().handlers and not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        root.addHandler(handler)


def create_app(
    settings: Settings | None = None,
    model: FaceModel | None = None,
    connect: Connector | None = None,
    voice_engine: VoiceEngine | None = None,
    voice_store: VoiceStore | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    voice_on = voice_engine is not None or bool(cfg.voice_engine)

    async def load(app: FastAPI) -> None:
        face_model: FaceModel = (
            model if model is not None else await asyncio.to_thread(load_model, cfg.generator)
        )
        _keep_logs()
        # Hangi kodun çalıştığı (imajdaki mi, diskteki eski kopya mı) logdan görülsün.
        log.info("eva_face code: %s", os.path.dirname(__file__))
        app.state.sessions = SessionManager(cfg, face_model, connect)
        app.state.model_name = face_model.name
        app.state.gpus = getattr(face_model, "gpus", 1)
        app.state.bench_fps = getattr(face_model, "bench_fps", None)
        if voice_on:
            app.state.voice = voice_engine or await asyncio.to_thread(load_engine, cfg.voice_engine)
            log.info("voice engine ready: %s", app.state.voice.name)
        if app.state.bench_fps is not None:
            log.info(
                "face model ready: %s fps on each GPU (realtime needs %s)", app.state.bench_fps, FPS
            )
        app.state.ready = True

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.ready = False
        loader: asyncio.Task[None] | None = None
        if model is not None:
            # Testler modeli hazır verir: beklemeden yükle.
            await load(app)
        else:
            # Gerçek model dakikalarca yüklenebilir. Sunucu hemen dinlemeye başlasın ki RunPod
            # sağlık kontrolü (/ping) "hazırlanıyor" (204) görsün, worker'ı bozuk sanmasın.
            loader = asyncio.create_task(load(app))

            def _done(task: asyncio.Task[None]) -> None:
                if not task.cancelled() and task.exception() is not None:
                    log.error("model load failed", exc_info=task.exception())

            loader.add_done_callback(_done)
        yield
        if loader is not None and not loader.done():
            loader.cancel()
        if app.state.ready:
            await app.state.sessions.aclose()

    app = FastAPI(
        title="EVA face server", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    # Fotoğraf + JSON için yeter; daha büyük gövde okunmadan reddedilir (diski/belleği doldurmasın).
    max_body = cfg.max_image_bytes + 64 * 1024

    @app.middleware("http")
    async def warming_up(request: Request, call_next: Any) -> Any:
        # Model yüklenmeden gelen istekler: istemci biraz sonra yeniden dener.
        if not request.app.state.ready and request.url.path not in ("/health", "/ping"):
            return JSONResponse({"detail": "warming_up"}, status_code=503)
        return await call_next(request)

    @app.middleware("http")
    async def limit_body(request: Request, call_next: Any) -> Any:
        length = request.headers.get("content-length", "")
        if request.method == "POST" and not length.isdigit():
            return JSONResponse({"detail": "length_required"}, status_code=411)
        if length.isdigit() and int(length) > max_body:
            return JSONResponse({"detail": "payload_too_large"}, status_code=413)
        return await call_next(request)

    def require_key(
        request: Request,
        creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        # Serverless'ta Authorization başlığı RunPod'un kendi anahtarına ait; bizimki X-Face-Key.
        given = request.headers.get("x-face-key") or (creds.credentials if creds else None)
        # Sabit zamanlı karşılaştırma: anahtarın kaç karakterinin doğru olduğu sızmaz.
        if given is None or not hmac.compare_digest(given.encode(), cfg.api_key.encode()):
            raise HTTPException(401, "unauthorized")

    def manager(request: Request) -> SessionManager:
        sessions: SessionManager = request.app.state.sessions
        return sessions

    @app.get("/health")
    async def health() -> dict[str, str]:
        # Herkese açık: yalnızca "ayakta" der. Yük, GPU ve model bilgisi anahtarla (/status).
        return {"status": "ok"}

    @app.get("/ping")
    async def ping(request: Request) -> Response:
        # RunPod yük dengeleyicisi: 204 = hazırlanıyor, 200 = istek alabilir.
        return Response(status_code=200 if request.app.state.ready else 204)

    @app.get("/status", dependencies=[Depends(require_key)])
    async def status(request: Request) -> dict[str, object]:
        sessions = manager(request)
        fps = request.app.state.bench_fps
        return {
            "status": "ok",
            "generator": request.app.state.model_name,
            "gpus": request.app.state.gpus,
            "active": sessions.active,
            "capacity": cfg.max_sessions,
            # Açılışta ölçülen kare hızı; gerçek zaman 25. None = ölçülmedi (sahte model).
            "bench_fps": fps,
            "realtime": None if fps is None else fps >= FPS,
            "voice": request.app.state.voice.name if voice_on else None,
        }

    @app.post("/sessions", status_code=201, dependencies=[Depends(require_key)])
    async def create_session(
        request: Request,
        payload: Annotated[str, Form(max_length=10_000)],
        image: Annotated[UploadFile | None, File()] = None,
    ) -> SessionCreated:
        try:
            body = SessionPayload.model_validate(json.loads(payload))
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, "invalid_payload") from exc
        if not _host_allowed(body.livekit_url, cfg.allowed_livekit_hosts):
            raise HTTPException(403, "livekit_host_not_allowed")
        picture = None
        if image is not None:
            data = await image.read(cfg.max_image_bytes + 1)
            picture = _decode_image(data, cfg.max_image_bytes, cfg.max_image_pixels)
        try:
            session_id = await manager(request).start(
                SessionRequest(
                    livekit_url=body.livekit_url,
                    livekit_token=body.livekit_token,
                    idle_timeout_s=body.idle_timeout,
                    max_duration_s=body.max_duration,
                    image=picture,
                )
            )
        except CapacityFullError as exc:
            raise HTTPException(503, "capacity_full") from exc
        except asyncio.TimeoutError as exc:
            raise HTTPException(504, "room_join_timeout") from exc
        except Exception as exc:
            # Ör. token geçersiz ya da odaya ulaşılamadı. Ayrıntı loglanmaz (token içerebilir).
            raise HTTPException(502, "room_join_failed") from exc
        return SessionCreated(session_id=session_id)

    @app.post("/sessions/{session_id}/control", dependencies=[Depends(require_key)])
    async def control(request: Request, session_id: str, body: ControlRequest) -> dict[str, bool]:
        if not await manager(request).terminate(session_id):
            raise HTTPException(404, "session_not_found")
        return {"success": True}

    if voice_on:
        store = voice_store or VoiceStore(Path(cfg.voice_dir))
        app.include_router(voice_router(require_key, store, lambda: app.state.voice))

    return app
