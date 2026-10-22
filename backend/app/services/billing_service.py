"""Planlar, dakika bakiyesi ve mesaj sınırı (ADR 0013).

Gerçeğin kaynağı görüşme kayıtlarıdır (``call_sessions``). Biten bir görüşme sonradan
"faturalanır": süresi önce planın bu dönemki dakikalarından, bitince en eski paketten düşülür ve
``usage_charges``'a yazılır. Bu iş yeni görüşme başlarken ve bakiye sorulurken yapılır; görüşme
hangi yoldan biterse bitsin (kullanıcı, ajan, yeni görüşme, Miras iptali) atlanmaz.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.catalog import FREE_PLAN, Plan, PlanCatalog, UsageKind, load_plan_catalog
from app.core.config import Settings
from app.database import utcnow
from app.models.billing import MinutePack, Subscription, UsageCharge
from app.models.call import CallSession
from app.models.conversation import Conversation, Message
from app.models.user import User

# Bundan kısa bakiyeyle görüşme açılmaz: açılış ve selamlaşma bile sürer.
MIN_CALL_S = 30
# Bu durumlardaki abonelik dönem sonuna kadar geçerlidir (iptal edilen de dönemi bitirir).
_VALID_STATUSES = ("active", "canceled")


class MinutesExhaustedError(RuntimeError):
    """Kullanıcının bu tür görüşme için dakikası kalmadı."""


class ProviderBudgetExhaustedError(RuntimeError):
    """Sağlayıcı bütçe kilidi doldu (``video_total_budget_s``); kimse görüntülü görüşemez."""


class ChatLimitReachedError(RuntimeError):
    """Planın günlük mesaj sınırı doldu."""


@dataclass(frozen=True, slots=True)
class PlanState:
    plan: Plan
    period_start: datetime
    period_end: datetime
    subscription: Subscription | None


@dataclass(frozen=True, slots=True)
class KindBalance:
    allowance_s: int
    plan_used_s: int
    packs_remaining_s: int

    @property
    def plan_remaining_s(self) -> int:
        return max(0, self.allowance_s - self.plan_used_s)

    @property
    def remaining_s(self) -> int:
        return self.plan_remaining_s + self.packs_remaining_s


def catalog(settings: Settings) -> PlanCatalog:
    return load_plan_catalog(settings.plans_config)


def is_unlimited(user: User) -> bool:
    """Admin her şeyi ücretsiz ve sınırsız kullanır (gösterim için, ADR 0013)."""
    return user.role == "admin"


def _month(at: datetime) -> tuple[datetime, datetime]:
    start = datetime(at.year, at.month, 1, tzinfo=UTC)
    end = datetime(at.year + (at.month == 12), at.month % 12 + 1, 1, tzinfo=UTC)
    return start, end


async def plan_state(
    db: AsyncSession, settings: Settings, user_id: uuid.UUID, at: datetime | None = None
) -> PlanState:
    """``at`` anında geçerli plan ve dönemi. Geçerli abonelik yoksa ücretsiz plan, takvim ayı
    (``subscription`` o zaman boş)."""
    at = at or utcnow()
    subscription = (
        await db.execute(select(Subscription).where(Subscription.user_id == user_id))
    ).scalar_one_or_none()
    plans = catalog(settings)
    if (
        subscription is not None
        and subscription.status in _VALID_STATUSES
        and subscription.current_period_start <= at < subscription.current_period_end
    ):
        return PlanState(
            plan=plans.plan(subscription.plan_key),
            period_start=subscription.current_period_start,
            period_end=subscription.current_period_end,
            subscription=subscription,
        )
    start, end = _month(at)
    return PlanState(plans.plan(FREE_PLAN), start, end, None)


def call_seconds(call: CallSession, now: datetime | None = None) -> int:
    """Görüşmede geçen süre; hiç başlamadıysa 0. Sürmekte olan görüşme şu ana kadar sayılır.
    Görüşme kendi üst sınırını geçemez (ajan kapatmakta gecikse bile)."""
    if call.started_at is None:
        return 0
    end = call.ended_at or now or utcnow()
    seconds = int((end - call.started_at).total_seconds())
    return max(0, min(seconds, call.max_duration_s))


async def _plan_used(
    db: AsyncSession, user_id: uuid.UUID, kind: str, period_start: datetime
) -> int:
    used = await db.scalar(
        select(func.coalesce(func.sum(UsageCharge.seconds), 0)).where(
            UsageCharge.user_id == user_id,
            UsageCharge.kind == kind,
            UsageCharge.source == "plan",
            UsageCharge.period_start == period_start,
        )
    )
    return int(used or 0)


async def _packs_remaining(
    db: AsyncSession, user_id: uuid.UUID, kind: str, at: datetime
) -> list[tuple[MinutePack, int]]:
    """Süresi geçmemiş paketler ve kalan saniyeleri, en eski önce (önce o harcanır)."""
    used = (
        select(UsageCharge.pack_id, func.sum(UsageCharge.seconds).label("used"))
        .where(UsageCharge.user_id == user_id, UsageCharge.pack_id.is_not(None))
        .group_by(UsageCharge.pack_id)
        .subquery()
    )
    rows = await db.execute(
        select(MinutePack, func.coalesce(used.c.used, 0))
        .outerjoin(used, used.c.pack_id == MinutePack.id)
        .where(
            MinutePack.user_id == user_id,
            MinutePack.kind == kind,
            MinutePack.purchased_at <= at,
            MinutePack.expires_at > at,
        )
        .order_by(MinutePack.purchased_at, MinutePack.id)
    )
    out: list[tuple[MinutePack, int]] = []
    for pack, pack_used in rows.all():
        remaining = pack.seconds_total - int(pack_used)
        if remaining > 0:
            out.append((pack, remaining))
    return out


async def settle(db: AsyncSession, settings: Settings, user: User) -> None:
    """Bitmiş ama faturalanmamış görüşmeleri plana/paketlere düşer (commit çağırana kalır)."""
    calls = (
        (
            await db.execute(
                select(CallSession)
                .where(
                    CallSession.user_id == user.id,
                    CallSession.status == "ended",
                    CallSession.billed_at.is_(None),
                )
                .order_by(CallSession.created_at)
                # Satırlar az önce toplu UPDATE ile kapanmış olabilir; bellekteki eski hali değil,
                # veritabanındaki güncel hali okunsun.
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    for call in calls:
        # Aynı görüşmeyi iki istek aynı anda faturalamasın: önce satırı "faturalandı" diye
        # işaretleyen kazanır (Postgres'te ikinci istek satır kilidinde bekleyip 0 satır görür).
        claimed = await db.execute(
            update(CallSession)
            .where(CallSession.id == call.id, CallSession.billed_at.is_(None))
            .values(billed_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if getattr(claimed, "rowcount", 0) != 1:
            continue
        seconds = call_seconds(call)
        if seconds == 0 or call.started_at is None:
            continue
        kind: UsageKind = "video" if call.mode == "video" else "voice"
        if is_unlimited(user):
            db.add(_charge(call, kind, "admin", seconds))
            continue
        state = await plan_state(db, settings, user.id, call.started_at)
        plan_left = state.plan.allowance_s(kind) - await _plan_used(
            db, user.id, kind, state.period_start
        )
        take = min(seconds, max(0, plan_left))
        if take:
            db.add(_charge(call, kind, "plan", take, period_start=state.period_start))
            seconds -= take
        for pack, remaining in await _packs_remaining(db, user.id, kind, call.started_at):
            if seconds == 0:
                break
            take = min(seconds, remaining)
            db.add(_charge(call, kind, "pack", take, pack_id=pack.id))
            seconds -= take
        if seconds:
            db.add(_charge(call, kind, "overage", seconds))
    await db.flush()


def _charge(
    call: CallSession,
    kind: str,
    source: str,
    seconds: int,
    *,
    period_start: datetime | None = None,
    pack_id: uuid.UUID | None = None,
) -> UsageCharge:
    return UsageCharge(
        user_id=call.user_id,
        call_id=call.id,
        kind=kind,
        source=source,
        seconds=seconds,
        period_start=period_start,
        pack_id=pack_id,
    )


async def balance(
    db: AsyncSession, settings: Settings, user: User, kind: UsageKind, state: PlanState
) -> KindBalance:
    """Faturalanmış görüşmelere göre bakiye (önce ``settle`` çağrılmalı)."""
    now = utcnow()
    packs = await _packs_remaining(db, user.id, kind, now)
    return KindBalance(
        allowance_s=state.plan.allowance_s(kind),
        plan_used_s=await _plan_used(db, user.id, kind, state.period_start),
        packs_remaining_s=sum(remaining for _, remaining in packs),
    )


async def video_seconds_all_users(db: AsyncSession) -> int:
    """Herkesin toplam görüntülü görüşme süresi (sürenler dahil); sağlayıcı bütçe kilidi için."""
    now = utcnow()
    calls = (
        await db.execute(
            select(CallSession).where(
                CallSession.mode == "video", CallSession.started_at.is_not(None)
            )
        )
    ).scalars()
    return sum(call_seconds(call, now) for call in calls)


async def call_limit_s(
    db: AsyncSession, settings: Settings, user: User, kind: UsageKind, max_duration_s: int
) -> int:
    """Yeni görüşme en fazla kaç saniye sürebilir. Bakiye yoksa hata.

    Kullanıcının açık görüşmesi kalmamış olmalı (``start_call`` önce eskileri kapatır); yoksa
    o görüşmenin süresi henüz düşülmemiş olur.
    """
    limit = max_duration_s
    if kind == "video" and settings.video_total_budget_s is not None:
        budget_left = settings.video_total_budget_s - await video_seconds_all_users(db)
        if budget_left < MIN_CALL_S:
            raise ProviderBudgetExhaustedError
        limit = min(limit, budget_left)
    # Görüşme reddedilse de faturalanan süre kalsın (eski görüşmeleri kapatma da onunla gider).
    await settle(db, settings, user)
    await db.commit()
    if is_unlimited(user):
        return limit
    state = await plan_state(db, settings, user.id)
    remaining = (await balance(db, settings, user, kind, state)).remaining_s
    if remaining < MIN_CALL_S:
        raise MinutesExhaustedError
    return min(limit, remaining)


def _day_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=UTC)


async def messages_today(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Bugün (UTC) yazılan mesajlar (yalnızca kullanıcınınkiler, yalnızca metin sohbeti)."""
    count = await db.scalar(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Conversation.user_id == user_id,
            Message.role == "user",
            Message.channel == "text",
            Message.created_at >= _day_start(utcnow()),
        )
    )
    return int(count or 0)


async def ensure_can_send_message(db: AsyncSession, settings: Settings, user: User) -> None:
    if is_unlimited(user):
        return
    state = await plan_state(db, settings, user.id)
    limit = state.plan.chat_messages_per_day
    if limit is not None and await messages_today(db, user.id) >= limit:
        raise ChatLimitReachedError


@dataclass(frozen=True, slots=True)
class Summary:
    state: PlanState
    unlimited: bool
    video: KindBalance
    voice: KindBalance
    messages_today: int
    packs: list[tuple[MinutePack, int]]


async def summary(db: AsyncSession, settings: Settings, user: User) -> Summary:
    """Profil'deki "Planım" kartı için her şey. Bekleyen görüşmeleri de faturalar."""
    await settle(db, settings, user)
    await db.commit()
    state = await plan_state(db, settings, user.id)
    now = utcnow()
    packs = await _packs_remaining(db, user.id, "video", now) + await _packs_remaining(
        db, user.id, "voice", now
    )
    return Summary(
        state=state,
        unlimited=is_unlimited(user),
        video=await balance(db, settings, user, "video", state),
        voice=await balance(db, settings, user, "voice", state),
        messages_today=await messages_today(db, user.id),
        packs=packs,
    )


def pack_expiry(purchased_at: datetime, valid_days: int) -> datetime:
    return purchased_at + timedelta(days=valid_days)
