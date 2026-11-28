"""Kimlik doğrulama uç noktaları (giriş, kayıt, çıkış).

Passkey ile kayıt/giriş (ADR 0002) de öncekiyle aynı opak oturum token'ını verir.
``/auth/dev-login`` yalnızca ``EVA_ENV`` dev/test iken vardır.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import client_key, rate_limited
from app.core.security import (
    REFRESH_COOKIE,
    CurrentUser,
    IssuedTokens,
    RefreshRaceError,
    clear_session_cookies,
    current_auth_session,
    require_csrf_header,
    revoke_session_by_id,
    rotate_refresh,
    set_session_cookies,
    step_up_valid_until,
)
from app.database import get_db, utcnow
from app.models.auth import Passkey
from app.models.user import User
from app.providers.base import MessageReceipt, OutboundMessage
from app.schemas.auth import (
    AuthProvidersOut,
    CodeFlowOut,
    CodeVerifyRequest,
    DevLoginRequest,
    GoogleSignInRequest,
    GuestSignInRequest,
    PasskeyOptionsOut,
    PasskeySignUpRequest,
    PasskeyVerifyRequest,
    PasswordLoginRequest,
    PasswordResetRequest,
    PasswordResetVerifyRequest,
    PasswordSignUpRequest,
    RefreshOut,
    RefreshRequest,
    SessionOut,
    StepUpPasswordRequest,
    StepUpStatusOut,
    TokenOut,
    UserOut,
)
from app.services import (
    auth_service,
    password_auth_service,
    session_service,
    social_auth_service,
)

router = APIRouter(prefix="/auth", tags=["auth"])

DB = Annotated[AsyncSession, Depends(get_db)]
AUTH_LIMIT = [Depends(rate_limited("auth", "rate_limit_auth_per_minute", per_ip=True))]
DEFAULT_LIMIT = [Depends(rate_limited("default", "rate_limit_default_per_minute"))]


async def _signed_in(
    db: AsyncSession, request: Request, response: Response, user: User
) -> TokenOut:
    """Her başarılı girişin ortak sonu: oturum, httpOnly çerezler, yeni cihaz bildirimi.
    Token'lar gövdede de döner (mobil istemci için); web istemcisi onları saklamaz."""
    tokens = await session_service.start(
        db, request, response, user, messaging=request.app.state.registry.messaging()
    )
    return _token_out(tokens, user)


def _token_out(tokens: IssuedTokens, user: User) -> TokenOut:
    return TokenOut(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        user=UserOut.model_validate(user),
    )


def _auth_failed() -> HTTPException:
    # Her hatada aynı cevap: saldırgan hangi kontrolün tutmadığını öğrenemez.
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Verification failed")


@router.post("/passkey/register/options", response_model=PasskeyOptionsOut, dependencies=AUTH_LIMIT)
async def passkey_register_options(
    request: Request, body: PasskeySignUpRequest, db: DB
) -> PasskeyOptionsOut:
    form = auth_service.SignUpForm(display_name=body.display_name.strip(), locale=body.locale)
    ceremony = await auth_service.begin_registration(db, request.app.state.settings, form)
    return PasskeyOptionsOut(flow_id=ceremony.flow_id, options=ceremony.options)


@router.post("/passkey/register/verify", response_model=TokenOut, dependencies=AUTH_LIMIT)
async def passkey_register_verify(
    request: Request, response: Response, body: PasskeyVerifyRequest, db: DB
) -> TokenOut:
    settings = request.app.state.settings
    try:
        user = await auth_service.finish_registration(db, settings, body.flow_id, body.credential)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return await _signed_in(db, request, response, user)


@router.post("/passkey/login/options", response_model=PasskeyOptionsOut, dependencies=AUTH_LIMIT)
async def passkey_login_options(request: Request, db: DB) -> PasskeyOptionsOut:
    ceremony = await auth_service.begin_login(db, request.app.state.settings)
    return PasskeyOptionsOut(flow_id=ceremony.flow_id, options=ceremony.options)


@router.post("/passkey/login/verify", response_model=TokenOut, dependencies=AUTH_LIMIT)
async def passkey_login_verify(
    request: Request, response: Response, body: PasskeyVerifyRequest, db: DB
) -> TokenOut:
    settings = request.app.state.settings
    try:
        user = await auth_service.finish_login(db, settings, body.flow_id, body.credential)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return await _signed_in(db, request, response, user)


@router.post(
    "/dev-login",
    response_model=TokenOut,
    dependencies=[Depends(rate_limited("auth", "rate_limit_auth_per_minute", per_ip=True))],
)
async def dev_login(
    request: Request, response: Response, body: DevLoginRequest, db: DB
) -> TokenOut:
    settings = request.app.state.settings
    if not settings.is_dev or not settings.dev_login_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    result = await db.execute(select(User).where(User.handle == body.handle))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(handle=body.handle, display_name=body.display_name)
        db.add(user)
        await db.commit()
    return await _signed_in(db, request, response, user)


# --- Google ve misafir (ADR 0016) --------------------------------------------------


@router.get("/providers", response_model=AuthProvidersOut, dependencies=DEFAULT_LIMIT)
async def providers(request: Request) -> AuthProvidersOut:
    """Giriş ekranı hangi düğmeleri çalışır göstersin. Apple ve telefon henüz yok."""
    settings = request.app.state.settings
    return AuthProvidersOut(google_client_id=settings.google_client_id, apple=False, phone=False)


@router.post("/google", response_model=TokenOut, dependencies=AUTH_LIMIT)
async def google_sign_in(
    request: Request, response: Response, body: GoogleSignInRequest, db: DB
) -> TokenOut:
    verifier: social_auth_service.GoogleVerifier | None = request.app.state.google_verifier
    if verifier is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    try:
        identity = await verifier.verify(body.credential)
        user = await social_auth_service.sign_in_with_google(
            db,
            identity,
            locale=body.locale,
            declarations=body.age_confirmed and body.ai_disclosure_accepted,
        )
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    except social_auth_service.DeclarationsRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="declarations_required"
        ) from exc
    except social_auth_service.EmailTakenError as exc:
        # Hesap var ama Google o adresin sahibi değil: e-postayla girip sonra bağlamalı.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="email_in_use") from exc
    return await _signed_in(db, request, response, user)


@router.post("/guest", response_model=TokenOut, dependencies=AUTH_LIMIT)
async def guest_sign_in(
    request: Request, response: Response, body: GuestSignInRequest, db: DB
) -> TokenOut:
    settings = request.app.state.settings
    limiter = request.app.state.rate_limiter
    key = f"guest:{client_key(request, per_ip=True)}"
    if not await limiter.hit(key, settings.guest_signups_per_hour, 3600.0):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests",
            headers={"Retry-After": "3600"},
        )
    user = await social_auth_service.create_guest(db, locale=body.locale)
    return await _signed_in(db, request, response, user)


@router.get("/me", response_model=UserOut, dependencies=DEFAULT_LIMIT)
async def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=DEFAULT_LIMIT)
async def logout(request: Request, response: Response, user: CurrentUser, db: DB) -> None:
    await revoke_session_by_id(db, request.state.auth_session_id)
    clear_session_cookies(response, request.app.state.settings)


@router.post("/refresh", response_model=RefreshOut, dependencies=AUTH_LIMIT)
async def refresh(
    request: Request, response: Response, db: DB, body: RefreshRequest | None = None
) -> RefreshOut:
    """Erişim token'ını yeniler; yenileme token'ı da her seferinde değişir (ADR 0012).

    Web: token çerezden gelir, yenileri çereze yazılır ve gövdede **dönmez** (sayfadaki bir
    betik okuyamasın). Mobil: token gövdede gelir, yenileri gövdede döner."""
    settings = request.app.state.settings
    body_token = body.refresh_token if body is not None else None
    from_cookie = body_token is None
    presented = request.cookies.get(REFRESH_COOKIE) if from_cookie else body_token
    if from_cookie:
        require_csrf_header(request)
    if not presented:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    try:
        tokens = await rotate_refresh(db, presented, settings)
    except RefreshRaceError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="refresh_race") from exc
    except LookupError as exc:
        clear_session_cookies(response, settings)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers=dict(response.headers),
        ) from exc
    user = tokens.session.user
    if from_cookie:
        set_session_cookies(response, tokens, settings)
        return RefreshOut(user=UserOut.model_validate(user))
    return RefreshOut(
        user=UserOut.model_validate(user),
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
    )


# --- cihazlarım (açık oturumlar, §11.2) -------------------------------------------


@router.get("/sessions", response_model=list[SessionOut], dependencies=DEFAULT_LIMIT)
async def list_sessions(request: Request, user: CurrentUser, db: DB) -> list[SessionOut]:
    views = await session_service.list_active(db, user, request.state.auth_session_id)
    return [SessionOut.model_validate(v, from_attributes=True) for v in views]


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=DEFAULT_LIMIT,
)
async def revoke_session(session_id: uuid.UUID, user: CurrentUser, db: DB) -> None:
    """Kendi oturumlarından birini kapatır. Başkasının oturumu "yok" sayılır (404)."""
    if not await session_service.revoke(db, user, session_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


@router.post(
    "/sessions/revoke-others",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=DEFAULT_LIMIT,
)
async def revoke_other_sessions(request: Request, user: CurrentUser, db: DB) -> None:
    await session_service.revoke_others(db, user, request.state.auth_session_id)


# --- e-posta + şifre, e-postayla gelen kodla onaylanır (tehdit modeli §2) ----------


def _password_deps(request: Request) -> password_auth_service.Deps:
    return password_auth_service.Deps(
        messaging=request.app.state.registry.messaging(),
        limiter=request.app.state.rate_limiter,
    )


class _CodeCatcher:
    """E-posta kodu geçici olarak kapalıyken mail yerine geçer: göndermez, kodu yakalar."""

    name = "code_catcher"

    def __init__(self) -> None:
        self.code: str | None = None

    async def send(self, message: OutboundMessage) -> MessageReceipt:
        self.code = message.params.get("code")
        return MessageReceipt(provider=self.name, message_id="-")


def _code_deps(request: Request) -> tuple[password_auth_service.Deps, _CodeCatcher | None]:
    settings = request.app.state.settings
    if not (settings.is_dev and settings.skip_email_codes):
        return _password_deps(request), None
    catcher = _CodeCatcher()
    deps = password_auth_service.Deps(messaging=catcher, limiter=request.app.state.rate_limiter)
    return deps, catcher


def _code_flow(flow_id: uuid.UUID, catcher: _CodeCatcher | None) -> CodeFlowOut:
    return CodeFlowOut(flow_id=flow_id, code=catcher.code if catcher else None)


def _weak_password() -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Weak password")


@router.post(
    "/password/register",
    response_model=CodeFlowOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=AUTH_LIMIT,
)
async def password_register(request: Request, body: PasswordSignUpRequest, db: DB) -> CodeFlowOut:
    form = password_auth_service.SignUpForm(
        email=body.email,
        password=body.password,
        display_name=body.display_name.strip(),
        locale=body.locale,
    )
    deps, catcher = _code_deps(request)
    try:
        flow_id = await password_auth_service.start_signup(db, deps, form)
    except password_auth_service.WeakPasswordError as exc:
        raise _weak_password() from exc
    return _code_flow(flow_id, catcher)


@router.post("/password/register/verify", response_model=TokenOut, dependencies=AUTH_LIMIT)
async def password_register_verify(
    request: Request, response: Response, body: CodeVerifyRequest, db: DB
) -> TokenOut:
    try:
        user = await password_auth_service.finish_signup(db, body.flow_id, body.code)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return await _signed_in(db, request, response, user)


@router.post("/password/login", response_model=CodeFlowOut, dependencies=AUTH_LIMIT)
async def password_login(request: Request, body: PasswordLoginRequest, db: DB) -> CodeFlowOut:
    deps, catcher = _code_deps(request)
    try:
        flow_id = await password_auth_service.start_login(db, deps, body.email, body.password)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return _code_flow(flow_id, catcher)


@router.post("/password/login/verify", response_model=TokenOut, dependencies=AUTH_LIMIT)
async def password_login_verify(
    request: Request, response: Response, body: CodeVerifyRequest, db: DB
) -> TokenOut:
    try:
        user = await password_auth_service.finish_login(db, body.flow_id, body.code)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return await _signed_in(db, request, response, user)


@router.post(
    "/password/reset",
    response_model=CodeFlowOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=AUTH_LIMIT,
)
async def password_reset(request: Request, body: PasswordResetRequest, db: DB) -> CodeFlowOut:
    flow_id = await password_auth_service.start_reset(
        db, _password_deps(request), body.email, body.locale
    )
    return CodeFlowOut(flow_id=flow_id)


@router.post(
    "/password/reset/verify", status_code=status.HTTP_204_NO_CONTENT, dependencies=AUTH_LIMIT
)
async def password_reset_verify(request: Request, body: PasswordResetVerifyRequest, db: DB) -> None:
    """Yeni şifreyi kaydeder ve kullanıcıyı her cihazdan çıkarır; sonra yeniden giriş yapar."""
    try:
        await password_auth_service.finish_reset(
            db, _password_deps(request), body.flow_id, body.code, body.new_password
        )
    except password_auth_service.WeakPasswordError as exc:
        raise _weak_password() from exc
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc


# --- adım-yukarı doğrulama (§11.2) ------------------------------------------------
# Hassas işlemden önce (ses/yüz kaydı, rıza değişikliği, Miras anahtarı...) kullanıcı bu
# oturumda kimliğini yeniden doğrular. Başarılı olunca oturuma bir zaman damgası yazılır;
# ``require_step_up`` bağımlılığı o damganın taze olmasını ister.


async def _step_up_status(request: Request, user: User, db: AsyncSession) -> StepUpStatusOut:
    session = await current_auth_session(request, db)
    has_passkey = await db.scalar(select(Passkey.id).where(Passkey.user_id == user.id).limit(1))
    methods: list[Literal["passkey", "password"]] = []
    if has_passkey is not None:
        methods.append("passkey")
    if user.email is not None and user.password_hash is not None:
        methods.append("password")
    return StepUpStatusOut(
        valid_until=step_up_valid_until(session, request.app.state.settings.step_up_ttl_s),
        methods=methods,
    )


async def _mark_stepped_up(request: Request, user: User, db: AsyncSession) -> StepUpStatusOut:
    session = await current_auth_session(request, db)
    session.step_up_at = utcnow()
    await db.commit()
    return await _step_up_status(request, user, db)


@router.get("/step-up", response_model=StepUpStatusOut, dependencies=DEFAULT_LIMIT)
async def step_up_status(request: Request, user: CurrentUser, db: DB) -> StepUpStatusOut:
    return await _step_up_status(request, user, db)


@router.post("/step-up/passkey/options", response_model=PasskeyOptionsOut, dependencies=AUTH_LIMIT)
async def step_up_passkey_options(request: Request, user: CurrentUser, db: DB) -> PasskeyOptionsOut:
    try:
        ceremony = await auth_service.begin_step_up(db, request.app.state.settings, user)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return PasskeyOptionsOut(flow_id=ceremony.flow_id, options=ceremony.options)


@router.post("/step-up/passkey/verify", response_model=StepUpStatusOut, dependencies=AUTH_LIMIT)
async def step_up_passkey_verify(
    request: Request, body: PasskeyVerifyRequest, user: CurrentUser, db: DB
) -> StepUpStatusOut:
    try:
        await auth_service.finish_step_up(
            db, request.app.state.settings, user, body.flow_id, body.credential
        )
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return await _mark_stepped_up(request, user, db)


@router.post("/step-up/password", response_model=CodeFlowOut, dependencies=AUTH_LIMIT)
async def step_up_password(
    request: Request, body: StepUpPasswordRequest, user: CurrentUser, db: DB
) -> CodeFlowOut:
    deps, catcher = _code_deps(request)
    try:
        flow_id = await password_auth_service.start_step_up(db, deps, user, body.password)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return _code_flow(flow_id, catcher)


@router.post("/step-up/password/verify", response_model=StepUpStatusOut, dependencies=AUTH_LIMIT)
async def step_up_password_verify(
    request: Request, body: CodeVerifyRequest, user: CurrentUser, db: DB
) -> StepUpStatusOut:
    try:
        await password_auth_service.finish_step_up(db, user, body.flow_id, body.code)
    except auth_service.AuthFailedError as exc:
        raise _auth_failed() from exc
    return await _mark_stepped_up(request, user, db)
