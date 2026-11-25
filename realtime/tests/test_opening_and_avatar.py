"""Görüşmeye hızlı başlama: açılış selamı önceden üretilir; avatarın odaya giriş ayarları.

Açılış selamı odaya bağlanmayı beklemeden başlar (``OpeningPrefetch``). Testler: selam bir kez
kullanılır, LLM'in o ana kadar ürettiği kısım beklenmeden akar, hata kaybolmaz, kullanılmazsa
durdurulur ve kullanıcının sözüne verilen cevaplar her zaman taze hazırlanır.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import jwt
import pytest
from livekit import rtc
from livekit.agents import APIConnectionError, llm

from app.core.config import Settings
from app.providers.anam import AnamSession
from app.providers.base import (
    LLMEvent,
    LLMMessage,
    LLMRequest,
    ProviderError,
    StreamEnd,
    SystemBlock,
    TextDelta,
)
from app.providers.lemonslice import LemonSliceProvider, LemonSliceSession
from app.providers.mock import MockLLMProvider
from eva_realtime.adapters import EvaLLM, OpeningPrefetch
from eva_realtime.agent import SetupClock
from eva_realtime.avatar import (
    AVATAR_IDENTITY,
    CLEAR_BUFFER_TIMEOUT_S,
    mint_avatar_token,
    room_avatar_output,
)


def _request(text: str | None) -> LLMRequest:
    return LLMRequest(
        model="m",
        system=(SystemBlock("kurallar", cacheable=True),),
        messages=(LLMMessage("user", text or "açılış"),),
    )


class Recorder:
    """``prepare`` çağrılarını sayar."""

    def __init__(self) -> None:
        self.calls: list[tuple[str | None, str | None]] = []

    async def __call__(self, item_id: str | None, text: str | None) -> LLMRequest:
        self.calls.append((item_id, text))
        return _request(text)


async def _say(eva_llm: EvaLLM, ctx: llm.ChatContext) -> str:
    text = ""
    async with eva_llm.chat(chat_ctx=ctx) as stream:
        async for chunk in stream:
            if chunk.delta and chunk.delta.content:
                text += chunk.delta.content
    return text


async def test_opening_is_prepared_once_and_used_by_the_first_reply() -> None:
    prepare = Recorder()
    eva_llm = EvaLLM(MockLLMProvider(reply="Selam, hoş geldin!"), prepare)
    eva_llm.prefetch_opening()
    await asyncio.sleep(0)  # önceden başlayan iş: istek hemen hazırlanır
    assert prepare.calls == [(None, None)]

    assert await _say(eva_llm, llm.ChatContext.empty()) == "Selam, hoş geldin!"
    assert prepare.calls == [(None, None)], "the first reply reuses the prefetched opening"

    # Sonraki selam (ör. kullanıcı uzun süre sustu) önceden üretilmiş olanı tekrar kullanmaz.
    await _say(eva_llm, llm.ChatContext.empty())
    assert prepare.calls == [(None, None), (None, None)]


async def test_user_turns_are_always_prepared_fresh() -> None:
    prepare = Recorder()
    eva_llm = EvaLLM(MockLLMProvider(reply="Tamam."), prepare)
    eva_llm.prefetch_opening()
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Selam EVA")
    await _say(eva_llm, ctx)
    assert prepare.calls[-1] == (ctx.items[-1].id, "Selam EVA")
    await eva_llm.aclose_opening()


class GatedLLM:
    """İlk kelimeyi hemen verir, gerisini kapı açılınca: akışın beklemeden geldiğini gösterir."""

    name = "gated"

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.started = 0

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.started += 1
        yield TextDelta("Selam")
        await self.gate.wait()
        yield TextDelta("!")
        yield StreamEnd(stop_reason="end_turn", input_tokens=1, output_tokens=2)


async def test_prefetched_text_flows_before_the_llm_finishes() -> None:
    provider = GatedLLM()
    prefetch = OpeningPrefetch(provider, Recorder()(None, None))
    events = prefetch.events()
    first = await asyncio.wait_for(anext(events), timeout=1)
    assert first == TextDelta("Selam"), "TTS can start on the first words"
    provider.gate.set()
    rest = [e async for e in events]
    assert rest[0] == TextDelta("!") and isinstance(rest[-1], StreamEnd)
    assert provider.started == 1


class FailingLLM:
    name = "failing"

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        raise ProviderError("down", retryable=True)
        yield  # pragma: no cover - üreteç olsun diye


async def test_prefetch_error_surfaces_in_the_opening_turn() -> None:
    eva_llm = EvaLLM(FailingLLM(), Recorder())
    eva_llm.prefetch_opening()
    with pytest.raises(APIConnectionError):
        async with eva_llm.chat(
            chat_ctx=llm.ChatContext.empty(),
            conn_options=_no_retry(),
        ) as stream:
            async for _ in stream:
                pass


class FlakyLLM:
    """İlk çağrıda hata verir (bir anlık ağ kopması), sonrakilerde cevap verir."""

    name = "flaky"

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.calls += 1
        if self.calls == 1:
            raise ProviderError("blip", retryable=False)
        yield TextDelta("Selam!")
        yield StreamEnd(stop_reason="end_turn", input_tokens=1, output_tokens=1)


async def test_failed_prefetch_is_asked_again_instead_of_dropping_the_call() -> None:
    """Önceden hazırlanan selam düştüyse görüşme kapanmaz: selam o an yeniden istenir
    (2026-11-25: kullanıcının görüşmesi açılır açılmaz kapanıyordu)."""
    provider = FlakyLLM()
    prepare = Recorder()
    eva_llm = EvaLLM(provider, prepare)
    eva_llm.prefetch_opening()
    text = await _say(eva_llm, llm.ChatContext.empty())
    assert text == "Selam!"
    assert provider.calls == 2 and prepare.calls == [(None, None), (None, None)]


def test_error_kind_names_the_chain_without_messages() -> None:
    from eva_realtime.agent import _error_kind

    try:
        try:
            raise ProviderError("gizli içerik", retryable=True)
        except ProviderError as exc:
            raise APIConnectionError("tts connection error") from exc
    except APIConnectionError as outer:
        kind = _error_kind(outer)
    assert kind == "APIConnectionError<ProviderError"
    assert "gizli" not in kind


async def test_unused_opening_is_cancelled_on_shutdown() -> None:
    provider = GatedLLM()
    eva_llm = EvaLLM(provider, Recorder())
    eva_llm.prefetch_opening()
    opening = eva_llm._opening
    assert opening is not None
    await asyncio.sleep(0.01)
    await eva_llm.aclose_opening()
    await asyncio.sleep(0)
    assert opening._task.cancelled() or opening._task.done()
    assert eva_llm.take_opening() is None


def _no_retry() -> Any:
    from livekit.agents import APIConnectOptions

    return APIConnectOptions(max_retry=0, retry_interval=0, timeout=5)


def test_setup_clock_reports_each_step() -> None:
    clock = SetupClock()
    clock.mark("db")
    clock.mark("connect")
    summary = clock.summary()
    assert summary.startswith("db=") and " connect=" in summary and " total=" in summary


# --- avatar ------------------------------------------------------------------------


def test_avatar_token_acts_on_behalf_of_the_agent() -> None:
    secret = "s" * 32
    settings = Settings(
        _env_file=None, livekit_url="ws://x", livekit_api_key="k", livekit_api_secret=secret
    )
    token = mint_avatar_token(settings, room_name="eva-room", agent_identity="agent-1")
    claims = jwt.decode(token, secret, algorithms=["HS256"])
    assert claims["sub"] == AVATAR_IDENTITY
    assert claims["kind"] == "agent"
    assert claims["attributes"] == {"lk.publish_on_behalf": "agent-1"}
    assert claims["video"]["room"] == "eva-room" and claims["video"]["roomJoin"]
    assert claims["exp"] - claims["nbf"] <= 300


async def test_room_avatar_gets_audio_through_the_room() -> None:
    # Ses yalnızca avatar katılımcısına gider ve avatarın görüntüsü gelene kadar bekletilir
    # (ilk söz kaybolmaz). Görüntüyü ve sesi odaya birlikte avatar yayınlar: senkron oradan.
    output = room_avatar_output(rtc.Room(), AnamSession("s1"))
    assert output.sample_rate == 24_000
    assert output._destination_identity == AVATAR_IDENTITY
    assert output._wait_remote_track == rtc.TrackKind.KIND_VIDEO
    assert not output._wait_playback_start


async def test_lemonslice_reports_its_own_playback() -> None:
    output = room_avatar_output(rtc.Room(), LemonSliceSession(LemonSliceProvider(), "s1"))
    assert output.sample_rate == 16_000
    assert output._wait_playback_start
    # Avatar "sustum" demezse ajan sonsuza kadar beklemez ("düşünüyor"da takılma, 2026-11-23).
    assert output._clear_buffer_timeout == CLEAR_BUFFER_TIMEOUT_S
