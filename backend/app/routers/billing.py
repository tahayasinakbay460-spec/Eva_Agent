"""Planlar, kullanıcının bakiyesi, satın alma ve ödeme sağlayıcısının olayları (ADR 0013)."""

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.catalog import Currency, UsageKind
from app.core.ratelimit import rate_limited
from app.core.security import CurrentUser
from app.database import get_db
from app.models.billing import Payment
from app.providers.base import PaymentProvider, WebhookVerificationError
from app.providers.mock_payment import MockPaymentProvider
from app.providers.registry import ProviderRegistry
from app.schemas.billing import (
    BalanceOut,
    BillingSummaryOut,
    CatalogOut,
    CheckoutCreate,
    CheckoutOut,
    MockPayRequest,
    OwnedPackOut,
    PackOut,
    PaymentOut,
    PlanOut,
)
from app.services import billing_service, payment_service

router = APIRouter(prefix="/billing", tags=["billing"])

DB = Annotated[AsyncSession, Depends(get_db)]
default_limit = Depends(rate_limited("default", "rate_limit_default_per_minute"))
billing_limit = Depends(rate_limited("billing", "rate_limit_billing_per_minute"))
webhook_limit = Depends(rate_limited("webhook", "rate_limit_webhook_per_minute", per_ip=True))

# Sağlayıcı olayları küçük JSON'lardır; daha büyüğü okunmaz.
MAX_WEBHOOK_BYTES = 64 * 1024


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


def _registry(request: Request) -> ProviderRegistry:
    registry: ProviderRegistry = request.app.state.registry
    return registry


def _payment_out(payment: Payment) -> PaymentOut:
    return PaymentOut.model_validate(payment, from_attributes=True)


@router.post(
    "/checkout",
    response_model=CheckoutOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[billing_limit],
    responses={404: {"description": "not_for_sale"}, 409: {"description": "already_subscribed"}},
)
async def create_checkout(
    request: Request, body: CheckoutCreate, user: CurrentUser, db: DB
) -> CheckoutOut:
    """Ödeme sayfasını açar. Plan/paket burada açılmaz; sağlayıcının imzalı olayını bekler."""
    try:
        started = await payment_service.start_checkout(
            db,
            request.app.state.settings,
            _registry(request),
            user,
            item_kind=body.item_kind,
            item_key=body.item_key,
            currency=body.currency,
        )
    except payment_service.NotForSaleError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_for_sale") from exc
    except payment_service.AlreadySubscribedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "already_subscribed") from exc
    return CheckoutOut(payment_id=started.payment.id, url=started.url)


@router.get("/payments/{payment_id}", response_model=PaymentOut, dependencies=[default_limit])
async def get_payment(payment_id: uuid.UUID, user: CurrentUser, db: DB) -> PaymentOut:
    try:
        payment = await payment_service.get_payment(db, user, payment_id)
    except payment_service.PaymentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment not found") from exc
    return _payment_out(payment)


@router.post(
    "/subscription/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[billing_limit],
    responses={404: {"description": "no_active_subscription"}},
)
async def cancel_subscription(request: Request, user: CurrentUser, db: DB) -> None:
    """Abonelik dönem sonuna kadar sürer, sonra yenilenmez."""
    try:
        await payment_service.cancel_subscription(
            db, request.app.state.settings, _registry(request), user
        )
    except payment_service.NoActiveSubscriptionError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no_active_subscription") from exc


async def _apply_webhook(
    request: Request,
    db: AsyncSession,
    provider: PaymentProvider,
    headers: dict[str, str],
    body: bytes,
) -> None:
    try:
        events = provider.parse_webhook(headers, body)
    except WebhookVerificationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_webhook") from exc
    await payment_service.handle_events(db, request.app.state.settings, provider.name, events)


@router.post(
    "/webhooks/{provider_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[webhook_limit],
    responses={400: {"description": "invalid_webhook"}},
)
async def payment_webhook(provider_name: str, request: Request, db: DB) -> None:
    """Ödeme sağlayıcısının sunucusu çağırır. Kimlik doğrulaması imzadır: imza tutmazsa hiçbir
    şey değişmez."""
    registry = _registry(request)
    if provider_name != registry.provider_name("payment", "default"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "too_large")
    await _apply_webhook(request, db, registry.payment(), dict(request.headers), body)


@router.post(
    "/mock/pay",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[billing_limit],
    responses={404: {"description": "only in dev/test with the mock payment provider"}},
)
async def mock_pay(request: Request, body: MockPayRequest, user: CurrentUser, db: DB) -> None:
    """Sahte ödeme sayfasındaki "Öde" düğmesi (yalnızca dev/test). Sahte sağlayıcı imzalı bir
    olay üretir ve gerçek webhook'la aynı yoldan işlenir."""
    provider = _registry(request).payment()
    if not request.app.state.settings.is_dev or not isinstance(provider, MockPaymentProvider):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    try:
        payment = await payment_service.get_payment(db, user, body.payment_id)
    except payment_service.PaymentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment not found") from exc
    headers, event = provider.pay(
        str(payment.id),
        amount_minor=payment.amount_minor,
        currency=cast(Currency, payment.currency),
        recurring=payment.item_kind == "plan",
    )
    await _apply_webhook(request, db, provider, headers, event)
