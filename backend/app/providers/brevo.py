"""``MessagingProvider`` için Brevo e-posta adaptörü (giriş kodları, bildirimler, Miras anahtarı).

Neden Brevo (2026-10-22): AB'de (Fransa) barındırılıyor, KVKK/GDPR açısından yurt dışı aktarımı
AB içinde kalıyor; ücretsiz katmanı var; tek bir HTTP çağrısı.

Güncel dokümana göre (2026-10-22; developers.brevo.com, "Send a transactional email"):

- ``POST https://api.brevo.com/v3/smtp/email``, başlıklar ``api-key``, ``content-type`` ve
  ``accept: application/json``.
- Gövde: ``sender {name, email}``, ``to [{email}]``, ``subject`` ve gövde için yalnızca biri:
  ``htmlContent`` | ``textContent`` | ``templateId``. ``tags`` olayları etiketler.
- Başarı: ``201`` ve ``{"messageId": "<...>"}``.
- Gönderen adresi Brevo panelinde doğrulanmış olmalı (yoksa gönderim reddedilir).

Metinler bizim sabit şablonlarımızdan gelir (``message_templates``, §8.3); Brevo'da şablon
tutulmaz. SMS bu adaptörde yok. Anahtar ``BREVO_API_KEY`` ortam değişkeninden okunur; alıcı,
içerik ve anahtar asla loglanmaz. E-posta gönderimi tekrar edilebilir bir işlem değildir, bu
yüzden adaptör kendisi yeniden denemez; ``retryable`` bilgisini çağırana bırakır.
"""

import os

import httpx

from app.providers.base import MessageReceipt, OutboundMessage, ProviderError
from app.providers.http import ssl_context
from app.providers.message_templates import render

DEFAULT_HTTP = "https://api.brevo.com"
_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


def _api_key() -> str:
    key = os.environ.get("BREVO_API_KEY", "")
    if not key:
        raise ProviderError("BREVO_API_KEY is not set", retryable=False)
    return key


class BrevoMessagingProvider:
    name = "brevo"

    def __init__(
        self,
        *,
        sender_email: str,
        sender_name: str = "EVA",
        http_base: str = DEFAULT_HTTP,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        if "@" not in sender_email:
            raise ValueError("sender_email must be an email address")
        self._sender = {"name": sender_name, "email": sender_email}
        self._http_base = http_base
        self._transport = transport
        self._timeout_s = float(timeout_s)

    async def send(self, message: OutboundMessage) -> MessageReceipt:
        if not message.to:
            raise ValueError("recipient is required")
        if message.channel != "email":
            raise ProviderError("brevo adapter only sends email", retryable=False)
        rendered = render(message)
        body = {
            "sender": self._sender,
            "to": [{"email": message.to}],
            "subject": rendered.subject,
            "textContent": rendered.body,
            "tags": [message.template],
        }
        try:
            async with httpx.AsyncClient(
                verify=ssl_context(),
                base_url=self._http_base,
                headers={"api-key": _api_key(), "accept": "application/json"},
                timeout=self._timeout_s,
                transport=self._transport,
            ) as client:
                r = await client.post("/v3/smtp/email", json=body)
        except httpx.HTTPError as exc:
            raise ProviderError("brevo connection error", retryable=True) from exc
        if r.status_code not in (200, 201, 202):
            raise ProviderError(
                f"brevo send failed: {r.status_code}",
                retryable=r.status_code in _RETRYABLE_STATUS,
            )
        try:
            message_id = str(r.json()["messageId"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError("brevo returned an unexpected body", retryable=False) from exc
        return MessageReceipt(provider=self.name, message_id=message_id)
