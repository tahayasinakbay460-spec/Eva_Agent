"""Ses uçları (sahte motorla, GPU'suz): kimlik, kayıt ekle/sil, akışlı ses, tasarım sesi."""

import io
import os
import wave
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi import HTTPException

from eva_face.api import create_app
from eva_face.config import Settings
from eva_face.generators.mock import MockFaceModel
from eva_face.voice import MockVoiceEngine, VoiceStore, design_file
from tests.test_api import KEY, FakeConnector

AUTH = {"Authorization": f"Bearer {KEY}"}


def _wav(seconds: float, rate: int = 16_000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.zeros(int(seconds * rate), dtype="<i2").tobytes())
    return out.getvalue()


def _passthrough(data: bytes) -> bytes:
    # Testte ffmpeg yok: gelen WAV olduğu gibi kabul edilir.
    if not data.startswith(b"RIFF"):
        raise HTTPException(415, "unsupported_audio")
    return data


@pytest.fixture(autouse=True)
def _no_style(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tempo tarifi metni, yavaşlatma sesi uzatır; uzunluk ölçen testler sade çalışsın.
    monkeypatch.setenv("VOXCPM_STYLE", "")
    monkeypatch.setenv("FACE_VOICE_SPEED", "1")


@pytest.fixture
def store(tmp_path: Path) -> VoiceStore:
    return VoiceStore(tmp_path / "voices", decode=_passthrough)


@pytest.fixture
async def client(store: VoiceStore) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        Settings(api_key=KEY),
        MockFaceModel(),
        FakeConnector(),
        voice_engine=MockVoiceEngine(),
        voice_store=store,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://face") as c:
            yield c


async def _add(client: httpx.AsyncClient, data: bytes) -> httpx.Response:
    return await client.post("/voices", headers=AUTH, files={"sample": ("s.wav", data)})


async def test_voice_endpoints_need_the_key(client: httpx.AsyncClient) -> None:
    assert (await client.post("/voices", files={"sample": ("s.wav", _wav(5))})).status_code == 401
    r = await client.post("/tts", json={"text": "selam", "voice_id": "design:x"})
    assert r.status_code == 401
    assert (await client.delete("/voices/v_abc")).status_code == 401


async def test_clone_speak_and_delete(client: httpx.AsyncClient, store: VoiceStore) -> None:
    r = await _add(client, _wav(5))
    assert r.status_code == 201, r.text
    voice_id = r.json()["voice_id"]
    path = store.path(voice_id)
    assert path is not None
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600, "biometric sample is private"

    r = await client.post(
        "/tts", headers=AUTH, json={"text": "Merhaba", "voice_id": voice_id, "sample_rate": 24000}
    )
    assert r.status_code == 200
    assert r.headers["x-sample-rate"] == "24000"
    # Sahte motor: harf başına 20 ms → 7 harf = 140 ms, 24 kHz, 2 bayt/örnek.
    assert len(r.content) == 7 * int(24000 * 0.02) * 2

    assert (await client.delete(f"/voices/{voice_id}", headers=AUTH)).status_code == 204
    assert store.path(voice_id) is None
    r = await client.post("/tts", headers=AUTH, json={"text": "x", "voice_id": voice_id})
    assert r.status_code == 404 and r.json()["detail"] == "voice_not_found"
    # Silme idempotent.
    assert (await client.delete(f"/voices/{voice_id}", headers=AUTH)).status_code == 204


async def test_design_voice_needs_no_sample(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/tts", headers=AUTH, json={"text": "Selam", "voice_id": "design:sıcak bir kadın sesi"}
    )
    assert r.status_code == 200 and len(r.content) > 0


async def test_bad_samples_are_rejected(client: httpx.AsyncClient) -> None:
    assert (await _add(client, b"not audio")).status_code == 415
    r = await _add(client, _wav(1))
    assert r.status_code == 422 and r.json()["detail"] == "sample_too_short"


async def test_ids_cannot_escape_the_folder(client: httpx.AsyncClient) -> None:
    r = await client.post("/tts", headers=AUTH, json={"text": "x", "voice_id": "../../etc/passwd"})
    assert r.status_code == 404


async def test_status_reports_voice_engine(client: httpx.AsyncClient) -> None:
    r = await client.get("/status", headers=AUTH)
    assert r.json()["voice"] == "mock"


def test_style_prefix_merges_design_and_pace() -> None:
    from eva_face.voice import _style_prefix

    assert _style_prefix("sıcak bir kadın sesi", "slow pace") == "(sıcak bir kadın sesi, slow pace)"
    assert _style_prefix("", "slow pace") == "(slow pace)"
    assert _style_prefix("", "") == ""


async def test_pace_style_is_prepended(monkeypatch: pytest.MonkeyPatch, store: VoiceStore) -> None:
    monkeypatch.setenv("VOXCPM_STYLE", "slow")
    app = create_app(
        Settings(api_key=KEY),
        MockFaceModel(),
        FakeConnector(),
        voice_engine=MockVoiceEngine(),
        voice_store=store,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://face") as c:
            body = {"text": "Merhaba", "voice_id": "design:x"}
            r = await c.post("/tts", headers=AUTH, json=body)
    # "(x, slow)Merhaba" = 16 harf, harf başına 20 ms, 16 kHz, 2 bayt/örnek.
    assert len(r.content) == 16 * int(16000 * 0.02) * 2


class _RecordingEngine(MockVoiceEngine):
    def __init__(self) -> None:
        self.forgotten: list[str] = []

    def forget(self, reference_path: str) -> None:
        self.forgotten.append(reference_path)


async def _app_client(
    store: VoiceStore, engine: MockVoiceEngine
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        Settings(api_key=KEY),
        MockFaceModel(),
        FakeConnector(),
        voice_engine=engine,
        voice_store=store,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://face") as c:
            yield c


async def test_slower_speed_makes_longer_audio(
    monkeypatch: pytest.MonkeyPatch, store: VoiceStore
) -> None:
    body = {"text": "Merhaba dostum", "voice_id": "design:x"}
    lengths = []
    for speed in ("1", "0.8"):
        monkeypatch.setenv("FACE_VOICE_SPEED", speed)
        async for c in _app_client(store, MockVoiceEngine()):
            r = await c.post("/tts", headers=AUTH, json=body)
            assert r.status_code == 200
            lengths.append(len(r.content))
    assert lengths[1] == pytest.approx(lengths[0] / 0.8, abs=4)


async def test_deleting_a_voice_drops_the_engine_cache(store: VoiceStore) -> None:
    engine = _RecordingEngine()
    async for c in _app_client(store, engine):
        r = await c.post(
            "/voices", headers=AUTH, files={"sample": ("s.wav", _wav(4.0), "audio/wav")}
        )
        voice_id = r.json()["voice_id"]
        path = str(store.path(voice_id))
        assert (await c.delete(f"/voices/{voice_id}", headers=AUTH)).status_code == 204
    assert engine.forgotten == [path]


async def test_engine_without_style_clones_the_design_sample(store: VoiceStore) -> None:
    """Tarifi anlamayan motor (Chatterbox) tarifi okumaz; hazır kaydı klonlar."""
    calls: list[tuple[str, str | None]] = []

    class Engine(MockVoiceEngine):
        reads_style = False

        def stream(
            self, text: str, reference_path: str | None, cancelled: Callable[[], bool]
        ) -> Iterator[np.ndarray]:
            calls.append((text, reference_path))
            return super().stream(text, reference_path, cancelled)

    sample = store.root / "tarif" / design_file("genç kadın")
    sample.parent.mkdir()
    sample.write_bytes(_wav(5))
    async for c in _app_client(store, Engine()):
        for design in ("genç kadın", "bilinmeyen"):
            body = {"text": "Selam", "voice_id": f"design:{design}"}
            assert (await c.post("/tts", headers=AUTH, json=body)).status_code == 200
    assert calls == [("Selam", str(sample)), ("Selam", None)]
