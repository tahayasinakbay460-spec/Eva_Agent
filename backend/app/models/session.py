import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.base import TimestampMixin, UTCDateTime, UUIDPrimaryKeyMixin
from app.models.user import User


class AuthSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Bir cihazdaki giriş oturumu (ADR 0012). İki token'ı vardır, ikisinin de yalnızca
    SHA-256 özeti saklanır:

    - erişim token'ı (``token_hash``): kısa ömürlü (``access_expires_at``), her istekte;
    - yenileme token'ı (``refresh_hash``): oturum boyunca, her kullanımda yenisiyle değişir.
      Eskisi (``prev_refresh_hash``) bir daha gelirse token çalınmış sayılır, oturum kapanır.
    """

    __tablename__ = "sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    access_expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    refresh_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    prev_refresh_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    refreshed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Oturumun (yenileme token'ının) bittiği an; her yenilemede ileri kayar.
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Kullanıcı bu oturumda en son ne zaman kimliğini yeniden doğruladı (adım-yukarı, §11.2).
    # Hassas işlemler (ses/yüz kaydı, rıza değişikliği...) bunun yakın zamanda olmasını ister.
    step_up_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Cihaz: tarayıcıdaki kalıcı cihaz çerezinin özeti (yeni cihaz bildirimi için) ve
    # "Chrome · Windows" gibi kaba bir etiket. IP adresi saklanmaz (veri minimizasyonu).
    device_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    device_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    user: Mapped[User] = relationship(lazy="joined")
