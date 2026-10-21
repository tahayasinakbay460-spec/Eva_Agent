"""Oturum güvenliği (ADR 0012, tehdit modeli §1): httpOnly çerezler, CSRF başlığı, kısa ömürlü
erişim token'ı, dönen yenileme token'ı ve yeniden kullanım tespiti, cihazlarım, yeni cihaz
bildirimi, oturuma göre istek sınırı."""

from datetime import timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import select, update

from app.database import utcnow
from app.models.session import AuthSession
from app.models.user import User
from app.providers.mock import MockMessagingProvider
from tests.conftest import build_app, login, make_settings

CSRF = {"X-EVA-CSRF": "1"}
DEV = {"handle": "taha", "display_name": "Taha"}


def _browser(app: FastAPI) -> httpx.AsyncClient:
    """Çerezleri saklayan, Authorization başlığı göndermeyen bir "tarayıcı"."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _set_cookie_headers(r: httpx.Response) -> dict[str, str]:
    out = {}
    for raw in r.headers.get_list("set-cookie"):
        name = raw.split("=", 1)[0]
        out[name] = raw.lower()
    return out


async def _expire_access(app: FastAPI) -> None:
    async with app.state.session_factory() as db:
        await db.execute(
            update(AuthSession).values(access_expires_at=utcnow() - timedelta(seconds=1))
        )
        await db.commit()


async def test_login_sets_httponly_strict_cookies(app: FastAPI) -> None:
    async with _browser(app) as b:
        r = await b.post("/auth/dev-login", json=DEV)
    assert r.status_code == 200
    cookies = _set_cookie_headers(r)
    for name in ("eva_at", "eva_rt", "eva_device"):
        assert "httponly" in cookies[name], name
        assert "samesite=strict" in cookies[name], name
    assert "path=/auth/refresh" in cookies["eva_rt"], "refresh token only travels to /refresh"


async def test_cookie_auth_needs_csrf_header_for_writes(app: FastAPI) -> None:
    async with _browser(app) as b:
        await b.post("/auth/dev-login", json=DEV)
        assert (await b.get("/auth/me")).status_code == 200, "reads work with the cookie"
        r = await b.post("/chat/conversations", json={})
        assert r.status_code == 403 and r.json()["detail"] == "csrf_header_missing"
        assert (await b.post("/chat/conversations", json={}, headers=CSRF)).status_code == 201


async def test_bearer_clients_do_not_need_csrf_header(client: httpx.AsyncClient) -> None:
    headers = await login(client)
    client.cookies.clear()
    assert (await client.post("/chat/conversations", json={}, headers=headers)).status_code == 201


async def test_access_token_expires_and_refresh_rotates(app: FastAPI) -> None:
    async with _browser(app) as b:
        await b.post("/auth/dev-login", json=DEV)
        old_refresh = b.cookies.get("eva_rt", path="/auth/refresh")
        await _expire_access(app)
        assert (await b.get("/auth/me")).status_code == 401

        assert (await b.post("/auth/refresh")).status_code == 403, "refresh needs CSRF header"
        r = await b.post("/auth/refresh", headers=CSRF)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["user"]["display_name"] == "Taha"
        assert body["access_token"] is None and body["refresh_token"] is None, (
            "web refresh never exposes tokens to page scripts"
        )
        assert b.cookies.get("eva_rt", path="/auth/refresh") != old_refresh
        assert (await b.get("/auth/me")).status_code == 200


async def test_reused_refresh_token_revokes_the_session(app: FastAPI) -> None:
    async with _browser(app) as b:
        await b.post("/auth/dev-login", json=DEV)
        stolen = b.cookies.get("eva_rt", path="/auth/refresh")
        assert (await b.post("/auth/refresh", headers=CSRF)).status_code == 200
        # Yarış payını geçmiş gibi yap: eski token artık "çalıntı" sayılmalı.
        async with app.state.session_factory() as db:
            await db.execute(
                update(AuthSession).values(refreshed_at=utcnow() - timedelta(minutes=5))
            )
            await db.commit()
        r = await b.post("/auth/refresh", json={"refresh_token": stolen})
        assert r.status_code == 401
        assert (await b.get("/auth/me")).status_code == 401, "legit user is signed out too"
        async with app.state.session_factory() as db:
            session = (await db.execute(select(AuthSession))).scalar_one()
            assert session.revoked_at is not None


async def test_two_tabs_refreshing_at_once_is_not_theft(app: FastAPI) -> None:
    async with _browser(app) as b:
        await b.post("/auth/dev-login", json=DEV)
        first = b.cookies.get("eva_rt", path="/auth/refresh")
        assert (await b.post("/auth/refresh", headers=CSRF)).status_code == 200
        r = await b.post("/auth/refresh", json={"refresh_token": first})
        assert r.status_code == 409, "the other tab just retries with the new cookie"
        assert (await b.get("/auth/me")).status_code == 200


async def test_mobile_refresh_returns_tokens_in_body(client: httpx.AsyncClient) -> None:
    r = await client.post("/auth/dev-login", json=DEV)
    client.cookies.clear()
    refresh = r.json()["refresh_token"]
    r = await client.post("/auth/refresh", json={"refresh_token": refresh})
    assert r.status_code == 200
    body = r.json()
    assert body["access_token"] and body["refresh_token"] and body["refresh_token"] != refresh
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    assert (await client.get("/auth/me", headers=headers)).status_code == 200


async def test_logout_clears_cookies_and_revokes(app: FastAPI) -> None:
    async with _browser(app) as b:
        await b.post("/auth/dev-login", json=DEV)
        r = await b.post("/auth/logout", headers=CSRF)
        assert r.status_code == 204
        cleared = _set_cookie_headers(r)
        assert "max-age=0" in cleared["eva_at"] and "max-age=0" in cleared["eva_rt"]
        assert (await b.get("/auth/me")).status_code == 401
        assert (await b.post("/auth/refresh", headers=CSRF)).status_code == 401


async def test_sessions_list_and_remote_sign_out(app: FastAPI) -> None:
    async with _browser(app) as phone, _browser(app) as laptop:
        await phone.post("/auth/dev-login", json=DEV, headers={"User-Agent": UA_ANDROID})
        await laptop.post("/auth/dev-login", json=DEV, headers={"User-Agent": UA_WINDOWS})
        sessions = (await laptop.get("/auth/sessions")).json()
        assert len(sessions) == 2
        current = next(s for s in sessions if s["current"])
        other = next(s for s in sessions if not s["current"])
        assert current["device_label"] == "Chrome · Windows"
        assert other["device_label"] == "Chrome · Android"

        r = await laptop.delete(f"/auth/sessions/{other['id']}", headers=CSRF)
        assert r.status_code == 204
        assert (await phone.get("/auth/me")).status_code == 401
        assert (await laptop.get("/auth/me")).status_code == 200


async def test_revoke_others_keeps_this_device(app: FastAPI) -> None:
    async with _browser(app) as a, _browser(app) as b2:
        await a.post("/auth/dev-login", json=DEV)
        await b2.post("/auth/dev-login", json=DEV)
        assert (await a.post("/auth/sessions/revoke-others", headers=CSRF)).status_code == 204
        assert (await a.get("/auth/me")).status_code == 200
        assert (await b2.get("/auth/me")).status_code == 401


async def test_cannot_sign_out_someone_elses_session(app: FastAPI) -> None:
    async with _browser(app) as mine, _browser(app) as theirs:
        await mine.post("/auth/dev-login", json=DEV)
        await theirs.post("/auth/dev-login", json={"handle": "ayse", "display_name": "Ayşe"})
        their_id = (await theirs.get("/auth/sessions")).json()[0]["id"]
        r = await mine.delete(f"/auth/sessions/{their_id}", headers=CSRF)
        assert r.status_code == 404
        assert (await theirs.get("/auth/me")).status_code == 200


async def test_new_device_sign_in_sends_notice(app: FastAPI) -> None:
    outbox = app.state.registry.messaging()
    assert isinstance(outbox, MockMessagingProvider)
    async with _browser(app) as laptop:
        await laptop.post("/auth/dev-login", json=DEV)
        async with app.state.session_factory() as db:
            user = (await db.execute(select(User).where(User.handle == "taha"))).scalar_one()
            user.email = "taha@ornek.com"
            await db.commit()
        await laptop.post("/auth/dev-login", json=DEV)
        assert not _notices(outbox), "same device again: no notice"
        async with _browser(app) as phone:
            await phone.post("/auth/dev-login", json=DEV, headers={"User-Agent": UA_ANDROID})
    notices = _notices(outbox)
    assert len(notices) == 1
    assert notices[0].to == "taha@ornek.com"
    assert notices[0].params["device"] == "Chrome · Android"


async def test_rate_limit_is_per_session_not_per_ip(tmp_path: Path) -> None:
    app = await build_app(make_settings(tmp_path, rate_limit_default_per_minute=3))
    try:
        async with _browser(app) as c:
            a = await login(c, "kisi_a")
            b = await login(c, "kisi_b")
            c.cookies.clear()
            for _ in range(3):
                assert (await c.get("/auth/me", headers=a)).status_code == 200
            assert (await c.get("/auth/me", headers=a)).status_code == 429
            assert (await c.get("/auth/me", headers=b)).status_code == 200, "same IP, own quota"
    finally:
        await app.state.engine.dispose()


def _notices(outbox: MockMessagingProvider) -> list:  # type: ignore[type-arg]
    return [m for m in outbox.outbox if m.template == "new_device_login"]


UA_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/141.0 Safari/537.36"
)
UA_ANDROID = (
    "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/141.0 Mobile Safari/537.36"
)


def test_production_guard_lists_every_unsafe_setting(tmp_path: Path) -> None:
    from app.main import production_problems
    from app.providers.registry import build_registry

    settings = make_settings(tmp_path, env="prod", messaging_provider_override=None)
    problems = production_problems(settings, build_registry(settings))
    text = "; ".join(problems)
    assert "real messaging provider" in text
    assert "llm must not be mock" in text
    assert "stt.realtime must not be mock" in text
    assert "EVA_WEBAUTHN_RP_ID" in text
    assert "http://localhost:3000" in text
