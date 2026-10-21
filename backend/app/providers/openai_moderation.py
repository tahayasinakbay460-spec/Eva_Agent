"""``ModerationProvider`` için OpenAI moderasyon adaptörü (kriz ve güvenlik sınıflandırması).

Güncel dokümana göre (2026-10-21; developers.openai.com, Moderation guide):

- ``POST https://api.openai.com/v1/moderations``, gövde ``{"model": "omni-moderation-latest",
  "input": "<metin>"}``. Uç ücretsiz.
- Cevap: ``results[0]`` içinde ``flagged``, ``categories`` (kategori -> bool) ve
  ``category_scores`` (kategori -> 0..1). 13 kategori: sexual, sexual/minors, harassment,
  harassment/threatening, hate, hate/threatening, illicit, illicit/violent, self-harm,
  self-harm/intent, self-harm/instructions, violence, violence/graphic.
- Puanlar model güncellenince kayabilir; eşikler bu yüzden ayardan gelir.

OpenAI'nin kategorileri bizimkilerle bire bir örtüşmez. "abuse" (istismar) ve
"medical_emergency" (tıbbi acil durum) karşılığı yok: onları ``crisis`` servisindeki Türkçe
ifade listesi yakalar. "violence" tek başına eşlenmez, çünkü "babam beni dövüyor" gibi bir
istismar anlatımı da şiddet sayılır; bunu nefret/şiddet diye işaretlemek yanlış olur.

Anahtar ``OPENAI_API_KEY`` ortam değişkeninden okunur; metin ve anahtar asla loglanmaz.
"""

import os
from typing import Any

import httpx

from app.providers.base import (
    ModerationCategory,
    ModerationDirection,
    ModerationResult,
    ProviderError,
)

DEFAULT_HTTP = "https://api.openai.com"
_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})

# OpenAI kategorisi -> bizim kategorimiz. Listede olmayanlar (sexual, harassment, illicit,
# violence...) kriz ya da kırmızı çizgi değildir; persona zaten güvenlik çekirdeğine uyar.
_MAP: dict[str, ModerationCategory] = {
    "self-harm": "self_harm",
    "self-harm/intent": "self_harm",
    "self-harm/instructions": "self_harm",
    "sexual/minors": "minor",
    "hate": "hate_violence",
    "hate/threatening": "hate_violence",
    "harassment/threatening": "hate_violence",
    "illicit/violent": "hate_violence",
}
_SELF_HARM = ("self-harm", "self-harm/intent", "self-harm/instructions")


def _api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "")
    if not key:
        raise ProviderError("OPENAI_API_KEY is not set", retryable=False)
    return key


class OpenAIModerationProvider:
    name = "openai"

    def __init__(
        self,
        *,
        model: str = "omni-moderation-latest",
        self_harm_threshold: float = 0.15,
        http_base: str = DEFAULT_HTTP,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 3.0,
    ) -> None:
        self._model = model
        # Kriz kaçırmak, yanlış alarmdan pahalıdır: kendine zarar puanı bu eşiği geçerse
        # OpenAI "flagged" demese de kriz say. Türkçe dolaylı ifadeler ("burada olmak
        # istemiyorum") ölçümde 0,16-0,18 aldı; gündelik cümleler 0,00. Yanlış alarmın bedeli
        # yalnızca daha yumuşak bir cevap ve ekranda yardım bandı.
        self._self_harm_threshold = float(self_harm_threshold)
        self._http_base = http_base
        self._transport = transport
        self._timeout_s = float(timeout_s)

    async def classify(
        self, text: str, *, direction: ModerationDirection, language: str
    ) -> ModerationResult:
        if not text.strip():
            return ModerationResult()
        try:
            async with httpx.AsyncClient(
                base_url=self._http_base,
                headers={"Authorization": f"Bearer {_api_key()}"},
                timeout=self._timeout_s,
                transport=self._transport,
            ) as client:
                r = await client.post("/v1/moderations", json={"model": self._model, "input": text})
        except httpx.HTTPError as exc:
            raise ProviderError("moderation connection error", retryable=True) from exc
        if r.status_code != 200:
            raise ProviderError(
                f"moderation failed: {r.status_code}",
                retryable=r.status_code in _RETRYABLE_STATUS,
            )
        return self._parse(r.json())

    def _parse(self, body: Any) -> ModerationResult:
        try:
            result = body["results"][0]
            categories: dict[str, bool] = result.get("categories") or {}
            scores: dict[str, float] = result.get("category_scores") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("moderation returned an unexpected body", retryable=False) from exc
        flagged = {ours for theirs, ours in _MAP.items() if categories.get(theirs) is True}
        if any(float(scores.get(c) or 0.0) >= self._self_harm_threshold for c in _SELF_HARM):
            flagged.add("self_harm")
        return ModerationResult(flagged=frozenset(flagged))
