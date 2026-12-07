"""Planlar, dakika bakiyesi, paketler, admin muafiyeti, sağlayıcı bütçe kilidi, mesaj sınırı
(ADR 0013)."""

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.billing.catalog import PlanCatalogError, load_plan_catalog
from app.database import utcnow
from app.models.billing import MinutePack, Subscription, UsageCharge
from app.models.call import CallSession
from app.models.user import User
from tests.conftest import build_app, login, make_settings

REPO = Path(__file__).resolve().parents[2]
LK = {
    "livekit_url": "ws://localhost:7880",
    "livekit_api_key": "devkey",
    "livekit_api_secret": "secret-secret-secret-secret-secret",
}


async def _app(tmp_path: Path, **overrides: Any) -> FastAPI:
    return await build_app(make_settings(tmp_path, **LK, **overrides))


@pytest.fixture
async def bapp(tmp_path: Path) -> Any:
    app = await _app(tmp_path)
    yield app
    await app.state.engine.dispose()


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app: FastAPI, handle: str = "taha") -> User:
    async with app.state.session_factory() as db:
        user: User = (await db.execute(select(User).where(User.handle == handle))).scalar_one()
        return user


async def _subscribe(app: FastAPI, plan: str, handle: str = "taha", **fields: Any) -> None:
    user = await _user(app, handle)
    now = utcnow()
    async with app.state.session_factory() as db:
        db.add(
            Subscription(
                user_id=user.id,
                plan_key=plan,
                status=fields.get("status", "active"),
                provider="mock",
                current_period_start=fields.get("start", now - timedelta(days=1)),
                current_period_end=fields.get("end", now + timedelta(days=29)),
            )
        )
        await db.commit()


async def _add_pack(app: FastAPI, minutes: int, *, kind: str = "video", days: int = 365) -> None:
    user = await _user(app)
    now = utcnow()
    async with app.state.session_factory() as db:
        db.add(
            MinutePack(
                user_id=user.id,
                pack_key="video_30",
                kind=kind,
                seconds_total=minutes * 60,
                purchased_at=now - timedelta(hours=1),
                expires_at=now + timedelta(days=days),
            )
        )
        await db.commit()


async def _start(client: httpx.AsyncClient, headers: dict[str, str], **body: Any) -> Any:
    r = await client.post("/voice/calls", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _finish(app: FastAPI, call_id: str, seconds: int) -> None:
    """Görüşme ``seconds`` saniye sürüp bitmiş gibi yap."""
    async with app.state.session_factory() as db:
        call = await db.get(CallSession, uuid.UUID(call_id))
        assert call is not None
        call.started_at = utcnow() - timedelta(seconds=seconds + 5)
        call.ended_at = call.started_at + timedelta(seconds=seconds)
        call.status = "ended"
        await db.commit()


async def _charges(app: FastAPI) -> list[tuple[str, int]]:
    async with app.state.session_factory() as db:
        rows = await db.execute(
            select(UsageCharge.source, UsageCharge.seconds).order_by(UsageCharge.created_at)
        )
        return [(source, seconds) for source, seconds in rows.all()]


# --- katalog ------------------------------------------------------------------------


def test_real_plans_config_loads() -> None:
    catalog = load_plan_catalog(REPO / "config" / "plans.yaml")
    assert catalog.plans["free"].prices == {}
    # Demo dönemi: ücretsiz planda görüşme sınırsız (2026-12-07); lansmanda gerçek kota gelecek.
    assert catalog.plans["free"].video_minutes >= 0
    assert all(p.prices for key, p in catalog.plans.items() if key != "free")


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("plans: {plus: {prices: {TRY: 100}}}", "free"),
        ("plans: {free: {prices: {TRY: 100}}}", "free plan cannot"),
        ("plans: {free: {}, plus: {prices: {EUR: 100}}}", "unsupported currency"),
        ("plans: {free: {video_minutes: -1}}", "video_minutes"),
        ("plans: {free: {}}\npacks: {p: {kind: video, minutes: 5, valid_days: 1}}", "prices"),
        ("plans: {free: {}}\npacks: {p: {kind: text, minutes: 5, valid_days: 1}}", "kind"),
    ],
)
def test_invalid_plans_config_is_rejected(tmp_path: Path, text: str, error: str) -> None:
    path = tmp_path / "plans.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PlanCatalogError, match=error):
        load_plan_catalog(path)


# --- uç noktalar ----------------------------------------------------------------------


async def test_billing_endpoints_require_login(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        assert (await client.get("/billing/plans")).status_code == 401
        assert (await client.get("/billing/me")).status_code == 401


async def test_plans_and_default_free_summary(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        plans = (await client.get("/billing/plans", headers=headers)).json()
        assert {p["key"] for p in plans["plans"]} == {"free", "tiny", "plus"}
        assert plans["packs"][0]["key"] == "video_30"

        me = (await client.get("/billing/me", headers=headers)).json()
        assert me["plan_key"] == "free"
        assert me["status"] is None
        assert me["unlimited"] is False
        assert me["video"]["remaining_s"] == 30 * 60
        assert me["packs"] == []


async def test_expired_subscription_falls_back_to_free(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        now = utcnow()
        await _subscribe(bapp, "plus", start=now - timedelta(days=40), end=now - timedelta(days=10))
        me = (await client.get("/billing/me", headers=headers)).json()
        assert me["plan_key"] == "free"


# --- görüşme dakikaları -----------------------------------------------------------------


async def test_video_call_limited_by_plan_then_blocked(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        await _subscribe(bapp, "tiny")  # ayda 1 dk görüntülü, 1 dk sesli

        first = await _start(client, headers, mode="video")
        assert first["max_duration_s"] == 60
        await _finish(bapp, first["call_id"], 60)

        r = await client.post("/voice/calls", headers=headers, json={"mode": "video"})
        assert r.status_code == 402
        assert r.json() == {"detail": "minutes_exhausted"}
        assert await _charges(bapp) == [("plan", 60)]

        # Sesli görüşmenin dakikası ayrı.
        voice = await _start(client, headers)
        assert voice["max_duration_s"] == 60

        me = (await client.get("/billing/me", headers=headers)).json()
        assert me["plan_key"] == "tiny"
        assert me["status"] == "active"
        assert me["video"]["remaining_s"] == 0


async def test_plan_used_first_then_pack(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        await _subscribe(bapp, "tiny")
        await _add_pack(bapp, 30)

        call = await _start(client, headers, mode="video")
        # 60 sn plan + 1800 sn paket; tek görüşme yine en fazla 600 sn.
        assert call["max_duration_s"] == 600
        await _finish(bapp, call["call_id"], 90)

        me = (await client.get("/billing/me", headers=headers)).json()
        assert await _charges(bapp) == [("plan", 60), ("pack", 30)]
        assert me["video"]["plan_used_s"] == 60
        assert me["video"]["packs_remaining_s"] == 1800 - 30
        assert me["packs"][0]["remaining_s"] == 1800 - 30

        # Bakiye ikinci kez sorulunca aynı görüşme tekrar düşülmez.
        await client.get("/billing/me", headers=headers)
        assert len(await _charges(bapp)) == 2


async def test_expired_pack_is_not_used(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        await _subscribe(bapp, "tiny")
        await _add_pack(bapp, 30, days=-1)
        first = await _start(client, headers, mode="video")
        assert first["max_duration_s"] == 60


async def test_remaining_balance_caps_call_length(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)  # ücretsiz test planı: 30 dk görüntülü
        # Tek görüşme en fazla 600 sn sayılır; 600 + 600 + 480 = 1680 sn harcandı.
        for seconds in (600, 600, 480):
            call = await _start(client, headers, mode="video")
            await _finish(bapp, call["call_id"], seconds)
        second = await _start(client, headers, mode="video")
        assert second["max_duration_s"] == 120


async def test_replaced_call_is_charged(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        await _subscribe(bapp, "tiny")
        await _add_pack(bapp, 30)
        first = await _start(client, headers, mode="video")
        # Görüşme sürüyor (sekme açık kaldı) ve yeni görüşme başlatılıyor.
        async with bapp.state.session_factory() as db:
            call = await db.get(CallSession, uuid.UUID(first["call_id"]))
            assert call is not None
            call.started_at = utcnow() - timedelta(seconds=100)
            call.status = "active"
            await db.commit()
        await _start(client, headers, mode="video")
        charges = await _charges(bapp)
        assert charges[0] == ("plan", 60)
        assert charges[1][0] == "pack" and 40 <= charges[1][1] <= 42


async def test_admin_is_unlimited_and_metered(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        await _subscribe(bapp, "tiny")
        async with bapp.state.session_factory() as db:
            user = (await db.execute(select(User).where(User.handle == "taha"))).scalar_one()
            user.role = "admin"
            await db.commit()
        for _ in range(3):
            call = await _start(client, headers, mode="video")
            assert call["max_duration_s"] == 600
            await _finish(bapp, call["call_id"], 600)
        await client.get("/billing/me", headers=headers)
        assert await _charges(bapp) == [("admin", 600)] * 3
        me = (await client.get("/billing/me", headers=headers)).json()
        assert me["unlimited"] is True


async def test_provider_budget_lock_applies_to_everyone(tmp_path: Path) -> None:
    app = await _app(tmp_path, video_total_budget_s=100)
    try:
        async with _client(app) as client:
            alice = await login(client, "alice")
            bob = await login(client, "bob")
            first = await _start(client, alice, mode="video")
            assert first["max_duration_s"] == 100
            await _finish(app, first["call_id"], 80)

            r = await client.post("/voice/calls", headers=bob, json={"mode": "video"})
            assert r.status_code == 503
            assert r.json() == {"detail": "video_unavailable"}

            # Admin de bu kilide takılır: para sağlayıcıya gidiyor.
            async with app.state.session_factory() as db:
                user = (await db.execute(select(User).where(User.handle == "bob"))).scalar_one()
                user.role = "admin"
                await db.commit()
            r = await client.post("/voice/calls", headers=bob, json={"mode": "video"})
            assert r.status_code == 503
            # Sesli görüşme avatar bütçesine takılmaz.
            assert (await client.post("/voice/calls", headers=bob, json={})).status_code == 201
    finally:
        await app.state.engine.dispose()


async def test_users_do_not_share_balances(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        alice = await login(client, "alice")
        bob = await login(client, "bob")
        await _subscribe(bapp, "tiny", handle="alice")
        call = await _start(client, alice, mode="video")
        await _finish(bapp, call["call_id"], 60)
        assert (
            await client.post("/voice/calls", headers=alice, json={"mode": "video"})
        ).status_code == 402
        assert (await _start(client, bob, mode="video"))["max_duration_s"] == 600
        me = (await client.get("/billing/me", headers=bob)).json()
        assert me["video"]["plan_used_s"] == 0


# --- mesaj sınırı --------------------------------------------------------------------------


async def test_daily_message_limit(bapp: FastAPI) -> None:
    async with _client(bapp) as client:
        headers = await login(client)
        await _subscribe(bapp, "tiny")  # günde 2 mesaj
        conv = (await client.post("/chat/conversations", headers=headers, json={})).json()

        async def send(i: int) -> httpx.Response:
            return await client.post(
                f"/chat/conversations/{conv['id']}/messages",
                json={"content": f"merhaba {i}", "idempotency_key": f"limit-key-{i}"},
                headers=headers,
            )

        for i in range(2):
            assert (await send(i)).status_code == 200
        r = await send(2)
        assert r.status_code == 402
        assert r.json() == {"detail": "chat_limit_reached"}
        me = (await client.get("/billing/me", headers=headers)).json()
        assert me["messages_today"] == 2
        assert me["chat_messages_per_day"] == 2
