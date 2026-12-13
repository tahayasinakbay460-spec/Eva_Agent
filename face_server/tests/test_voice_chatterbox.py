"""Chatterbox motoru: sahte token ve çözücüyle akış, birleştirme, klon önbelleği (GPU yok)."""

import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from eva_face import voice_chatterbox as vc


class _FakeModel:
    sr = 24_000

    def __init__(self) -> None:
        self.prepared: list[str] = []
        self.conds: Any = types.SimpleNamespace(gen="default", t3="default")
        self.watermarker = types.SimpleNamespace(apply_watermark=lambda a, sample_rate: a)

    @classmethod
    def from_pretrained(cls, device: str, t3_model: str) -> "_FakeModel":
        assert (device, t3_model) == ("cuda", "v3")
        return cls()

    def prepare_conditionals(self, path: str, exaggeration: float) -> None:
        self.prepared.append(path)
        self.conds = types.SimpleNamespace(gen=path, t3=path)


class _Engine(vc.ChatterboxEngine):
    """Her harf bir token; çözücü sesi = mutlak örnek konumu (kayma olursa testte görünür)."""

    voices: list[str]

    def _accelerate(self) -> None:
        pass

    def _tokens(self, text: str, t3_cond: Any) -> Iterator[int]:
        self.__dict__.setdefault("voices", []).append(t3_cond)
        self.pulled = 0
        for _ in text:
            self.pulled += 1
            yield 1

    def _decoder(self, gen: Any) -> Callable[[list[int], bool], np.ndarray]:
        done = 0

        def decode(tokens: list[int], final: bool) -> np.ndarray:
            nonlocal done
            frames = 2 * (len(tokens) - (0 if final else vc.LOOKAHEAD))
            start = max(0, done - vc.OVERLAP_MEL) * vc.MEL_SAMPLES
            done = frames
            return np.arange(start, frames * vc.MEL_SAMPLES, dtype=np.float32)

        return decode


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Any:
    mtl = types.ModuleType("chatterbox.mtl_tts")
    mtl.ChatterboxMultilingualTTS = _FakeModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "chatterbox", types.ModuleType("chatterbox"))
    monkeypatch.setitem(sys.modules, "chatterbox.mtl_tts", mtl)
    monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))
    ta = types.ModuleType("torchaudio")
    ta.functional = types.SimpleNamespace(resample=None)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torchaudio", ta)
    return _Engine()


@pytest.mark.parametrize("n", [3, 17, 18, 19, 30, 31, 100])
def test_chunks_join_without_gap_or_repeat(engine: Any, n: int) -> None:
    audio = np.concatenate(list(engine.stream("a" * n, None, lambda: False)))
    # Son token atılır; geri kalan her örnek tam bir kez ve sırayla gelir.
    expected = np.arange((n - 1) * 2 * vc.MEL_SAMPLES, dtype=np.float32)
    np.testing.assert_allclose(audio, expected, rtol=1e-5)


def test_first_audio_before_sentence_ends(engine: Any) -> None:
    stream = engine.stream("a" * 100, None, lambda: False)
    first = next(stream)
    assert engine.pulled == 18  # 100 token'ın 18'i üretilince ses geldi
    assert len(first) == (2 * 15 - vc.OVERLAP_MEL) * vc.MEL_SAMPLES
    stream.close()
    assert not engine.lock.locked()


def test_cancel_stops_mid_sentence(engine: Any) -> None:
    stop = False
    stream = engine.stream("a" * 100, None, lambda: stop)
    next(stream)
    stop = True
    assert list(stream) == []
    assert engine.pulled == 19
    assert list(engine.stream("x", None, lambda: True)) == []


def test_clone_prepared_once_until_forgotten(engine: Any) -> None:
    engine.voices = []
    for ref in ("/v/a.wav", "/v/a.wav", None):
        list(engine.stream("merhaba", ref, lambda: False))
    assert engine._model.prepared == ["/v/a.wav"]
    assert engine.voices == ["/v/a.wav", "/v/a.wav", "default"]
    engine.forget("/v/a.wav")
    list(engine.stream("merhaba", "/v/a.wav", lambda: False))
    assert engine._model.prepared == ["/v/a.wav", "/v/a.wav"]


def test_ready_voices_are_prepared_at_startup(
    engine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "eva.wav").write_bytes(b"x")
    monkeypatch.setenv("CHATTERBOX_WARM_DIR", str(tmp_path))
    assert _Engine()._model.prepared == [str(tmp_path / "eva.wav")]


def test_token_limit_grows_with_text() -> None:
    assert vc.max_tokens("evet") == 91
    assert vc.max_tokens("a" * 2000) == 1000
