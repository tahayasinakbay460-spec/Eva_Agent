"""Google ile giriş ve misafir girişi (ADR 0016).

Google:
- Tarayıcı Google'dan bir kimlik token'ı (imzalı JWT) alır ve bize yollar. Token'ı Google'ın
  resmi kütüphanesi doğrular: imza, süre ve "bu token bizim uygulamamız için mi" (aud).
  "Google mı üretti" (iss) kontrolünü kütüphane yapmadığı için biz yapıyoruz (Google dokümanı).
- Kullanıcı e-postayla değil Google'ın kalıcı numarasıyla (``sub``) tanınır.
- Aynı e-postayla zaten bir EVA hesabı varsa, yalnızca Google o adresin gerçek sahibiyse
  (gmail.com ya da Google Workspace alan adı + doğrulanmış) hesaplar birleştirilir. Aksi halde
  başkasının e-postasını yazıp Google hesabı açan biri o kişinin EVA hesabına girebilirdi.

Misafir:
- Bilgi vermeden içeri alır; beyanlar (18+, yapay zekâ bildirimi) yine zorunludur.
- IP başına saatte sınırlı; görüntülü görüşme kapalı (maliyet). Google bağlanınca misafirlik biter.
"""

import asyncio
import secrets
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import utcnow
from app.models.user import User
from app.services.auth_service import AuthFailedError

_GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
GUEST_NAMES = {"tr": "Misafir", "en": "Guest"}


class DeclarationsRequiredError(Exception):
    """İlk kayıt: 18+ ve yapay zekâ bildirimi onayı olmadan hesap açılmaz (§7, §12)."""


class EmailTakenError(Exception):
    """Bu e-postayla başka yoldan açılmış bir hesap var ve Google o adresin sahibi sayılmaz."""


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    sub: str
    email: str | None
    # Google bu e-postanın sahibi mi (dokümandaki kural: gmail.com ya da hd + doğrulanmış)?
    email_authoritative: bool
    name: str | None


class GoogleVerifier(Protocol):
    async def verify(self, credential: str) -> GoogleIdentity: ...


def identity_from_claims(claims: dict[str, Any]) -> GoogleIdentity:
    """Doğrulanmış token içeriğinden kimlik. ``iss`` burada kontrol edilir."""
    if claims.get("iss") not in _GOOGLE_ISSUERS:
        raise AuthFailedError("wrong issuer")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise AuthFailedError("missing sub")
    email = claims.get("email")
    email = email.strip().lower() if isinstance(email, str) and email else None
    verified = claims.get("email_verified") is True
    authoritative = bool(email and verified and (email.endswith("@gmail.com") or claims.get("hd")))
    name = claims.get("given_name") or claims.get("name")
    return GoogleIdentity(
        sub=sub,
        email=email,
        email_authoritative=authoritative,
        name=str(name)[:80] if name else None,
    )


class GoogleTokenVerifier:
    """Gerçek doğrulayıcı: google-auth kütüphanesi. Kütüphane senkron çalışıp Google'ın
    açık anahtarlarını ağdan çektiği için ayrı bir iş parçacığında çağrılır (sohbeti
    bloklamasın, §2 kural 7)."""

    def __init__(self, client_id: str) -> None:
        self._client_id = client_id

    async def verify(self, credential: str) -> GoogleIdentity:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token

        try:
            claims = await asyncio.to_thread(
                id_token.verify_oauth2_token,
                credential,
                google_requests.Request(),
                self._client_id,
            )
        except ValueError as exc:  # imza, süre ya da aud tutmadı
            raise AuthFailedError("invalid google token") from exc
        return identity_from_claims(dict(claims))


async def sign_in_with_google(
    db: AsyncSession,
    identity: GoogleIdentity,
    *,
    locale: str,
    declarations: bool,
) -> User:
    user = await db.scalar(select(User).where(User.google_sub == identity.sub))
    if user is not None:
        return user

    if identity.email is not None:
        existing = await db.scalar(select(User).where(func.lower(User.email) == identity.email))
        if existing is not None:
            # Google adresin sahibi değilse ya da hesap başka bir Google hesabına
            # bağlıysa: birleştirme yok.
            if not identity.email_authoritative or existing.google_sub is not None:
                raise EmailTakenError()
            existing.google_sub = identity.sub
            existing.is_guest = False
            await db.commit()
            return existing

    if not declarations:
        raise DeclarationsRequiredError()
    now = utcnow()
    user = User(
        handle=f"g_{secrets.token_hex(8)}",
        display_name=identity.name or GUEST_NAMES.get(locale, "Misafir"),
        locale=locale,
        google_sub=identity.sub,
        # E-posta yalnızca Google sahibini doğruladıysa hesaba yazılır.
        email=identity.email if identity.email_authoritative else None,
        email_verified_at=now if identity.email_authoritative else None,
        age_confirmed_at=now,
        ai_disclosure_accepted_at=now,
    )
    db.add(user)
    await db.commit()
    return user


async def create_guest(db: AsyncSession, *, locale: str) -> User:
    now = utcnow()
    user = User(
        handle=f"m_{secrets.token_hex(8)}",
        display_name=GUEST_NAMES.get(locale, "Misafir"),
        locale=locale,
        is_guest=True,
        age_confirmed_at=now,
        ai_disclosure_accepted_at=now,
    )
    db.add(user)
    await db.commit()
    return user
