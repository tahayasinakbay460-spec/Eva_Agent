import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.billing.catalog import Currency, UsageKind
from app.providers.base import PaymentItemKind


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


class CheckoutCreate(BaseModel):
    item_kind: PaymentItemKind
    item_key: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_]+$")
    currency: Currency


class CheckoutOut(BaseModel):
    payment_id: uuid.UUID
    # Sağlayıcının ödeme sayfası; tarayıcı buraya yönlendirilir.
    url: str


class PaymentOut(BaseModel):
    id: uuid.UUID
    item_kind: PaymentItemKind
    item_key: str
    amount_minor: int
    currency: Currency
    # pending | paid | failed | refunded
    status: str


class MockPayRequest(BaseModel):
    payment_id: uuid.UUID
