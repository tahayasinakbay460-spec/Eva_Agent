import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, utcnow
from app.models.base import TimestampMixin, UTCDateTime, UUIDPrimaryKeyMixin


class Subscription(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Kullanıcının ücretli planı (ADR 0013). Satır yoksa ya da süresi geçtiyse kullanıcı
    ücretsiz plandadır. Yalnızca ödeme sağlayıcısının doğrulanmış olayıyla açılır/uzar."""

    __tablename__ = "subscriptions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    plan_key: Mapped[str] = mapped_column(String(32), nullable=False)
    # active | canceled (dönem sonuna kadar geçerli) | past_due (ödeme alınamadı) | expired
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_subscription_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, unique=True
    )
    current_period_start: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    current_period_end: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class MinutePack(UUIDPrimaryKeyMixin, Base):
    """Satın alınmış ek dakika paketi. Kullanılan kısmı ``usage_charges``'tan hesaplanır."""

    __tablename__ = "minute_packs"
    __table_args__ = (Index("ix_minute_packs_user_kind", "user_id", "kind"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    pack_key: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # video | voice
    seconds_total: Mapped[int] = mapped_column(Integer, nullable=False)
    # Hangi ödemeyle alındı (iade edilirse paket kapanır).
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("payments.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    purchased_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class UsageCharge(UUIDPrimaryKeyMixin, Base):
    """Bir görüşmenin süresinin nereden düşüldüğü. Bir görüşme birkaç satıra bölünebilir
    (planın kalanı + bir paket). Kaynaklar: plan | pack | admin (ücretsiz) | overage (bakiye
    yetmedi; normalde olmaz, ölçüm için tutulur)."""

    __tablename__ = "usage_charges"
    __table_args__ = (
        Index("ix_usage_charges_user_kind_period", "user_id", "kind", "period_start"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    call_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("call_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # video | voice
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    pack_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("minute_packs.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # Plan kaynağında hangi döneme sayıldığı (dönem başı).
    period_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class Payment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Bir satın alma denemesi (ödeme sayfası açıldı). Sağlayıcının doğrulanmış olayıyla
    ``paid`` olur; plan ya da paket ancak o zaman açılır. Kart bilgisi burada hiç yok."""

    __tablename__ = "payments"
    __table_args__ = (Index("ix_payments_user_created", "user_id", "created_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    item_kind: Mapped[str] = mapped_column(String(8), nullable=False)  # plan | pack
    item_key: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    # pending | paid | failed | refunded
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    provider_checkout_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_payment_ref: Mapped[str | None] = mapped_column(
        String(128), nullable=True, unique=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
