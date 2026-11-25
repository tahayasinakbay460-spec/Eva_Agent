"""Yedek istek (HedgedLLM): OpenAI'nin ilk kelimesi ara sıra 12-14 sn gecikiyordu; geç kalınca
aynı istek bir kez daha gönderilir, önce cevap veren kullanılır."""

import asyncio
import time
from collections.abc import AsyncIterator

import pytest

from app.providers.base import (
    LLMEvent,
    LLMMessage,
    LLMRequest,
    ProviderError,
    StreamEnd,
    SystemBlock,
    TextDelta,
)
from eva_realtime.adapters import HedgedLLM

REQUEST = LLMRequest(
    model="m", system=(SystemBlock("s", True),), messages=(LLMMessage("user", "x"),)
)


class ScriptedLLM:
    """Her çağrı sıradaki senaryoyu oynar: (ilk kelimeden önce bekleme, metin ya da hata)."""

    name = "scripted"

    def __init__(self, *plans: tuple[float, str | Exception]) -> None:
        self.plans = list(plans)
        self.started = 0
        self.cancelled = 0

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        delay, outcome = self.plans[self.started]
        self.started += 1
        try:
            await asyncio.sleep(delay)
            if isinstance(outcome, Exception):
                raise outcome
            for word in outcome.split(" "):
                yield TextDelta(word + " ")
            yield StreamEnd(stop_reason="end_turn", input_tokens=1, output_tokens=1)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


async def _text(llm: HedgedLLM) -> str:
    return "".join([e.text async for e in llm.stream(REQUEST) if isinstance(e, TextDelta)]).strip()


async def test_fast_reply_sends_no_backup() -> None:
    inner = ScriptedLLM((0.01, "selam dostum"))
    assert await _text(HedgedLLM(inner, after_s=0.2)) == "selam dostum"
    assert inner.started == 1, "no extra cost when the first token is on time"


async def test_late_first_token_is_rescued_by_a_backup_request() -> None:
    inner = ScriptedLLM((5.0, "yavaş cevap"), (0.01, "hızlı cevap"))
    started = time.perf_counter()
    text = await _text(HedgedLLM(inner, after_s=0.1))
    took = time.perf_counter() - started
    assert text == "hızlı cevap"
    assert took < 1.0, f"user waited {took:.2f}s instead of ~5s"
    await asyncio.sleep(0)
    assert inner.started == 2 and inner.cancelled == 1, "the slow request is cancelled"


async def test_original_still_wins_if_it_answers_first() -> None:
    inner = ScriptedLLM((0.15, "ilk"), (1.0, "yedek"))
    assert await _text(HedgedLLM(inner, after_s=0.1)) == "ilk"
    await asyncio.sleep(0)
    assert inner.cancelled == 1


async def test_a_failing_request_does_not_beat_a_working_one() -> None:
    inner = ScriptedLLM((0.2, ProviderError("boom", retryable=True)), (0.3, "çalışan"))
    assert await _text(HedgedLLM(inner, after_s=0.1)) == "çalışan"


async def test_error_without_backup_is_raised() -> None:
    inner = ScriptedLLM((0.01, ProviderError("boom", retryable=True)))
    with pytest.raises(ProviderError):
        await _text(HedgedLLM(inner, after_s=0.5))


async def test_both_failing_raises() -> None:
    inner = ScriptedLLM(
        (0.2, ProviderError("a", retryable=True)), (0.3, ProviderError("b", retryable=True))
    )
    with pytest.raises(ProviderError):
        await _text(HedgedLLM(inner, after_s=0.1))


async def test_cancelling_the_reply_cancels_every_request() -> None:
    """Kullanıcı söze girince LiveKit cevabı iptal eder: arkada açık istek kalmamalı."""
    inner = ScriptedLLM((5.0, "a"), (5.0, "b"))
    task = asyncio.create_task(_text(HedgedLLM(inner, after_s=0.05)))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert inner.started == 2 and inner.cancelled == 2
