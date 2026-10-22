"""Satın alma: ödeme sayfası, sağlayıcı olayları, abonelik iptali (ADR 0013).

Kural: plan ya da paket yalnızca sağlayıcının **imzası doğrulanmış** olayıyla açılır;
istemcinin "ödedim" demesi hiçbir şey açmaz. Aynı olay iki kez gelse de (sağlayıcılar tekrar
yollar) bir kez işlenir.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.catalog import Currency
from app.core.config import Settings
from app.database import utcnow
from app.models.billing import MinutePack, Payment, Subscription
from app.models.user import User
from app.providers.base import (
    BillingEvent,
    CheckoutRequest,
    PaymentFailed,
    PaymentItemKind,
    PaymentRefunded,
    PaymentSucceeded,
    SubscriptionEnded,
    SubscriptionPastDue,
    SubscriptionRenewed,
)
from app.providers.registry import ProviderRegistry
from app.services import audit, billing_service

log = logging.getLogger("eva.billing")

# Sağlayıcı dönem bildirmezse abonelik bir ay sayılır.
DEFAULT_PERIOD = timedelta(days=30)


class NotForSaleError(LookupError):
    """Böyle bir plan/paket yok ya da bu para biriminde fiyatı yok."""


class AlreadySubscribedError(RuntimeError):
    pass


class NoActiveSubscriptionError(LookupError):
    pass


class PaymentNotFoundError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class StartedCheckout:
    payment: Payment
    url: str


def _title(item_kind: PaymentItemKind, item_key: str, minutes: int | None) -> str:
    if item_kind == "plan":
        return f"EVA {item_key.title()}"
    return f"EVA +{minutes} dk"


async def start_checkout(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    *,
    item_kind: PaymentItemKind,
    item_key: str,
    currency: Currency,
) -> StartedCheckout:
    plans = billing_service.catalog(settings)
    if item_kind == "plan":
        plan = plans.plans.get(item_key)
        price = plan.prices.get(currency) if plan else None
        minutes = None
        state = await billing_service.plan_state(db, settings, user.id)
        if state.subscription is not None:
            raise AlreadySubscribedError
    else:
        pack = plans.packs.get(item_key)
        price = pack.prices.get(currency) if pack else None
        minutes = pack.minutes if pack else None
    if price is None:
        raise NotForSaleError(item_key)

    provider = registry.payment()
    payment = Payment(
        user_id=user.id,
        provider=provider.name,
        item_kind=item_kind,
        item_key=item_key,
        amount_minor=price,
        currency=currency,
        status="pending",
    )
    db.add(payment)
    await db.flush()
    session = await provider.create_checkout(
        CheckoutRequest(
            reference=str(payment.id),
            item_kind=item_kind,
            item_key=item_key,
            title=_title(item_kind, item_key, minutes),
            amount_minor=price,
            currency=currency,
            recurring=item_kind == "plan",
            success_url=f"{settings.web_url}/planlar?odeme=tamam&ref={payment.id}",
            cancel_url=f"{settings.web_url}/planlar?odeme=iptal",
            customer_email=user.email,
        )
    )
    payment.provider_checkout_ref = session.provider_ref
    await db.commit()
    return StartedCheckout(payment=payment, url=session.url)


async def get_payment(db: AsyncSession, user: User, payment_id: uuid.UUID) -> Payment:
    payment = await db.get(Payment, payment_id)
    if payment is None or payment.user_id != user.id:
        raise PaymentNotFoundError(str(payment_id))
    return payment


# --- sağlayıcı olayları -----------------------------------------------------------------


async def handle_events(
    db: AsyncSession, settings: Settings, provider: str, events: Sequence[BillingEvent]
) -> None:
    """Doğrulanmış olayları uygular. Tekrar gelen olay bir şey değiştirmez."""
    for event in events:
        if isinstance(event, PaymentSucceeded):
            await _payment_succeeded(db, settings, provider, event)
        elif isinstance(event, PaymentFailed):
            await _set_payment_status(db, provider, event.reference, "failed")
        elif isinstance(event, SubscriptionRenewed):
            sub = await _subscription(db, provider, event.subscription_ref)
            if sub is not None and event.period_end > sub.current_period_end:
                sub.current_period_start = event.period_start
                sub.current_period_end = event.period_end
                # İptal edilmiş abonelik yenilenmez; sağlayıcı yine de yeniledi dediyse aktif.
                sub.status = "active"
        elif isinstance(event, SubscriptionPastDue):
            sub = await _subscription(db, provider, event.subscription_ref)
            if sub is not None:
                sub.status = "past_due"
        elif isinstance(event, SubscriptionEnded):
            sub = await _subscription(db, provider, event.subscription_ref)
            if sub is not None:
                sub.status = "expired"
        elif isinstance(event, PaymentRefunded):
            await _refunded(db, provider, event.provider_payment_ref)
    await db.commit()


def _parse_id(reference: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(reference)
    except ValueError:
        return None


async def _set_payment_status(db: AsyncSession, provider: str, reference: str, status: str) -> None:
    payment_id = _parse_id(reference)
    if payment_id is None:
        return
    await db.execute(
        update(Payment)
        .where(Payment.id == payment_id, Payment.provider == provider, Payment.status == "pending")
        .values(status=status)
        .execution_options(synchronize_session=False)
    )


async def _payment_succeeded(
    db: AsyncSession, settings: Settings, provider: str, event: PaymentSucceeded
) -> None:
    payment_id = _parse_id(event.reference)
    payment = await db.get(Payment, payment_id) if payment_id else None
    if payment is None or payment.provider != provider:
        log.warning("payment event for unknown reference")
        return
    if event.amount_minor != payment.amount_minor or event.currency != payment.currency:
        # Tutar bizim istediğimiz değilse hiçbir şey açılmaz; elle incelenir.
        log.warning("payment amount mismatch", extra={"payment_id": str(payment.id)})
        audit.record(
            db,
            action="billing.amount_mismatch",
            target_type="payment",
            target_id=payment.id,
            user_id=payment.user_id,
            actor_id=None,
            meta={"provider": provider},
        )
        return
    # Önce "ödendi" diye işaretleyen kazanır; tekrar gelen olay 0 satır görür.
    now = utcnow()
    claimed = await db.execute(
        update(Payment)
        .where(Payment.id == payment.id, Payment.status.in_(("pending", "failed")))
        .values(status="paid", paid_at=now, provider_payment_ref=event.provider_payment_ref)
        .execution_options(synchronize_session=False)
    )
    if getattr(claimed, "rowcount", 0) != 1:
        return

    plans = billing_service.catalog(settings)
    if payment.item_kind == "plan":
        start = event.period_start or now
        end = event.period_end or start + DEFAULT_PERIOD
        sub = (
            await db.execute(select(Subscription).where(Subscription.user_id == payment.user_id))
        ).scalar_one_or_none()
        if sub is None:
            sub = Subscription(user_id=payment.user_id)
            db.add(sub)
        sub.plan_key = payment.item_key
        sub.status = "active"
        sub.provider = provider
        sub.provider_subscription_id = event.subscription_ref
        sub.current_period_start = start
        sub.current_period_end = end
    else:
        pack = plans.packs.get(payment.item_key)
        if pack is None:  # pragma: no cover - satın alındıktan sonra config'den silinmiş
            log.warning("paid pack missing from catalog")
            return
        db.add(
            MinutePack(
                user_id=payment.user_id,
                pack_key=pack.key,
                kind=pack.kind,
                seconds_total=pack.minutes * 60,
                payment_id=payment.id,
                purchased_at=now,
                expires_at=billing_service.pack_expiry(now, pack.valid_days),
            )
        )
    audit.record(
        db,
        action="billing.payment_paid",
        target_type="payment",
        target_id=payment.id,
        user_id=payment.user_id,
        actor_id=None,
        meta={"provider": provider, "item_kind": payment.item_kind, "item_key": payment.item_key},
    )


async def _subscription(db: AsyncSession, provider: str, ref: str) -> Subscription | None:
    result = await db.execute(
        select(Subscription).where(
            Subscription.provider == provider, Subscription.provider_subscription_id == ref
        )
    )
    return result.scalar_one_or_none()


async def _refunded(db: AsyncSession, provider: str, provider_payment_ref: str) -> None:
    payment = (
        await db.execute(
            select(Payment).where(
                Payment.provider == provider, Payment.provider_payment_ref == provider_payment_ref
            )
        )
    ).scalar_one_or_none()
    if payment is None or payment.status != "paid":
        return
    payment.status = "refunded"
    now = utcnow()
    if payment.item_kind == "pack":
        await db.execute(
            update(MinutePack)
            .where(MinutePack.payment_id == payment.id)
            .values(expires_at=now)
            .execution_options(synchronize_session=False)
        )
    else:
        await db.execute(
            update(Subscription)
            .where(Subscription.user_id == payment.user_id, Subscription.provider == provider)
            .values(status="expired")
            .execution_options(synchronize_session=False)
        )
    audit.record(
        db,
        action="billing.payment_refunded",
        target_type="payment",
        target_id=payment.id,
        user_id=payment.user_id,
        actor_id=None,
        meta={"provider": provider},
    )


# --- iptal ------------------------------------------------------------------------------


async def cancel_subscription(
    db: AsyncSession, settings: Settings, registry: ProviderRegistry, user: User
) -> Subscription:
    """Abonelik dönem sonuna kadar sürer, sonra yenilenmez."""
    state = await billing_service.plan_state(db, settings, user.id)
    sub = state.subscription
    if sub is None or sub.status != "active":
        raise NoActiveSubscriptionError
    if sub.provider_subscription_id:
        await registry.payment().cancel_subscription(sub.provider_subscription_id)
    sub.status = "canceled"
    audit.record(
        db,
        action="billing.subscription_canceled",
        target_type="subscription",
        target_id=sub.id,
        user_id=user.id,
        actor_id=user.id,
    )
    await db.commit()
    return sub
