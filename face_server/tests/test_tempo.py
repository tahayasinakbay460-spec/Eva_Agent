"""Konuşma temposu (WSOLA): uzunluk değişir, ses perdesi aynı kalır, akış tek seferlikle aynı."""

import numpy as np
import pytest

from eva_face.tempo import TimeStretch

RATE = 24_000


def _tone(freq: float, seconds: float) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _pitch(audio: np.ndarray) -> float:
    spectrum = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    return float(np.argmax(spectrum) * RATE / len(audio))


def _run(stretch: TimeStretch, audio: np.ndarray, chunk: int) -> np.ndarray:
    parts = [stretch.push(audio[i : i + chunk]) for i in range(0, len(audio), chunk)]
    return np.concatenate([*parts, stretch.flush()])


@pytest.mark.parametrize("speed", [0.85, 0.92, 1.1])
def test_length_follows_speed_and_pitch_stays(speed: float) -> None:
    audio = _tone(220.0, 2.0)
    out = _run(TimeStretch(RATE, speed), audio, chunk=4000)
    assert len(out) == round(len(audio) / speed)
    middle = out[len(out) // 4 : 3 * len(out) // 4]
    assert abs(_pitch(middle) - 220.0) < 3.0
    # Dalga kopmuyor: genlik bindirme yerlerinde çökmüyor.
    assert np.abs(middle).max() > 0.45


def test_streaming_matches_single_push() -> None:
    audio = _tone(180.0, 1.0) + 0.1 * _tone(530.0, 1.0)
    whole = _run(TimeStretch(RATE, 0.9), audio, chunk=len(audio))
    small = _run(TimeStretch(RATE, 0.9), audio, chunk=480)
    assert np.allclose(whole, small, atol=1e-5)


def test_speed_one_is_passthrough() -> None:
    audio = _tone(200.0, 0.3)
    stretch = TimeStretch(RATE, 1.0)
    assert np.array_equal(stretch.push(audio), audio)
    assert len(stretch.flush()) == 0


def test_first_output_comes_early() -> None:
    """Akışta ilk ses beklemeden çıkar (~30 ms pencere + arama payı)."""
    stretch = TimeStretch(RATE, 0.9)
    first = stretch.push(_tone(200.0, 0.1))
    assert len(first) > 0
