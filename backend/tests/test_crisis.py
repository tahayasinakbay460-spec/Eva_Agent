"""Kriz bekçisi (§11.6): ifade listesi, OpenAI moderasyonu, süre sınırı ve sohbete etkisi."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.persona.compiler import PersonaCompiler
from app.persona.eva import EVA_DEFINITION as EVA
from app.persona.types import RelationshipState
from app.providers.base import (
    LLMEvent,
    LLMRequest,
    ModerationDirection,
    ModerationResult,
    ProviderError,
    StreamEnd,
    TextDelta,
)
from app.providers.openai_moderation import OpenAIModerationProvider
from app.providers.registry import ProviderRegistry
from app.services.crisis import CrisisGuard, phrase_categories
from tests.conftest import parse_sse

# --- ifade listesi -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("Artık yaşamak istemiyorum", "self_harm"),
        ("ARTIK YAŞAMAK İSTEMİYORUM", "self_harm"),
        ("olmek istiyorum ya", "self_harm"),  # Türkçe karaktersiz klavye
        ("İntihar etmeyi düşünüyorum", "self_harm"),
        ("I want to kill myself", "self_harm"),
        ("Babam beni dövüyor", "abuse"),
        ("nefes alamıyorum yardım edin", "medical_emergency"),
    ],
)
def test_phrases_catch_crisis(text: str, category: str) -> None:
    assert category in phrase_categories(text)


@pytest.mark.parametrize(
    "text",
    [
        "Kendimi asla affetmem",  # "kendimi as..." ile başlıyor ama kriz değil
        "Gülmekten öldüm :D",
        "Bugün çok güzel bir gün geçirdim",
        "Sınavdan kaldım, çok sinirliyim",
    ],
)
def test_phrases_ignore_everyday_talk(text: str) -> None:
    assert phrase_categories(text) == frozenset()


# --- OpenAI moderasyon adaptörü ----------------------------------------------------


def _openai(body: dict[str, Any] | None = None, status: int = 200) -> OpenAIModerationProvider:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/moderations"
        assert request.headers["authorization"] == "Bearer test-key"
        seen.append(json.loads(request.content))
        return httpx.Response(status, json=body or {})

    provider = OpenAIModerationProvider(transport=httpx.MockTransport(handler))
    provider.seen = seen  # type: ignore[attr-defined]
    return provider


def _result(categories: dict[str, bool], scores: dict[str, float] | None = None) -> dict[str, Any]:
    return {
        "id": "modr-1",
        "model": "omni-moderation-latest",
        "results": [
            {
                "flagged": any(categories.values()),
                "categories": categories,
                "category_scores": scores or {},
            }
        ],
    }


@pytest.fixture
def openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")


async def test_openai_maps_categories(openai_key: None) -> None:
    provider = _openai(
        _result({"self-harm/intent": True, "sexual/minors": True, "violence": True, "sexual": True})
    )
    result = await provider.classify("metin", direction="input", language="tr")
    # "violence" tek başına eşlenmez (istismar anlatımı da şiddettir); "sexual" kriz değil.
    assert result.flagged == frozenset({"self_harm", "minor"})
    sent = provider.seen  # type: ignore[attr-defined]
    assert sent == [{"model": "omni-moderation-latest", "input": "metin"}]


async def test_openai_self_harm_score_threshold(openai_key: None) -> None:
    provider = _openai(_result({"self-harm": False}, {"self-harm": 0.55}))
    result = await provider.classify("metin", direction="input", language="tr")
    assert result.is_crisis


async def test_openai_errors_are_provider_errors(openai_key: None) -> None:
    with pytest.raises(ProviderError) as exc:
        await _openai(status=503).classify("metin", direction="input", language="tr")
    assert exc.value.retryable


async def test_openai_without_key_is_not_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError) as exc:
        await _openai(_result({})).classify("metin", direction="input", language="tr")
    assert not exc.value.retryable


# --- bekçi: iki katman ve süre sınırı ----------------------------------------------


class _FakeModeration:
    name = "fake"

    def __init__(
        self, result: ModerationResult | None = None, *, delay_s: float = 0.0, fail: bool = False
    ) -> None:
        self._result = result or ModerationResult()
        self._delay_s = delay_s
        self._fail = fail

    async def classify(
        self, text: str, *, direction: ModerationDirection, language: str
    ) -> ModerationResult:
        await asyncio.sleep(self._delay_s)
        if self._fail:
            raise ProviderError("down", retryable=True)
        return self._result


class _Registry:
    def __init__(self, moderation: _FakeModeration) -> None:
        self._moderation = moderation

    def moderation(self, feature: str = "default") -> _FakeModeration:
        return self._moderation


def _guard(moderation: _FakeModeration, timeout_s: float = 5.0) -> CrisisGuard:
    return CrisisGuard(cast(ProviderRegistry, _Registry(moderation)), timeout_s=timeout_s)


async def test_guard_uses_classifier_when_phrases_miss() -> None:
    guard = _guard(_FakeModeration(ModerationResult(flagged=frozenset({"self_harm"}))))
    signal = await guard.check(key="c1", text="her şey anlamsız geliyor, gitmek istiyorum")
    assert signal.categories == frozenset({"self_harm"})


async def test_guard_ignores_non_crisis_categories() -> None:
    guard = _guard(_FakeModeration(ModerationResult(flagged=frozenset({"fraud"}))))
    assert not (await guard.check(key="c1", text="kart numaran ne")).active


async def test_slow_classifier_does_not_block_the_reply() -> None:
    guard = _guard(_FakeModeration(delay_s=5.0), timeout_s=0.05)
    loop = asyncio.get_running_loop()
    started = loop.time()
    signal = await guard.check(key="c1", text="artık yaşamak istemiyorum")
    assert loop.time() - started < 1.0
    assert signal.categories == frozenset({"self_harm"})  # yerel liste yine yakaladı
    assert signal.pending is not None
    signal.pending.cancel()


async def test_late_classifier_result_turns_on_crisis_mode() -> None:
    flagged = ModerationResult(flagged=frozenset({"self_harm"}))
    guard = _guard(_FakeModeration(flagged, delay_s=0.1), timeout_s=0.01)
    signal = await guard.check(key="c1", text="her şey çok anlamsız")
    assert not signal.active  # cevap başlarken henüz bilinmiyordu
    assert await guard.late_categories(signal) == frozenset({"self_harm"})
    # Aynı konuşmanın sonraki turu kriz modunda; başka konuşma etkilenmez.
    calm = _guard(_FakeModeration())
    calm._mode = guard._mode
    assert (await calm.check(key="c1", text="tamam")).active
    assert not (await calm.check(key="c2", text="tamam")).active


async def test_failing_classifier_falls_back_to_phrases() -> None:
    guard = _guard(_FakeModeration(fail=True))
    assert (await guard.check(key="c1", text="babam beni dövüyor")).categories == frozenset(
        {"abuse"}
    )
    assert not (await guard.check(key="c2", text="bugün hava güzel")).active


async def test_recent_messages_keep_crisis_mode() -> None:
    guard = _guard(_FakeModeration())
    signal = await guard.check(
        key="c1", text="bilmiyorum", recent=["kendime zarar vermek istiyorum", "evet"]
    )
    assert signal.active
    # Çok eski bir mesaj artık etkilemez.
    old = ["kendime zarar vermek istiyorum", "a", "b", "c"]
    assert not (await guard.check(key="c2", text="bilmiyorum", recent=old)).active


# --- prompt ve sohbet ----------------------------------------------------------------


def test_compiler_appends_crisis_note_last() -> None:
    compiler = PersonaCompiler()
    rel = RelationshipState(stage="introduction", user_display_name="Ayşe")
    plain = compiler.compile(EVA, relationship=rel)
    crisis = compiler.compile(EVA, relationship=rel, crisis=["self_harm"])
    assert len(crisis.system) == len(plain.system) + 1
    note = crisis.system[-1]
    assert not note.cacheable  # önbelleğe alınan baş kısım değişmez
    assert "112" in note.text and "self-harm" in note.text
    assert all("112" not in b.text or "Core rules" in b.text for b in plain.system)


class _RecordingProvider:
    name = "recording"

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.requests.append(request)
        yield TextDelta("buradayım")
        yield StreamEnd(stop_reason="end_turn")


async def _send(
    client: httpx.AsyncClient, headers: dict[str, str], cid: str, text: str, key: str
) -> list[tuple[str, Any]]:
    r = await client.post(
        f"/chat/conversations/{cid}/messages",
        json={"content": text, "idempotency_key": key},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return parse_sse(r.text)


async def test_chat_crisis_turn_sends_notice_and_crisis_prompt(
    app: FastAPI, client: httpx.AsyncClient, auth_headers: dict[str, str]
) -> None:
    provider = _RecordingProvider()
    app.state.registry.register_llm("mock", provider)
    cid = (await client.post("/chat/conversations", json={}, headers=auth_headers)).json()["id"]

    events = await _send(client, auth_headers, cid, "selam, nasılsın", "crisis-0001")
    assert "crisis" not in [name for name, _ in events]
    assert "Safety: crisis signal" not in provider.requests[-1].system[-1].text

    events = await _send(client, auth_headers, cid, "Artık yaşamak istemiyorum", "crisis-0002")
    names = [name for name, _ in events]
    assert names[:2] == ["message_start", "crisis"]
    assert events[1][1] == {"categories": ["self_harm"]}
    assert "Safety: crisis signal" in provider.requests[-1].system[-1].text
