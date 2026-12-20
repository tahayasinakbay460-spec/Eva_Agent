"""Kendi ses sunucumuzun adaptörleri: sahte HTTP sunucusuyla, ağsız."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.providers.base import AudioFormat, EnrollmentSample, ProviderError, TTSRequest
from app.providers.eva_voice import (
    EvaVoiceEnrollmentProvider,
    EvaVoiceTTSProvider,
    sentences,
)
from app.providers.registry import create_adapter, registered_adapters


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACE_SERVER_API_KEY", "face-key-0123456789")


async def _feed(*parts: str) -> AsyncIterator[str]:
    for p in parts:
        yield p


async def _collect(it: AsyncIterator[str]) -> list[str]:
    return [s async for s in it]


async def test_streamed_text_is_split_into_sentences() -> None:
    got = await _collect(sentences(_feed("Selam! Na", "sılsın? Bugün ", "hava çok güzel")))
    assert got == ["Selam!", "Nasılsın?", "Bugün hava çok güzel"]


async def test_long_first_sentence_is_split_at_a_comma_for_a_fast_first_sound() -> None:
    first = "Bak şimdi sana bir şey anlatacağım ama kızma, çünkü uzun bir hikâye bu "
    got = await _collect(sentences(_feed(first, "ve daha bitmedi.")))
    assert got[0] == "Bak şimdi sana bir şey anlatacağım ama kızma,"
    assert got[1] == "çünkü uzun bir hikâye bu ve daha bitmedi."


class FakeServer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.tts_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer face-key-0123456789"
        body: Any = request.content
        if request.url.path == "/tts":
            body = json.loads(request.content)
        self.calls.append((request.method, request.url.path, body))
        if request.url.path == "/tts":
            if self.tts_status != 200:
                return httpx.Response(self.tts_status, json={"detail": "voice_not_found"})
            # Tek sayıda bayt: yarım örnek bir sonraki parçaya kalmalı.
            return httpx.Response(200, content=b"\x01\x02\x03")
        if request.method == "POST" and request.url.path == "/voices":
            assert b'name="sample"' in request.content
            return httpx.Response(201, json={"voice_id": "v_abcdefghijklmnopqrst"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)


async def test_tts_sends_each_sentence_and_streams_pcm() -> None:
    server = FakeServer()
    tts = EvaVoiceTTSProvider(api_url="http://gpu:8100/", transport=httpx.MockTransport(server))
    req = TTSRequest(voice_id="v_abc", language="tr", output=AudioFormat(sample_rate=24_000))
    chunks = [c async for c in tts.synthesize(_feed("Merhaba. ", "Nasılsın?"), req)]
    sent = [b for m, p, b in server.calls if p == "/tts"]
    assert [s["text"] for s in sent] == ["Merhaba.", "Nasılsın?"]
    assert all(s["voice_id"] == "v_abc" and s["sample_rate"] == 24_000 for s in sent)
    assert all(len(c.data) % 2 == 0 for c in chunks), "whole 16-bit samples only"
    assert chunks[0].format.sample_rate == 24_000


async def test_tts_keeps_the_connection_open_between_replies() -> None:
    class Transport(httpx.MockTransport):
        closed = 0

        async def aclose(self) -> None:
            self.closed += 1

    server = FakeServer()
    transport = Transport(server)
    tts = EvaVoiceTTSProvider(transport=transport)
    req = TTSRequest(voice_id="v_abc", language="tr")
    for reply in ("Selam.", "Nasılsın?"):
        assert [c async for c in tts.synthesize(_feed(reply), req)]
    assert len(server.calls) == 2
    assert transport.closed == 0


async def test_tts_error_is_reported_with_the_servers_code() -> None:
    server = FakeServer()
    server.tts_status = 404
    tts = EvaVoiceTTSProvider(transport=httpx.MockTransport(server))
    with pytest.raises(ProviderError, match="voice_not_found") as exc:
        async for _ in tts.synthesize(_feed("Selam."), TTSRequest(voice_id="v_x", language="tr")):
            pass
    assert not exc.value.retryable


async def test_enrollment_uploads_the_longest_audio_and_deletes_idempotently() -> None:
    server = FakeServer()
    enroll = EvaVoiceEnrollmentProvider(transport=httpx.MockTransport(server))
    samples = [
        EnrollmentSample(b"x" * 10, "audio/webm"),
        EnrollmentSample(b"y" * 50, "audio/webm"),
        EnrollmentSample(b"z" * 99, "video/webm"),
    ]
    ref = await enroll.create_voice(samples, label="ayse")
    assert (ref.provider, ref.asset_id) == ("eva_voice", "v_abcdefghijklmnopqrst")
    upload = next(b for m, p, b in server.calls if p == "/voices")
    assert b"y" * 50 in upload and b"z" * 99 not in upload
    await enroll.delete_voice(ref.asset_id)
    assert server.calls[-1][:2] == ("DELETE", "/voices/v_abcdefghijklmnopqrst")


async def test_enrollment_needs_an_audio_sample() -> None:
    enroll = EvaVoiceEnrollmentProvider(transport=httpx.MockTransport(FakeServer()))
    with pytest.raises(ProviderError):
        await enroll.create_voice([EnrollmentSample(b"v", "video/webm")], label="x")


async def test_missing_key_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACE_SERVER_API_KEY")
    tts = EvaVoiceTTSProvider(transport=httpx.MockTransport(FakeServer()))
    with pytest.raises(ProviderError, match="FACE_SERVER_API_KEY"):
        async for _ in tts.synthesize(_feed("Selam."), TTSRequest(voice_id="v", language="tr")):
            pass


def test_registered_as_network_adapters() -> None:
    assert "eva_voice" in registered_adapters("tts")
    assert "eva_voice" not in registered_adapters("tts", offline_only=True)
    assert isinstance(
        create_adapter("voice_enrollment", "eva_voice", api_url="http://gpu"),
        EvaVoiceEnrollmentProvider,
    )


async def test_warm_voice_reads_one_sentence_with_the_new_voice() -> None:
    seen: list[dict[str, Any]] = []

    def server(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/tts"
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=b"\x00\x00" * 100)

    voices = EvaVoiceEnrollmentProvider(transport=httpx.MockTransport(server))
    await voices.warm_voice("v_abc")
    assert seen and seen[0]["voice_id"] == "v_abc" and seen[0]["text"]

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(ProviderError):
        await EvaVoiceEnrollmentProvider(transport=httpx.MockTransport(down)).warm_voice("v_abc")
