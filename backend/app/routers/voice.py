"""Sesli/görüntülü görüşme uç noktaları (Faz 2). Sesin kendisi buradan geçmez: tarayıcı
LiveKit odasına bağlanır, EVA'nın ajanı (``realtime/``) aynı odaya katılır."""

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import rate_limited
from app.core.security import CurrentUser
from app.database import get_db
from app.models.persona import Persona
from app.models.user import User
from app.providers.base import ProviderError
from app.schemas.voice import (
    CallCreate,
    CallOut,
    CallStatusOut,
    GpuStatusOut,
    LatencyReportOut,
    StageSummaryOut,
    TurnLatencyOut,
)
from app.services import (
    billing_service,
    biometric_service,
    character_service,
    legacy_service,
    media_service,
    persona_service,
    voice_service,
)

router = APIRouter(prefix="/voice", tags=["voice"])

DB = Annotated[AsyncSession, Depends(get_db)]
default_limit = Depends(rate_limited("default", "rate_limit_default_per_minute"))
call_limit = Depends(rate_limited("call", "rate_limit_call_per_minute"))
warmup_limit = Depends(rate_limited("warmup", "rate_limit_call_per_minute"))
# Arkada çalışan uyandırma görevleri (çöp toplayıcı yarıda silmesin diye tutulur).
_warmups: set[asyncio.Task[None]] = set()
# Son ısıtılan klon sesler (id → zaman): sayfa her açıldığında aynı sesi tekrar okutmasın.
_warm_voices: dict[str, float] = {}
# Hazırlığı bitmiş klon sesler. GPU kapanınca (durum "ready" değilken) boşaltılır: hazırlık
# GPU'nun belleğinde, makine kapanınca gidiyor.
_warm_done: set[str] = set()
WARM_VOICE_EVERY_S = 300.0
# GPU soğuk açılışta ~9 dk sürüyor; ses ısıtma en fazla bu kadar bekler.
WARM_VOICE_WAIT_S = 900.0
# Klon ses hazırlığı en fazla bu kadar beklenir (ölçüm: 40-50 sn); sonra görüşme yine açılır.
VOICE_PREPARE_MAX_S = 150.0
# Ses motoru yüklenirken gelen geçici hatada (503) hazırlık bu aralıkla yeniden denenir.
WARM_RETRY_S = 3.0
log = logging.getLogger("eva.voice")

# CLAUDE.md §4.4 başlangıç hedefleri (milisaniye).
LATENCY_TARGETS = {
    "e2e_ms": {"p50": 800.0, "p95": 1500.0},
    "avatar_first_frame_ms": {"p50": 1500.0, "p95": 2500.0},
}


@router.post(
    "/calls",
    response_model=CallOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[call_limit],
    responses={
        402: {"description": "minutes_exhausted"},
        503: {"description": "voice_not_configured | video_unavailable"},
    },
)
async def start_call(request: Request, body: CallCreate, user: CurrentUser, db: DB) -> CallOut:
    try:
        started = await voice_service.start_call(
            db,
            request.app.state.settings,
            user,
            persona_id=body.persona_id,
            mode=body.mode,
            registry=request.app.state.registry,
        )
    except voice_service.VoiceNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "voice_not_configured") from exc
    except voice_service.MediaNotReadyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.code) from exc
    except voice_service.GuestNotAllowedError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "sign_in_required") from exc
    except billing_service.MinutesExhaustedError as exc:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "minutes_exhausted") from exc
    except billing_service.ProviderBudgetExhaustedError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "video_unavailable") from exc
    except persona_service.PersonaNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Persona not found") from exc
    except legacy_service.LegacyNotReadyError as exc:
        raise HTTPException(exc.status, exc.code) from exc
    call = started.call
    return CallOut(
        call_id=call.id,
        conversation_id=call.conversation_id,
        mode=body.mode,
        voice_key=call.voice_key,
        avatar_key=call.avatar_key,
        livekit_url=started.url,
        token=started.token,
        max_duration_s=call.max_duration_s,
        idle_timeout_s=call.idle_timeout_s,
    )


async def _warm_clone_voice(app: FastAPI, user_id: uuid.UUID, persona_id: uuid.UUID | None) -> None:
    """GPU hazır olunca görüşmenin klon sesini (kendi sesi / karaktere yüklenen ses) bir kez
    okutur. Ses sunucusu bir sesi ilk kullanışta ~40 sn hazırlıyor ve bu hazırlık GPU
    kapanınca gidiyor; görüşmenin ilk cümlesine kalırsa görüşme sessiz kalır."""
    state = app.state
    async with state.session_factory() as db:
        user = await db.get(User, user_id)
        if user is None:
            return
        persona = await media_service.persona_for(db, user, persona_id)
        voice_id = await media_service.voice_to_warm(
            db, state.settings, state.registry, user, persona
        )
        spoken_by = persona.id
        clone_owner = await media_service.clone_owner(
            db, state.settings, state.registry, user, persona
        )
    if voice_id is None or time.monotonic() - _warm_voices.get(voice_id, -1e9) < WARM_VOICE_EVERY_S:
        return
    avatar = state.registry.avatar("realtime")
    deadline = time.monotonic() + WARM_VOICE_WAIT_S
    while await avatar.gpu_state() != "ready":
        if time.monotonic() > deadline:
            return
        await asyncio.sleep(10)
    warm = getattr(state.registry.voice_enrollment(), "warm_voice", None)
    if warm is None:
        return
    _warm_voices[voice_id] = time.monotonic()
    started = time.monotonic()
    try:
        await _warm_with_retry(warm, voice_id)
    except ProviderError as exc:
        if "voice_not_found" not in str(exc):
            raise
        # Ses sunucusu sesi kaybetmiş: bizdeki şifreli kopyadan yeniden yükle.
        async with state.session_factory() as db:
            if clone_owner is not None:  # kullanıcının (Miras'ta sahibin) kendi ses kaydı
                new_id = await biometric_service.restore_voice(
                    db, state.store, state.registry, clone_owner, voice_id
                )
            else:
                character = await db.get(Persona, spoken_by)
                if character is None or character.type not in ("character", "eva"):
                    raise
                new_id = await character_service.restore_voice(
                    db, state.store, state.registry, character
                )
        if new_id is None:
            raise
        _warm_voices[new_id] = time.monotonic()
        await _warm_with_retry(warm, new_id)
        _warm_done.add(new_id)
        log.info("clone voice restored from our copy")
    else:
        _warm_done.add(voice_id)
    log.info("clone voice warmed in %d ms", int((time.monotonic() - started) * 1000))


async def _warm_with_retry(warm: Callable[[str], Awaitable[None]], voice_id: str) -> None:
    """Sesi okutur; geçici hatada (ör. yüz hazır ama ses motoru hâlâ yükleniyor) yeniden dener.
    Kalıcı hata (ör. ses bulunamadı) hemen yükselir."""
    deadline = time.monotonic() + VOICE_PREPARE_MAX_S
    while True:
        try:
            await warm(voice_id)
            return
        except ProviderError as exc:
            if not exc.retryable or time.monotonic() + WARM_RETRY_S > deadline:
                raise
        await asyncio.sleep(WARM_RETRY_S)


async def _quietly(coro: Any) -> None:
    with contextlib.suppress(Exception):
        await coro


@router.post("/warmup", status_code=status.HTTP_204_NO_CONTENT, dependencies=[warmup_limit])
async def warmup(
    request: Request,
    user: CurrentUser,
    persona_id: Annotated[uuid.UUID | None, Query()] = None,
) -> None:
    """Görüşme ekranı açılınca çağrılır: GPU sunucusunu (serverless) "Ara"ya basılmadan uyandırır,
    soğuk açılış beklemesi kullanıcıya yansımasın; görüşmenin sesi klon bir sesse onu da ısıtır.
    Cevabı beklemez."""
    for job in (
        request.app.state.registry.avatar("realtime").warmup(),
        _quietly(_warm_clone_voice(request.app, user.id, persona_id)),
    ):
        task = asyncio.create_task(job)
        _warmups.add(task)
        task.add_done_callback(_warmups.discard)


@router.get("/gpu", response_model=GpuStatusOut, dependencies=[default_limit])
async def gpu_status(
    request: Request,
    user: CurrentUser,
    db: DB,
    persona_id: Annotated[uuid.UUID | None, Query()] = None,
) -> GpuStatusOut:
    """Görüşme ekranı birkaç saniyede bir sorar: GPU hazır mı, açılıyor mu? Sorgu, kapalı
    serverless GPU'yu da uyandırır. GPU'suz kurulumda (mock vb.) hep ``ready``.

    Görüşmenin sesi klon bir sesse, ses sunucusu o sesi hazırlayana kadar (~40-50 sn) "starting"
    döner; yoksa görüşme hazırlık bitmeden açılır ve ilk cümleler sessiz kalır."""
    app_state = request.app.state
    state = await app_state.registry.avatar("realtime").gpu_state()
    if state != "ready":
        _warm_done.clear()
        return GpuStatusOut(state=state)
    try:
        persona = await media_service.persona_for(db, user, persona_id)
        voice_id = await media_service.voice_to_warm(
            db, app_state.settings, app_state.registry, user, persona
        )
    except Exception:  # persona yok/erişim yok: görüşme kendi hatasını verir
        return GpuStatusOut(state=state)
    if voice_id is None or voice_id in _warm_done:
        return GpuStatusOut(state=state)
    since = time.monotonic() - _warm_voices.get(voice_id, -1e9)
    if VOICE_PREPARE_MAX_S < since < WARM_VOICE_EVERY_S:
        # Hazırlık çok uzadı ya da hata verdi: görüşmeyi sonsuza dek bekletme.
        return GpuStatusOut(state=state)
    # Isıtma başlamadıysa (ya da eskidiyse) başlat.
    if since >= WARM_VOICE_EVERY_S:
        task = asyncio.create_task(_quietly(_warm_clone_voice(request.app, user.id, persona_id)))
        _warmups.add(task)
        task.add_done_callback(_warmups.discard)
    return GpuStatusOut(state="starting", voice_preparing=True)


@router.get("/calls/{call_id}", response_model=CallStatusOut, dependencies=[default_limit])
async def get_call(call_id: uuid.UUID, user: CurrentUser, db: DB) -> CallStatusOut:
    try:
        call = await voice_service.get_call(db, user, call_id)
    except voice_service.CallNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Call not found") from exc
    return CallStatusOut.model_validate(call)


@router.post(
    "/calls/{call_id}/end",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[default_limit],
)
async def end_call(call_id: uuid.UUID, user: CurrentUser, db: DB) -> None:
    try:
        call = await voice_service.get_call(db, user, call_id)
    except voice_service.CallNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Call not found") from exc
    await voice_service.end_call(db, call, "user")


@router.get("/latency", response_model=LatencyReportOut, dependencies=[default_limit])
async def latency_report(user: CurrentUser, db: DB) -> LatencyReportOut:
    turns = await voice_service.recent_turns(db, user.id)
    summary = voice_service.summarize(turns)
    return LatencyReportOut(
        stages={
            k: StageSummaryOut(p50=v.p50, p95=v.p95, count=v.count) for k, v in summary.items()
        },
        turns=[TurnLatencyOut.model_validate(t) for t in turns[:20]],
        targets_ms=LATENCY_TARGETS,
    )
