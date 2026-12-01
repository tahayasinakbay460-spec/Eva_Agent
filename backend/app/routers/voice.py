"""Sesli/görüntülü görüşme uç noktaları (Faz 2). Sesin kendisi buradan geçmez: tarayıcı
LiveKit odasına bağlanır, EVA'nın ajanı (``realtime/``) aynı odaya katılır."""

import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import rate_limited
from app.core.security import CurrentUser
from app.database import get_db
from app.schemas.voice import (
    CallCreate,
    CallOut,
    CallStatusOut,
    GpuStatusOut,
    LatencyReportOut,
    StageSummaryOut,
    TurnLatencyOut,
)
from app.services import billing_service, legacy_service, persona_service, voice_service

router = APIRouter(prefix="/voice", tags=["voice"])

DB = Annotated[AsyncSession, Depends(get_db)]
default_limit = Depends(rate_limited("default", "rate_limit_default_per_minute"))
call_limit = Depends(rate_limited("call", "rate_limit_call_per_minute"))
warmup_limit = Depends(rate_limited("warmup", "rate_limit_call_per_minute"))
# Arkada çalışan uyandırma görevleri (çöp toplayıcı yarıda silmesin diye tutulur).
_warmups: set[asyncio.Task[None]] = set()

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


@router.post("/warmup", status_code=status.HTTP_204_NO_CONTENT, dependencies=[warmup_limit])
async def warmup(request: Request, _user: CurrentUser) -> None:
    """Görüşme ekranı açılınca çağrılır: GPU sunucusunu (serverless) "Ara"ya basılmadan uyandırır,
    soğuk açılış beklemesi kullanıcıya yansımasın. Cevabı beklemez."""
    task = asyncio.create_task(request.app.state.registry.avatar("realtime").warmup())
    _warmups.add(task)
    task.add_done_callback(_warmups.discard)


@router.get("/gpu", response_model=GpuStatusOut, dependencies=[default_limit])
async def gpu_status(request: Request, _user: CurrentUser) -> GpuStatusOut:
    """Görüşme ekranı birkaç saniyede bir sorar: GPU hazır mı, açılıyor mu? Sorgu, kapalı
    serverless GPU'yu da uyandırır. GPU'suz kurulumda (mock vb.) hep ``ready``."""
    state = await request.app.state.registry.avatar("realtime").gpu_state()
    return GpuStatusOut(state=state)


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
