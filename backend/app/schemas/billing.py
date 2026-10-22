from datetime import datetime

from pydantic import BaseModel

from app.billing.catalog import Currency, UsageKind


class PlanOut(BaseModel):
    key: str
    video_minutes: int
    voice_minutes: int
    chat_messages_per_day: int | None
    # Para birimi -> kuruş/sent; boşsa satılmaz.
    prices: dict[Currency, int]


class PackOut(BaseModel):
    key: str
    kind: UsageKind
    minutes: int
    valid_days: int
    prices: dict[Currency, int]


class CatalogOut(BaseModel):
    plans: list[PlanOut]
    packs: list[PackOut]


class BalanceOut(BaseModel):
    allowance_s: int
    plan_used_s: int
    packs_remaining_s: int
    remaining_s: int


class OwnedPackOut(BaseModel):
    pack_key: str
    kind: UsageKind
    remaining_s: int
    expires_at: datetime


class BillingSummaryOut(BaseModel):
    plan_key: str
    # Abonelik durumu; ücretsiz planda null.
    status: str | None
    period_start: datetime
    period_end: datetime
    # Admin: her şey ücretsiz ve sınırsız; bakiyeler bilgi amaçlı.
    unlimited: bool
    video: BalanceOut
    voice: BalanceOut
    messages_today: int
    chat_messages_per_day: int | None
    packs: list[OwnedPackOut]
