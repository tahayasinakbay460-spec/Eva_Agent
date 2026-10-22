"""Brevo e-posta adaptörü: istek biçimi, hata eşlemesi, anahtar sızmaması (sahte bağlantıyla)."""

import json
from typing import Any

import httpx
import pytest

from app.providers.base import OutboundMessage, ProviderError
from app.providers.brevo import BrevoMessagingProvider

MSG = OutboundMessage(
    channel="email",
    to="alici@example.com",
    template="login_code",
    locale="tr",
    params={"code": "123456"},
)


def _provider(handler: Any) -> BrevoMessagingProvider:
    return BrevoMessagingProvider(
        sender_email="merhaba@eva.example", transport=httpx.MockTransport(handler)
    )


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BREVO_API_KEY", "test-brevo-key")


async def test_sends_rendered_template() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("api-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"messageId": "<abc@relay>"})

    receipt = await _provider(handler).send(MSG)
    assert receipt.provider == "brevo" and receipt.message_id == "<abc@relay>"
    assert seen["url"] == "https://api.brevo.com/v3/smtp/email"
    assert seen["key"] == "test-brevo-key"
    body = seen["body"]
    assert body["sender"] == {"name": "EVA", "email": "merhaba@eva.example"}
    assert body["to"] == [{"email": "alici@example.com"}]
    assert "123456" in body["subject"] and "123456" in body["textContent"]
    assert "htmlContent" not in body and "templateId" not in body
    assert body["tags"] == ["login_code"]


@pytest.mark.parametrize(
    ("status", "retryable"), [(400, False), (401, False), (429, True), (503, True)]
)
async def test_errors_are_mapped(status: int, retryable: bool) -> None:
    provider = _provider(lambda request: httpx.Response(status, json={"message": "x"}))
    with pytest.raises(ProviderError) as info:
        await provider.send(MSG)
    assert info.value.retryable is retryable
    assert "test-brevo-key" not in str(info.value)


async def test_connection_error_is_retryable() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(ProviderError) as info:
        await _provider(boom).send(MSG)
    assert info.value.retryable is True


async def test_unexpected_body() -> None:
    provider = _provider(lambda request: httpx.Response(201, text="ok"))
    with pytest.raises(ProviderError, match="unexpected"):
        await provider.send(MSG)


async def test_missing_key_and_bad_input(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(201, json={"messageId": "x"})

    provider = _provider(handler)
    with pytest.raises(ProviderError):
        await provider.send(
            OutboundMessage(channel="sms", to="+905550000000", template="login_code", locale="tr")
        )
    with pytest.raises(ValueError):
        await provider.send(
            OutboundMessage(channel="email", to="", template="login_code", locale="tr")
        )
    monkeypatch.delenv("BREVO_API_KEY")
    with pytest.raises(ProviderError, match="BREVO_API_KEY"):
        await provider.send(MSG)
    assert called is False
    with pytest.raises(ValueError):
        BrevoMessagingProvider(sender_email="not-an-email")


async def test_production_accepts_brevo_as_real_messaging() -> None:
    from app.main import DEV_ONLY_MESSAGING

    assert "brevo" not in DEV_ONLY_MESSAGING
