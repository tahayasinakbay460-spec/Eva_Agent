"""Giriş oturumları ve cihazlar (ADR 0012, §11.2): girişte oturum açma, yeni cihaz bildirimi,
"Cihazlarım" listesi ve uzaktan çıkış.

Cihaz, tarayıcıdaki kalıcı ``eva_device`` çereziyle tanınır (rastgele; kimliği ele vermez).
Bu kullanıcı o cihazdan daha önce hiç girmediyse ve başka bir cihazda oturumu olduysa
e-postasına "yeni cihazdan giriş" bildirimi gider. IP adresi saklanmaz.
"""

import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import (
    DEVICE_COOKIE,
    IssuedTokens,
    hash_token,
    issue_session,
    set_session_cookies,
)
from app.database import utcnow
from app.models.session import AuthSession
from app.models.user import User
from app.providers.base import MessagingProvider, OutboundMessage, ProviderError

log = logging.getLogger("eva.sessions")

DEVICE_COOKIE_MAX_AGE = 400 * 24 * 3600  # tarayıcıların izin verdiği en uzun süreye yakın

_BROWSERS = (
    ("Edg/", "Edge"),
    ("OPR/", "Opera"),
    ("SamsungBrowser/", "Samsung Internet"),
    ("Firefox/", "Firefox"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
)
_SYSTEMS = (
    ("Windows", "Windows"),
    ("Android", "Android"),
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Mac OS X", "Mac"),
    ("Linux", "Linux"),
)


def device_label(user_agent: str | None) -> str | None:
    """ "Chrome · Windows" gibi kaba bir etiket. Tam tarayıcı imzası saklanmaz."""
    if not user_agent:
        return None
    browser = next((name for key, name in _BROWSERS if key in user_agent), None)
    system = next((name for key, name in _SYSTEMS if key in user_agent), None)
    label = " · ".join(p for p in (browser, system) if p)
    return label[:64] or None


def _device_id(request: Request) -> str:
    current = request.cookies.get(DEVICE_COOKIE, "")
    # Yalnızca kendi ürettiğimiz biçimi kabul et; başka bir şeyse yenisini ver.
    if re.fullmatch(r"[A-Za-z0-9_-]{20,64}", current):
        return current
    return secrets.token_urlsafe(24)


async def start(
    db: AsyncSession,
    request: Request,
    response: Response,
    user: User,
    *,
    messaging: MessagingProvider | None = None,
) -> IssuedTokens:
    """Başarılı girişten sonra: oturumu aç, çerezleri yaz, gerekirse yeni cihaz bildirimi."""
    settings: Settings = request.app.state.settings
    device_id = _device_id(request)
    device_hash = hash_token(f"{user.id}:{device_id}")
    label = device_label(request.headers.get("user-agent"))

    seen_before = await db.scalar(
        select(AuthSession.id).where(AuthSession.user_id == user.id).limit(1)
    )
    known_device = await db.scalar(
        select(AuthSession.id)
        .where(AuthSession.user_id == user.id, AuthSession.device_hash == device_hash)
        .limit(1)
    )
    tokens = await issue_session(db, user, settings, device_hash=device_hash, device_label=label)
    set_session_cookies(response, tokens, settings)
    response.set_cookie(
        DEVICE_COOKIE,
        device_id,
        max_age=DEVICE_COOKIE_MAX_AGE,
        httponly=True,
        secure=not settings.is_dev,
        samesite="strict",
        path="/",
    )

    if seen_before is not None and known_device is None and user.email and messaging is not None:
        await _notify_new_device(messaging, user, label)
    return tokens


async def _notify_new_device(messaging: MessagingProvider, user: User, label: str | None) -> None:
    """Bildirim gönderilemese de giriş başarılı sayılır (e-posta sağlayıcısı düşmüş olabilir)."""
    assert user.email is not None
    try:
        await messaging.send(
            OutboundMessage(
                channel="email",
                to=user.email,
                template="new_device_login",
                locale=user.locale,
                params={
                    "device": label or "?",
                    "when": utcnow().strftime("%d.%m.%Y %H:%M UTC"),
                },
            )
        )
    except ProviderError:
        log.warning("new device notice could not be sent")


@dataclass(frozen=True, slots=True)
class SessionView:
    id: uuid.UUID
    device_label: str | None
    created_at: datetime
    last_used_at: datetime | None
    current: bool


async def list_active(
    db: AsyncSession, user: User, current_id: uuid.UUID | None
) -> list[SessionView]:
    now = utcnow()
    rows = (
        await db.execute(
            select(AuthSession)
            .where(
                AuthSession.user_id == user.id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
            .order_by(AuthSession.created_at.desc())
        )
    ).scalars()
    return [
        SessionView(s.id, s.device_label, s.created_at, s.last_used_at, s.id == current_id)
        for s in rows
    ]


async def revoke(db: AsyncSession, user: User, session_id: uuid.UUID) -> bool:
    """Kullanıcının kendi oturumlarından birini kapatır; başkasınınsa hiçbir şey yapmaz."""
    result = await db.execute(
        update(AuthSession)
        .where(
            AuthSession.id == session_id,
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return bool(getattr(result, "rowcount", 0))


async def revoke_others(db: AsyncSession, user: User, keep_id: uuid.UUID) -> None:
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == user.id,
            AuthSession.id != keep_id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    await db.commit()
