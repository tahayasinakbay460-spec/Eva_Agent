"""Nano-vLLM ses motoru köprüsü (GPU'suz: sahte havuzla) ve motor seçimi."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from eva_face.voice import MockVoiceEngine, VoiceEngine, load_engine
from eva_face.voice_nano import NanoVoxCPMEngine


class FakePool:
    def __init__(self, chunks: int = 3, delay: float = 0.0) -> None:
        self.chunks = chunks
        self.delay = delay
        self.encoded: list[bytes] = []
        self.calls: list[dict[str, Any]] = []
        self.closed_early = 0
        self.stopped = False

    async def wait_for_ready(self) -> None:
        await asyncio.sleep(0)

    async def get_model_info(self) -> dict[str, int]:
        return {"sample_rate": 48_000}

    async def encode_latents(self, wav: bytes, wav_format: str) -> bytes:
        self.encoded.append(wav)
        return b"latents:" + wav[:4]

    async def generate(
        self, target_text: str, *, cfg_value: float, ref_audio_latents: bytes | None
    ) -> AsyncIterator[np.ndarray]:
        self.calls.append({"text": target_text, "ref": ref_audio_latents})
        finished = False
        try:
            for i in range(self.chunks):
                await asyncio.sleep(self.delay)
                yield np.full(10, i, dtype=np.float32)
            finished = True
        finally:
            if not finished:
                self.closed_early += 1

    async def stop(self) -> None:
        self.stopped = True


def _engine(pool: FakePool) -> NanoVoxCPMEngine:
    return NanoVoxCPMEngine(make_pool=lambda: pool, warm_up=False)


def test_warm_up_runs_design_and_clone_once() -> None:
    """Açılış ısınması: bir tarif cümlesi, üretilen sesten bir klon örneği, bir klon cümlesi."""
    pool = FakePool()
    engine = NanoVoxCPMEngine(make_pool=lambda: pool, warm_up=True)
    try:
        assert len(pool.encoded) == 1
        assert pool.encoded[0][:4] == b"RIFF"
        assert [c["ref"] is None for c in pool.calls] == [True, False]
    finally:
        engine.close()


def test_streams_all_chunks_and_reads_sample_rate() -> None:
    pool = FakePool(chunks=3)
    engine = _engine(pool)
    try:
        assert engine.sample_rate == 48_000
        chunks = list(engine.stream("  merhaba   dünya ", None, lambda: False))
        assert [int(c[0]) for c in chunks] == [0, 1, 2]
        assert pool.calls == [{"text": "merhaba dünya", "ref": None}]
    finally:
        engine.close()
    assert pool.stopped


def test_reference_is_encoded_once_and_forgotten(tmp_path: Path) -> None:
    ref = tmp_path / "v.wav"
    ref.write_bytes(b"RIFFdata")
    pool = FakePool(chunks=1)
    engine = _engine(pool)
    try:
        for _ in range(3):
            list(engine.stream("selam", str(ref), lambda: False))
        assert len(pool.encoded) == 1
        assert pool.calls[0]["ref"] == b"latents:RIFF"
        engine.forget(str(ref))
        list(engine.stream("selam", str(ref), lambda: False))
        assert len(pool.encoded) == 2
    finally:
        engine.close()


def test_barge_in_stops_generation_early() -> None:
    pool = FakePool(chunks=50, delay=0.01)  # gerçek motor gibi parça parça
    engine = _engine(pool)
    try:
        seen = 0

        def cancelled() -> bool:
            return seen >= 2

        for _ in engine.stream("uzun bir cümle", None, cancelled):
            seen += 1
        assert seen == 2
        # Motor tarafındaki üretim de erken kapatıldı (GPU boşuna çalışmıyor).
        for _ in range(100):
            if pool.closed_early:
                break
            time.sleep(0.01)
        assert pool.closed_early == 1
    finally:
        engine.close()


def test_generation_error_reaches_caller() -> None:
    class Broken(FakePool):
        async def generate(  # type: ignore[override]
            self, target_text: str, *, cfg_value: float, ref_audio_latents: bytes | None
        ) -> AsyncIterator[np.ndarray]:
            yield np.zeros(4, dtype=np.float32)
            raise RuntimeError("gpu fell over")

    engine = _engine(Broken())
    try:
        with pytest.raises(RuntimeError):
            list(engine.stream("selam", None, lambda: False))
    finally:
        engine.close()


def _failing() -> VoiceEngine:
    raise ImportError("flash-attn is not installed")


def _mock() -> VoiceEngine:
    return MockVoiceEngine()


def test_nano_backend_falls_back_to_standard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOXCPM_BACKEND", "nano")
    engine = load_engine("voxcpm2", nano=_failing, standard=_mock)
    assert engine.name == "mock"


def test_backend_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    picked: list[str] = []

    def nano() -> VoiceEngine:
        picked.append("nano")
        return MockVoiceEngine()

    def standard() -> VoiceEngine:
        picked.append("torch")
        return MockVoiceEngine()

    loaders: dict[str, Callable[[], VoiceEngine]] = {"nano": nano, "standard": standard}
    monkeypatch.setenv("VOXCPM_BACKEND", "nano")
    load_engine("voxcpm2", **loaders)
    monkeypatch.setenv("VOXCPM_BACKEND", "torch")
    load_engine("voxcpm2", **loaders)
    monkeypatch.delenv("VOXCPM_BACKEND")
    load_engine("voxcpm2", **loaders)
    assert picked == ["nano", "torch", "torch"]


def test_chatterbox_choice() -> None:
    engine = load_engine("chatterbox", chatterbox=_mock)
    assert engine.name == "mock"
