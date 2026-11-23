"""Yüz sunucusunun HTTP arayüzü. Yalnızca backend çağırır (ortak gizli anahtarla).

- ``POST /sessions``: çok parçalı istek; ``payload`` (JSON: oda adresi, token, süreler) +
  isteğe bağlı ``image`` (kullanıcının rızalı fotoğrafı, yalnızca bu görüşme için; diske
  yazılmaz, oturum bitince bellekten gider). Cevap: ``{"session_id": ...}``.
- ``POST /sessions/{id}/control``: ``{"event": "terminate"}`` görüşmeyi bitirir.
- ``GET /health``: durum ve boş kapasite (kimlik doğrulamasız; sır içermez).

Loglara token, fotoğraf ya da oda adresi yazılmaz (§2 kural 6).
"""

import asyncio
import hmac
import io
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

from eva_face.config import Settings, load_settings
from eva_face.generators import FaceModel, load_model
from eva_face.sessions import CapacityFullError, Connector, SessionManager, SessionRequest

# Sihirli baytlar: dosyanın gerçek türü (adına ya da başlığa güvenilmez, §11.7).
_MAGIC = {
    b"\x89PNG\r\n\x1a\n": "png",
    b"\xff\xd8\xff": "jpeg",
}

_bearer = HTTPBearer(auto_error=False)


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


def _decode_image(data: bytes, max_bytes: int) -> Image.Image:
    if len(data) > max_bytes:
        raise HTTPException(413, "image_too_large")
    if _image_kind(data) is None:
        raise HTTPException(415, "unsupported_image")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(415, "unsupported_image") from exc
    # Kopyalanan görüntüde EXIF (konum vb.) taşınmaz.
    return image.convert("RGB")


def create_app(
    settings: Settings | None = None,
    model: FaceModel | None = None,
    connect: Connector | None = None,
) -> FastAPI:
    cfg = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        face_model = model or load_model(cfg.generator)
        app.state.sessions = SessionManager(cfg, face_model, connect)
        app.state.model_name = face_model.name
        yield
        await app.state.sessions.aclose()

    app = FastAPI(title="EVA face server", lifespan=lifespan, docs_url=None, redoc_url=None)

    def require_key(
        creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        # Sabit zamanlı karşılaştırma: anahtarın kaç karakterinin doğru olduğu sızmaz.
        if creds is None or not hmac.compare_digest(
            creds.credentials.encode(), cfg.api_key.encode()
        ):
            raise HTTPException(401, "unauthorized")

    def manager(request: Request) -> SessionManager:
        sessions: SessionManager = request.app.state.sessions
        return sessions

    @app.get("/health")
    async def health(request: Request) -> dict[str, object]:
        sessions = manager(request)
        return {
            "status": "ok",
            "generator": request.app.state.model_name,
            "active": sessions.active,
            "capacity": cfg.max_sessions,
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
        picture = None
        if image is not None:
            data = await image.read(cfg.max_image_bytes + 1)
            picture = _decode_image(data, cfg.max_image_bytes)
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

    return app
