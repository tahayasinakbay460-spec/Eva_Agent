"""Kimlik doğrulamanın temel parçaları: oturumlar, token'lar ve "giriş yapmış kullanıcı"
bağımlılığı (ADR 0012).

Token'lar 256 bitlik rastgele metinlerdir; veritabanında yalnızca SHA-256 özeti tutulur.
Böylece veritabanı sızsa bile kullanılabilir token sızmaz.

- Web: token'lar JavaScript'in okuyamadığı ``httpOnly`` çerezlerde (``eva_at`` erişim, 15 dk;
  ``eva_rt`` yenileme, yalnızca ``/auth/refresh``'e gider). Çerezle gelen veri değiştiren her
  istek ``X-EVA-CSRF`` başlığı ister: başka bir site bu başlığı ekleyemez (CSRF koruması).
- Mobil / testler: aynı erişim token'ı ``Authorization: Bearer`` başlığıyla da kabul edilir.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.database import get_db, utcnow
from app.models.session import AuthSession
from app.models.user import User

_bearer = HTTPBearer(auto_error=False)

ACCESS_COOKIE = "eva_at"
REFRESH_COOKIE = "eva_rt"
DEVICE_COOKIE = "eva_device"
REFRESH_PATH = "/auth/refresh"
CSRF_HEADER = "x-eva-csrf"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# "Son kullanım" her istekte değil, bu aralıkla yazılır (her istekte veritabanı yazmasın).
_TOUCH_EVERY = timedelta(minutes=5)


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    session: AuthSession
    access_token: str
    refresh_token: str


async def issue_session(
    db: AsyncSession,
    user: User,
    settings: Settings,
    *,
    device_hash: str | None = None,
    device_label: str | None = None,
) -> IssuedTokens:
    """Yeni bir giriş oturumu açar; düz token'lar yalnızca burada, bir kez görünür."""
    now = utcnow()
    access, refresh = generate_token(), generate_token()
    session = AuthSession(
        user_id=user.id,
        token_hash=hash_token(access),
        access_expires_at=now + timedelta(seconds=settings.access_ttl_s),
        refresh_hash=hash_token(refresh),
        refreshed_at=now,
        expires_at=now + timedelta(hours=settings.session_ttl_hours),
        device_hash=device_hash,
        device_label=device_label,
        last_used_at=now,
    )
    db.add(session)
    await db.commit()
    return IssuedTokens(session, access, refresh)


class RefreshRaceError(Exception):
    """Aynı tarayıcının başka sekmesi az önce yeniledi; çerezler zaten güncel."""


async def rotate_refresh(db: AsyncSession, refresh_token: str, settings: Settings) -> IssuedTokens:
    """Yenileme token'ını kullanır ve ikisini birden yeniler. Geçersizse ``LookupError``.

    Eski (bir önceki) yenileme token'ı tekrar gelirse token çalınmış demektir: oturum hemen
    kapanır (yeniden kullanım tespiti, §11.2). Yalnızca birkaç saniye önce yenilenmiş bir
    oturumda bu, iki sekmenin yarışıdır ve ``RefreshRaceError`` verilir."""
    digest = hash_token(refresh_token)
    now = utcnow()
    session = (
        await db.execute(
            select(AuthSession).where(
                or_(AuthSession.refresh_hash == digest, AuthSession.prev_refresh_hash == digest)
            )
        )
    ).scalar_one_or_none()
    if session is None or session.revoked_at is not None or session.expires_at <= now:
        raise LookupError("unknown refresh token")
    if session.refresh_hash != digest:
        recent = session.refreshed_at is not None and now - session.refreshed_at < timedelta(
            seconds=settings.refresh_grace_s
        )
        if recent:
            raise RefreshRaceError
        session.revoked_at = now
        await db.commit()
        raise LookupError("refresh token reused")

    access, refresh = generate_token(), generate_token()
    session.token_hash = hash_token(access)
    session.access_expires_at = now + timedelta(seconds=settings.access_ttl_s)
    session.prev_refresh_hash = digest
    session.refresh_hash = hash_token(refresh)
    session.refreshed_at = now
    session.expires_at = now + timedelta(hours=settings.session_ttl_hours)
    session.last_used_at = now
    await db.commit()
    return IssuedTokens(session, access, refresh)


async def revoke_session_by_id(db: AsyncSession, session_id: uuid.UUID) -> None:
    await db.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    await db.commit()


# --- çerezler -------------------------------------------------------------------


def set_session_cookies(response: Response, tokens: IssuedTokens, settings: Settings) -> None:
    secure = not settings.is_dev
    response.set_cookie(
        ACCESS_COOKIE,
        tokens.access_token,
        max_age=settings.access_ttl_s,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=secure,
        samesite="strict",
        path=REFRESH_PATH,
    )


def clear_session_cookies(response: Response, settings: Settings) -> None:
    secure = not settings.is_dev
    response.delete_cookie(ACCESS_COOKIE, path="/", secure=secure, httponly=True, samesite="strict")
    response.delete_cookie(
        REFRESH_COOKIE, path=REFRESH_PATH, secure=secure, httponly=True, samesite="strict"
    )


def request_token(request: Request) -> tuple[str, bool] | None:
    """İstekteki erişim token'ı ve çerezden mi geldiği. Başlık çerezden önce gelir."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip(), False
    cookie = request.cookies.get(ACCESS_COOKIE)
    if cookie:
        return cookie, True
    return None


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_csrf_header(request: Request) -> None:
    """Çerezle kimlik doğrulayan, veri değiştiren isteklerde özel başlık şart. Tarayıcı bunu
    başka bir sitenin formuna ya da isteğine ekletmez (eklemek CORS ön kontrolüne takılır)."""
    if request.method not in _SAFE_METHODS and not request.headers.get(CSRF_HEADER):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="csrf_header_missing")


async def get_current_user(
    request: Request,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    found = request_token(request)
    if found is None:
        raise _unauthorized()
    token, from_cookie = found
    if from_cookie:
        require_csrf_header(request)
    result = await db.execute(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    )
    session = result.scalar_one_or_none()
    now = utcnow()
    if (
        session is None
        or session.revoked_at is not None
        or session.expires_at <= now
        or session.access_expires_at <= now
    ):
        raise _unauthorized()
    request.state.auth_session_id = session.id
    request.state.user_id = session.user_id
    if session.last_used_at is None or now - session.last_used_at > _TOUCH_EVERY:
        session.last_used_at = now
        await db.commit()
    user = session.user
    # Vefat sonrası Miras'ın hareketsizlik saati (ADR 0011); uyarı sürecini de durdurur.
    from app.services.legacy_posthumous_service import touch_activity

    await touch_activity(db, user)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def step_up_valid_until(session: AuthSession, ttl_s: int) -> datetime | None:
    """Adım-yukarı doğrulamanın bittiği an; hiç yapılmadıysa ya da süresi geçtiyse None."""
    if session.step_up_at is None:
        return None
    until = session.step_up_at + timedelta(seconds=ttl_s)
    return until if until > utcnow() else None


async def current_auth_session(request: Request, db: AsyncSession) -> AuthSession:
    session = await db.get(AuthSession, request.state.auth_session_id, populate_existing=True)
    if session is None:  # pragma: no cover - get_current_user az önce buldu
        raise _unauthorized()
    return session


async def require_step_up(
    request: Request,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """Hassas işlemler için (§11.2): bu oturumda kimlik yakın zamanda yeniden doğrulanmış
    olmalı. Değilse 403 + ``step_up_required``; istemci doğrulama ekranını açar."""
    session = await current_auth_session(request, db)
    if step_up_valid_until(session, request.app.state.settings.step_up_ttl_s) is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="step_up_required")
    return user


SteppedUpUser = Annotated[User, Depends(require_step_up)]


async def require_admin(user: CurrentUser) -> User:
    """Yönetici uçları. Admin değilse uç "yok" sayılır (404): yönetim yüzeyi ele verilmesin."""
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return user


AdminUser = Annotated[User, Depends(require_admin)]


async def require_admin_step_up(
    request: Request, user: AdminUser, db: Annotated[AsyncSession, Depends(get_db)]
) -> User:
    """Biyometrik dosyalara bakmak ve karar vermek: admin + yakın zamanda adım-yukarı."""
    session = await current_auth_session(request, db)
    if step_up_valid_until(session, request.app.state.settings.step_up_ttl_s) is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="step_up_required")
    return user


SteppedUpAdmin = Annotated[User, Depends(require_admin_step_up)]
