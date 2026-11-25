"""Google ile giriş ve misafir girişi (ADR 0016): doğru yol, saldırı yolları ve sınırlar.

Google'a ağdan gidilmez: doğrulayıcı sahtesiyle değiştirilir. Gerçek doğrulayıcının kendi
mantığı (``iss`` kontrolü, e-postanın sahibi kim) ayrı, saf fonksiyon testleriyle sınanır.
"""

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.models.user import User
from app.services.auth_service import AuthFailedError
from app.services.social_auth_service import GoogleIdentity, identity_from_claims
from tests.conftest import build_app, login, make_settings
from tests.test_voice import LK

DECLARED = {"age_confirmed": True, "ai_disclosure_accepted": True}


class FakeGoogle:
    """Token metni -> kimlik. Bilinmeyen token reddedilir (sahte / süresi geçmiş token gibi)."""

    def __init__(self) -> None:
        self.identities: dict[str, GoogleIdentity] = {}

    def add(self, token: str, sub: str, email: str | None, *, authoritative: bool = True) -> str:
        self.identities[token] = GoogleIdentity(
            sub=sub, email=email, email_authoritative=authoritative, name="Ayşe"
        )
        return token

    async def verify(self, credential: str) -> GoogleIdentity:
        if credential not in self.identities:
            raise AuthFailedError("invalid")
        return self.identities[credential]


@pytest.fixture
def google(app: FastAPI) -> FakeGoogle:
    fake = FakeGoogle()
    app.state.google_verifier = fake
    return fake


async def _google(client: httpx.AsyncClient, token: str, **extra: Any) -> httpx.Response:
    return await client.post("/auth/google", json={"credential": token, **extra})


# --- Google -----------------------------------------------------------------------


async def test_google_is_off_until_a_client_id_is_configured(client: httpx.AsyncClient) -> None:
    assert (await client.get("/auth/providers")).json() == {
        "google_client_id": None,
        "apple": False,
        "phone": False,
    }
    r = await _google(client, "x" * 40, **DECLARED)
    assert r.status_code == 404


async def test_first_google_sign_in_needs_the_declarations(
    client: httpx.AsyncClient, google: FakeGoogle
) -> None:
    token = google.add("t" * 40, "sub-1", "ayse@gmail.com")
    r = await _google(client, token)
    assert r.status_code == 422 and r.json()["detail"] == "declarations_required"

    r = await _google(client, token, **DECLARED)
    assert r.status_code == 200, r.text
    user = r.json()["user"]
    assert user["display_name"] == "Ayşe" and user["email"] == "ayse@gmail.com"
    assert user["is_guest"] is False
    assert "eva_at" in r.cookies, "web oturumu çerezle açılır (ADR 0012)"


async def test_returning_google_user_gets_the_same_account(
    client: httpx.AsyncClient, google: FakeGoogle
) -> None:
    first = await _google(client, google.add("a" * 40, "sub-1", "ayse@gmail.com"), **DECLARED)
    # Sonraki girişte token farklıdır ama sub aynıdır; beyan istenmez.
    again = await _google(client, google.add("b" * 40, "sub-1", "ayse@gmail.com"))
    assert again.status_code == 200
    assert again.json()["user"]["id"] == first.json()["user"]["id"]


async def test_invalid_google_token_is_rejected_without_details(
    client: httpx.AsyncClient, google: FakeGoogle
) -> None:
    r = await _google(client, "forged-token-forged-token-forged", **DECLARED)
    assert r.status_code == 400 and r.json()["detail"] == "Verification failed"


async def test_google_links_to_existing_account_only_when_google_owns_the_email(
    app: FastAPI, client: httpx.AsyncClient, google: FakeGoogle
) -> None:
    async with app.state.session_factory() as db:
        db.add(User(handle="victim", display_name="Kurban", email="kurban@sirket.com"))
        db.add(User(handle="gmailer", display_name="Ali", email="ali@gmail.com"))
        await db.commit()

    # Saldırgan, başkasının iş e-postasıyla bir Google hesabı açmış: Google o adresin sahibi
    # sayılmaz, hesaba girilemez.
    attacker = google.add("c" * 40, "sub-attacker", "kurban@sirket.com", authoritative=False)
    r = await _google(client, attacker, **DECLARED)
    assert r.status_code == 409 and r.json()["detail"] == "email_in_use"

    # Gmail adresinin sahibi Google'dır: mevcut hesaba bağlanır, yeni hesap açılmaz.
    owner = google.add("d" * 40, "sub-ali", "ali@gmail.com")
    r = await _google(client, owner)
    assert r.status_code == 200 and r.json()["user"]["display_name"] == "Ali"


async def test_account_bound_to_one_google_account_cannot_be_taken_by_another(
    app: FastAPI, client: httpx.AsyncClient, google: FakeGoogle
) -> None:
    await _google(client, google.add("e" * 40, "sub-1", "ayse@gmail.com"), **DECLARED)
    other = google.add("f" * 40, "sub-2", "ayse@gmail.com")
    r = await _google(client, other, **DECLARED)
    assert r.status_code == 409


def test_claims_from_another_issuer_are_rejected() -> None:
    claims = {"iss": "https://evil.example.com", "sub": "1", "email": "a@gmail.com"}
    with pytest.raises(AuthFailedError):
        identity_from_claims(claims)


def test_email_ownership_follows_googles_rule() -> None:
    base = {"iss": "accounts.google.com", "sub": "1", "email_verified": True}
    assert identity_from_claims({**base, "email": "A@Gmail.com"}).email_authoritative
    assert identity_from_claims(
        {**base, "email": "a@firma.com", "hd": "firma.com"}
    ).email_authoritative
    assert not identity_from_claims({**base, "email": "a@firma.com"}).email_authoritative
    unverified = {**base, "email_verified": False, "email": "a@gmail.com"}
    assert not identity_from_claims(unverified).email_authoritative


# --- misafir ----------------------------------------------------------------------


async def test_guest_needs_declarations_and_can_chat(client: httpx.AsyncClient) -> None:
    r = await client.post("/auth/guest", json={})
    assert r.status_code == 422

    r = await client.post("/auth/guest", json=DECLARED)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["is_guest"] is True
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    conv = await client.post("/chat/conversations", json={}, headers=headers)
    assert conv.status_code == 201


async def test_guest_signups_are_limited_per_ip(client: httpx.AsyncClient, app: FastAPI) -> None:
    limit = app.state.settings.guest_signups_per_hour
    for _ in range(limit):
        assert (await client.post("/auth/guest", json=DECLARED)).status_code == 200
    assert (await client.post("/auth/guest", json=DECLARED)).status_code == 429


async def test_guest_cannot_start_a_video_call(tmp_path: Path) -> None:
    app = await build_app(make_settings(tmp_path, **LK))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/auth/guest", json=DECLARED)
        guest = {"Authorization": f"Bearer {r.json()['access_token']}"}
        video = await client.post("/voice/calls", json={"mode": "video"}, headers=guest)
        assert video.status_code == 403 and video.json()["detail"] == "sign_in_required"

        member = await login(client, "uye")
        ok = await client.post("/voice/calls", json={"mode": "video"}, headers=member)
        assert ok.status_code != 403, "giriş yapmış kullanıcı engellenmez"
    async with app.state.session_factory() as db:
        guests = (await db.execute(select(User).where(User.is_guest.is_(True)))).scalars().all()
        assert len(guests) == 1
    await app.state.engine.dispose()
