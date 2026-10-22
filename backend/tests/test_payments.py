"""Satın alma: ödeme sayfası, imzalı sağlayıcı olayları, abonelik yaşam döngüsü, iade, iptal
(ADR 0013). Sahte ödeme sağlayıcısıyla; gerçek para yok."""

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.database import utcnow
from app.main import production_problems
from app.models.billing import MinutePack, Payment, Subscription
from app.models.biometric import AuditLog
from app.providers.mock_payment import MockPaymentProvider
from app.providers.registry import build_registry
from tests.conftest import build_app, login, make_settings


@pytest.fixture
async def papp(tmp_path: Path) -> Any:
    app = await build_app(make_settings(tmp_path))
    yield app
    await app.state.engine.dispose()


@pytest.fixture
async def pclient(papp: FastAPI) -> Any:
    transport = httpx.ASGITransport(app=papp)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _provider(app: FastAPI) -> MockPaymentProvider:
    provider = app.state.registry.payment()
    assert isinstance(provider, MockPaymentProvider)
    return provider


async def _checkout(
    client: httpx.AsyncClient, headers: dict[str, str], kind: str, key: str, currency: str = "TRY"
) -> Any:
    r = await client.post(
        "/billing/checkout",
        headers=headers,
        json={"item_kind": kind, "item_key": key, "currency": currency},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _pay(client: httpx.AsyncClient, headers: dict[str, str], payment_id: str) -> None:
    r = await client.post("/billing/mock/pay", headers=headers, json={"payment_id": payment_id})
    assert r.status_code == 204, r.text


async def _webhook(
    client: httpx.AsyncClient, headers: dict[str, str], body: bytes
) -> httpx.Response:
    return await client.post("/billing/webhooks/mock", headers=headers, content=body)


async def _count(app: FastAPI, model: Any) -> int:
    async with app.state.session_factory() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


async def _subscription(app: FastAPI) -> Subscription:
    async with app.state.session_factory() as db:
        sub: Subscription = (await db.execute(select(Subscription))).scalar_one()
        return sub


# --- paket ---------------------------------------------------------------------------


async def test_pack_is_granted_only_after_signed_payment(
    papp: FastAPI, pclient: httpx.AsyncClient
) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "pack", "video_30")
    assert checkout["url"] == f"http://localhost:3000/odeme/deneme?ref={checkout['payment_id']}"

    payment = (
        await pclient.get(f"/billing/payments/{checkout['payment_id']}", headers=headers)
    ).json()
    assert payment == {
        "id": checkout["payment_id"],
        "item_kind": "pack",
        "item_key": "video_30",
        "amount_minor": 24900,
        "currency": "TRY",
        "status": "pending",
    }
    # Ödeme sayfası açıldı ama ödenmedi: paket yok.
    assert await _count(papp, MinutePack) == 0

    await _pay(pclient, headers, checkout["payment_id"])
    me = (await pclient.get("/billing/me", headers=headers)).json()
    assert me["packs"][0]["remaining_s"] == 30 * 60
    status = (
        await pclient.get(f"/billing/payments/{checkout['payment_id']}", headers=headers)
    ).json()
    assert status["status"] == "paid"

    # Sağlayıcı aynı ödemeyi tekrar bildirse de ikinci paket açılmaz.
    await _pay(pclient, headers, checkout["payment_id"])
    assert await _count(papp, MinutePack) == 1
    async with papp.state.session_factory() as db:
        actions = (await db.execute(select(AuditLog.action))).scalars().all()
        assert actions.count("billing.payment_paid") == 1


async def test_replayed_webhook_is_idempotent(papp: FastAPI, pclient: httpx.AsyncClient) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "pack", "video_30")
    hook_headers, body = _provider(papp).pay(
        checkout["payment_id"], amount_minor=24900, currency="TRY", recurring=False
    )
    for _ in range(3):
        assert (await _webhook(pclient, hook_headers, body)).status_code == 204
    assert await _count(papp, MinutePack) == 1


async def test_tampered_or_unsigned_webhook_changes_nothing(
    papp: FastAPI, pclient: httpx.AsyncClient
) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "pack", "video_30")
    hook_headers, body = _provider(papp).pay(
        checkout["payment_id"], amount_minor=24900, currency="TRY", recurring=False
    )
    tampered = body.replace(b"24900", b"24901")
    assert (await _webhook(pclient, hook_headers, tampered)).status_code == 400
    assert (await _webhook(pclient, {}, body)).status_code == 400
    assert (await _webhook(pclient, {"x-mock-signature": "00" * 32}, body)).status_code == 400
    # Başka bir sağlayıcı adına gelen istek: o sağlayıcı kullanılmıyor.
    r = await pclient.post("/billing/webhooks/iyzico", headers=hook_headers, content=body)
    assert r.status_code == 404
    assert await _count(papp, MinutePack) == 0


async def test_amount_mismatch_grants_nothing(papp: FastAPI, pclient: httpx.AsyncClient) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "pack", "video_30")
    hook_headers, body = _provider(papp).pay(
        checkout["payment_id"], amount_minor=100, currency="TRY", recurring=False
    )
    assert (await _webhook(pclient, hook_headers, body)).status_code == 204
    assert await _count(papp, MinutePack) == 0
    async with papp.state.session_factory() as db:
        payment = await db.get(Payment, uuid.UUID(checkout["payment_id"]))
        assert payment is not None and payment.status == "pending"
        actions = (await db.execute(select(AuditLog.action))).scalars().all()
        assert "billing.amount_mismatch" in actions


async def test_unknown_event_and_unknown_reference_are_ignored(
    papp: FastAPI, pclient: httpx.AsyncClient
) -> None:
    provider = _provider(papp)
    for event in (
        {"type": "something.else"},
        {
            "type": "payment.succeeded",
            "reference": str(uuid.uuid4()),
            "payment_id": "x",
            "amount": 1,
            "currency": "TRY",
        },
        {
            "type": "payment.succeeded",
            "reference": "not-a-uuid",
            "payment_id": "x",
            "amount": 1,
            "currency": "TRY",
        },
    ):
        hook_headers, body = provider.signed(event)
        assert (await _webhook(pclient, hook_headers, body)).status_code == 204
    hook_headers, body = provider.signed({"type": "payment.succeeded"})
    assert (await _webhook(pclient, hook_headers, body)).status_code == 400


async def test_refunded_pack_is_closed(papp: FastAPI, pclient: httpx.AsyncClient) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "pack", "video_30")
    await _pay(pclient, headers, checkout["payment_id"])
    async with papp.state.session_factory() as db:
        payment = await db.get(Payment, uuid.UUID(checkout["payment_id"]))
        assert payment is not None and payment.provider_payment_ref
        ref = payment.provider_payment_ref
    hook_headers, body = _provider(papp).signed({"type": "payment.refunded", "payment_id": ref})
    assert (await _webhook(pclient, hook_headers, body)).status_code == 204
    me = (await pclient.get("/billing/me", headers=headers)).json()
    assert me["packs"] == []


# --- abonelik ------------------------------------------------------------------------------


async def test_subscription_lifecycle(papp: FastAPI, pclient: httpx.AsyncClient) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "plan", "plus", "USD")
    await _pay(pclient, headers, checkout["payment_id"])

    me = (await pclient.get("/billing/me", headers=headers)).json()
    assert me["plan_key"] == "plus"
    assert me["status"] == "active"
    assert me["video"]["allowance_s"] == 20 * 60

    # Aboneyken ikinci plan satın alınamaz.
    r = await pclient.post(
        "/billing/checkout",
        headers=headers,
        json={"item_kind": "plan", "item_key": "plus", "currency": "TRY"},
    )
    assert r.status_code == 409
    assert r.json() == {"detail": "already_subscribed"}
    # Ek paket alınabilir.
    await _checkout(pclient, headers, "pack", "video_30")

    provider = _provider(papp)
    sub = await _subscription(papp)
    assert sub.provider_subscription_id
    ref = sub.provider_subscription_id

    # Yenileme dönemi uzatır.
    new_end = sub.current_period_end + timedelta(days=30)
    hook_headers, body = provider.signed(
        {
            "type": "subscription.renewed",
            "subscription_id": ref,
            "period_start": sub.current_period_end.isoformat(),
            "period_end": new_end.isoformat(),
        }
    )
    assert (await _webhook(pclient, hook_headers, body)).status_code == 204
    assert (await _subscription(papp)).current_period_end == new_end

    # Ödeme alınamadı: ücretsiz plana düşer.
    hook_headers, body = provider.signed({"type": "subscription.past_due", "subscription_id": ref})
    await _webhook(pclient, hook_headers, body)
    assert (await pclient.get("/billing/me", headers=headers)).json()["plan_key"] == "free"

    # Ödeme sonradan alındı (yenileme): yine aktif.
    hook_headers, body = provider.signed(
        {
            "type": "subscription.renewed",
            "subscription_id": ref,
            "period_start": utcnow().isoformat(),
            "period_end": (new_end + timedelta(days=1)).isoformat(),
        }
    )
    await _webhook(pclient, hook_headers, body)
    assert (await pclient.get("/billing/me", headers=headers)).json()["plan_key"] == "plus"

    hook_headers, body = provider.signed({"type": "subscription.ended", "subscription_id": ref})
    await _webhook(pclient, hook_headers, body)
    assert (await pclient.get("/billing/me", headers=headers)).json()["plan_key"] == "free"


async def test_cancel_keeps_plan_until_period_end(
    papp: FastAPI, pclient: httpx.AsyncClient
) -> None:
    headers = await login(pclient)
    assert (await pclient.post("/billing/subscription/cancel", headers=headers)).status_code == 404

    checkout = await _checkout(pclient, headers, "plan", "plus")
    await _pay(pclient, headers, checkout["payment_id"])
    assert (await pclient.post("/billing/subscription/cancel", headers=headers)).status_code == 204

    me = (await pclient.get("/billing/me", headers=headers)).json()
    assert me["plan_key"] == "plus"
    assert me["status"] == "canceled"
    sub = await _subscription(papp)
    assert sub.provider_subscription_id in _provider(papp).canceled
    # İkinci iptal: iptal edilecek aktif abonelik yok.
    assert (await pclient.post("/billing/subscription/cancel", headers=headers)).status_code == 404


async def test_refunded_plan_ends_subscription(papp: FastAPI, pclient: httpx.AsyncClient) -> None:
    headers = await login(pclient)
    checkout = await _checkout(pclient, headers, "plan", "plus")
    await _pay(pclient, headers, checkout["payment_id"])
    async with papp.state.session_factory() as db:
        payment = await db.get(Payment, uuid.UUID(checkout["payment_id"]))
        assert payment is not None
        ref = payment.provider_payment_ref
    hook_headers, body = _provider(papp).signed({"type": "payment.refunded", "payment_id": ref})
    await _webhook(pclient, hook_headers, body)
    assert (await pclient.get("/billing/me", headers=headers)).json()["plan_key"] == "free"


# --- doğrulama ve yetki -----------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"item_kind": "plan", "item_key": "free", "currency": "TRY"},
        {"item_kind": "plan", "item_key": "gold", "currency": "TRY"},
        {"item_kind": "pack", "item_key": "video_30", "currency": "USD"},
        {"item_kind": "pack", "item_key": "plus", "currency": "TRY"},
    ],
)
async def test_not_for_sale(pclient: httpx.AsyncClient, body: dict[str, str]) -> None:
    headers = await login(pclient)
    r = await pclient.post("/billing/checkout", headers=headers, json=body)
    assert r.status_code == 404
    assert r.json() == {"detail": "not_for_sale"}


@pytest.mark.parametrize(
    "body",
    [
        {"item_kind": "gift", "item_key": "plus", "currency": "TRY"},
        {"item_kind": "plan", "item_key": "plus", "currency": "EUR"},
        {"item_kind": "plan", "item_key": "../plus", "currency": "TRY"},
    ],
)
async def test_checkout_input_validation(pclient: httpx.AsyncClient, body: dict[str, str]) -> None:
    headers = await login(pclient)
    assert (await pclient.post("/billing/checkout", headers=headers, json=body)).status_code == 422


async def test_requires_login(pclient: httpx.AsyncClient) -> None:
    body = {"item_kind": "pack", "item_key": "video_30", "currency": "TRY"}
    assert (await pclient.post("/billing/checkout", json=body)).status_code == 401
    assert (await pclient.post("/billing/subscription/cancel")).status_code == 401
    assert (await pclient.get(f"/billing/payments/{uuid.uuid4()}")).status_code == 401
    r = await pclient.post("/billing/mock/pay", json={"payment_id": str(uuid.uuid4())})
    assert r.status_code == 401


async def test_users_cannot_see_or_pay_others_payments(
    papp: FastAPI, pclient: httpx.AsyncClient
) -> None:
    alice = await login(pclient, "alice")
    bob = await login(pclient, "bob")
    checkout = await _checkout(pclient, alice, "pack", "video_30")
    r = await pclient.get(f"/billing/payments/{checkout['payment_id']}", headers=bob)
    assert r.status_code == 404
    r = await pclient.post(
        "/billing/mock/pay", headers=bob, json={"payment_id": checkout["payment_id"]}
    )
    assert r.status_code == 404
    assert await _count(papp, MinutePack) == 0


async def test_mock_pay_is_closed_outside_dev(papp: FastAPI, pclient: httpx.AsyncClient) -> None:
    headers = await login(pclient)  # dev-login yalnızca test ortamında; önce giriş
    checkout = await _checkout(pclient, headers, "pack", "video_30")
    papp.state.settings = papp.state.settings.model_copy(update={"env": "staging"})
    r = await pclient.post(
        "/billing/mock/pay", headers=headers, json={"payment_id": checkout["payment_id"]}
    )
    assert r.status_code == 404
    assert await _count(papp, MinutePack) == 0


def test_mock_payment_blocks_production(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    problems = production_problems(settings, build_registry(settings))
    assert "payment.default must not be mock" in problems


def test_mock_event_parsing_rejects_naive_dates() -> None:
    provider = MockPaymentProvider()
    hook_headers, body = provider.signed(
        {
            "type": "subscription.renewed",
            "subscription_id": "s",
            "period_start": "2026-01-01T00:00:00",
            "period_end": "2026-02-01T00:00:00",
        }
    )
    with pytest.raises(Exception, match="malformed"):
        provider.parse_webhook(hook_headers, body)
    assert json.loads(body)["type"] == "subscription.renewed"
