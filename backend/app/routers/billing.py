"""Planlar ve kullanıcının bakiyesi (ADR 0013). Ödeme sayfası ve sağlayıcı olayları ayrı adımda."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.catalog import UsageKind
from app.core.ratelimit import rate_limited
from app.core.security import CurrentUser
from app.database import get_db
from app.schemas.billing import (
    BalanceOut,
    BillingSummaryOut,
    CatalogOut,
    OwnedPackOut,
    PackOut,
    PlanOut,
)
from app.services import billing_service

router = APIRouter(prefix="/billing", tags=["billing"])

DB = Annotated[AsyncSession, Depends(get_db)]
default_limit = Depends(rate_limited("default", "rate_limit_default_per_minute"))


def _balance(b: billing_service.KindBalance) -> BalanceOut:
    return BalanceOut(
        allowance_s=b.allowance_s,
        plan_used_s=b.plan_used_s,
        packs_remaining_s=b.packs_remaining_s,
        remaining_s=b.remaining_s,
    )


@router.get("/plans", response_model=CatalogOut, dependencies=[default_limit])
async def list_plans(request: Request, user: CurrentUser) -> CatalogOut:
    plans = billing_service.catalog(request.app.state.settings)
    return CatalogOut(
        plans=[
            PlanOut(
                key=p.key,
                video_minutes=p.video_minutes,
                voice_minutes=p.voice_minutes,
                chat_messages_per_day=p.chat_messages_per_day,
                prices=p.prices,
            )
            for p in plans.plans.values()
        ],
        packs=[
            PackOut(
                key=p.key,
                kind=p.kind,
                minutes=p.minutes,
                valid_days=p.valid_days,
                prices=p.prices,
            )
            for p in plans.packs.values()
        ],
    )


@router.get("/me", response_model=BillingSummaryOut, dependencies=[default_limit])
async def my_billing(request: Request, user: CurrentUser, db: DB) -> BillingSummaryOut:
    s = await billing_service.summary(db, request.app.state.settings, user)
    return BillingSummaryOut(
        plan_key=s.state.plan.key,
        status=s.state.subscription.status if s.state.subscription is not None else None,
        period_start=s.state.period_start,
        period_end=s.state.period_end,
        unlimited=s.unlimited,
        video=_balance(s.video),
        voice=_balance(s.voice),
        messages_today=s.messages_today,
        chat_messages_per_day=s.state.plan.chat_messages_per_day,
        packs=[
            OwnedPackOut(
                pack_key=pack.pack_key,
                kind=cast(UsageKind, pack.kind),
                remaining_s=remaining,
                expires_at=pack.expires_at,
            )
            for pack, remaining in s.packs
        ],
    )
