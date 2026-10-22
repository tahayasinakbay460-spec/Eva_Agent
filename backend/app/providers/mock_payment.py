"""Sahte ödeme sağlayıcısı (ADR 0013): para çekmez, ağa çıkmaz; yalnızca dev ve testler için.

Gerçek sağlayıcı gibi davranır: ödeme sayfası verir (bizim sitemizdeki ``/odeme/deneme``
sayfası), sonucu **imzalı** bir webhook gövdesiyle bildirir. Böylece "ödeme → imzalı olay →
plan açılır" yolu gerçek sağlayıcı gelmeden uçtan uca çalışır. İmza anahtarı her açılışta
rastgele üretilir ve bellekte durur; dışarıdan biri geçerli olay üretemez. ``create_app``
staging/prod'da bu adaptörü kabul etmez.
"""

import hashlib
import hmac
import itertools
import json
import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

from app.providers.base import (
    BillingEvent,
    CheckoutRequest,
    CheckoutSession,
    PaymentCurrency,
    PaymentFailed,
    PaymentRefunded,
    PaymentSucceeded,
    SubscriptionEnded,
    SubscriptionPastDue,
    SubscriptionRenewed,
    WebhookVerificationError,
)

SIGNATURE_HEADER = "x-mock-signature"
PERIOD = timedelta(days=30)


class MockPaymentProvider:
    name = "mock"

    def __init__(self) -> None:
        self._secret = secrets.token_bytes(32)
        self._ids = itertools.count(1)
        # Bizim ödeme id'miz -> ödeme isteği (sahte ödeme sayfası bunu gösterir).
        self.checkouts: dict[str, CheckoutRequest] = {}
        self.canceled: set[str] = set()

    async def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        self.checkouts[request.reference] = request
        parts = urlsplit(request.success_url)
        query = urlencode({"ref": request.reference})
        url = f"{parts.scheme}://{parts.netloc}/odeme/deneme?{query}"
        return CheckoutSession(provider_ref=f"mock_cs_{next(self._ids)}", url=url)

    async def cancel_subscription(self, subscription_ref: str) -> None:
        self.canceled.add(subscription_ref)

    # --- webhook ----------------------------------------------------------------

    def _sign(self, body: bytes) -> str:
        return hmac.new(self._secret, body, hashlib.sha256).hexdigest()

    def signed(self, event: dict[str, Any]) -> tuple[dict[str, str], bytes]:
        """Sahte sağlayıcının yollayacağı webhook'u (başlıklar, gövde) üretir."""
        body = json.dumps(event, separators=(",", ":")).encode()
        return {SIGNATURE_HEADER: self._sign(body)}, body

    def pay(
        self,
        reference: str,
        *,
        amount_minor: int,
        currency: PaymentCurrency,
        recurring: bool,
        now: datetime | None = None,
    ) -> tuple[dict[str, str], bytes]:
        """Ödeme sayfasında "Öde"ye basılmış gibi: başarılı ödeme olayı. (Bilgiler bellekten
        değil çağırandan gelir; geliştirmede sunucu yeniden başlasa da ödeme tamamlanabilsin.)"""
        start = now or datetime.now(UTC)
        event: dict[str, Any] = {
            "type": "payment.succeeded",
            "reference": reference,
            "payment_id": f"mock_pay_{next(self._ids)}",
            "amount": amount_minor,
            "currency": currency,
        }
        if recurring:
            event |= {
                "subscription_id": f"mock_sub_{next(self._ids)}",
                "period_start": start.isoformat(),
                "period_end": (start + PERIOD).isoformat(),
            }
        return self.signed(event)

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> Sequence[BillingEvent]:
        given = {k.lower(): v for k, v in headers.items()}.get(SIGNATURE_HEADER, "")
        if not hmac.compare_digest(given, self._sign(body)):
            raise WebhookVerificationError("bad signature")
        try:
            data = json.loads(body)
            return _event(data)
        except (ValueError, KeyError, TypeError) as exc:
            raise WebhookVerificationError("malformed event") from exc


def _event(data: dict[str, Any]) -> list[BillingEvent]:
    kind = data["type"]
    if kind == "payment.succeeded":
        sub = data.get("subscription_id")
        return [
            PaymentSucceeded(
                reference=str(data["reference"]),
                provider_payment_ref=str(data["payment_id"]),
                amount_minor=int(data["amount"]),
                currency=cast(PaymentCurrency, _currency(data["currency"])),
                subscription_ref=str(sub) if sub else None,
                period_start=_time(data.get("period_start")),
                period_end=_time(data.get("period_end")),
            )
        ]
    if kind == "payment.failed":
        return [PaymentFailed(reference=str(data["reference"]))]
    if kind == "subscription.renewed":
        start, end = _time(data["period_start"]), _time(data["period_end"])
        if start is None or end is None:
            raise ValueError("renewal needs a period")
        return [SubscriptionRenewed(str(data["subscription_id"]), start, end)]
    if kind == "subscription.past_due":
        return [SubscriptionPastDue(str(data["subscription_id"]))]
    if kind == "subscription.ended":
        return [SubscriptionEnded(str(data["subscription_id"]))]
    if kind == "payment.refunded":
        return [PaymentRefunded(str(data["payment_id"]))]
    return []


def _currency(value: Any) -> str:
    if value not in ("TRY", "USD"):
        raise ValueError("unsupported currency")
    return str(value)


def _time(value: Any) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        raise ValueError("naive datetime")
    return parsed.astimezone(UTC)
