"""AVTR-1 ve Ditto akışlarının kare sayımı (sahte modellerle, GPU'suz).

Video döngüsü her kareyi sırayla 640 örneklik sesle eşler; bu yüzden bir sözün kare sayısı
sesinkiyle tutmalı, söz kesilince eski kareler yeni söze karışmamalı.
"""

import queue
import threading
from typing import Any

import numpy as np

from eva_face.generators import ditto
from eva_face.generators.windowed import SAMPLES_PER_FRAME, TAIL_FRAMES, WindowedAudio

STEP, WINDOW, PER_STEP = 3200, 6480, 5


def _speech(frames: int) -> np.ndarray:
    return np.full(frames * SAMPLES_PER_FRAME, 1000, dtype=np.int16)


def _windowed() -> tuple[WindowedAudio, list[np.ndarray]]:
    seen: list[np.ndarray] = []

    def generate(window: np.ndarray) -> list[Any]:
        assert len(window) == WINDOW
        seen.append(window)
        return [np.zeros((2, 2, 4), np.uint8)] * PER_STEP

    return WindowedAudio(
        step=STEP, window=WINDOW, frames_per_step=PER_STEP, generate=generate
    ), seen


def test_lookahead_then_flush_matches_the_speech_length() -> None:
    audio, seen = _windowed()
    frames = audio.push(_speech(12))  # 7680 örnek: yalnızca ilk pencere dolu
    assert len(frames) == 5 and len(seen) == 1
    tail = audio.flush()
    # Kalan 7 kare gerçek ses + ağız kapanışı.
    assert len(frames) + len(tail) == 12 + TAIL_FRAMES
    assert audio.pending == 0


def test_silence_is_generated_without_waiting() -> None:
    audio, _ = _windowed()
    assert len(audio.silence(24 * SAMPLES_PER_FRAME)) == 24
    assert audio.pending == 0


class FakeSDK:
    """Ditto'nun StreamSDK'sı gibi: kareleri ayrı iş parçacığında, gecikmeli verir."""

    delay_frames = 15  # model içeride ~3 adım ses biriktiriyor

    def __init__(self, cfg: str, data: str) -> None:
        self.writer: Any = None
        self._q: queue.Queue[int | None] = queue.Queue()
        self.fed = 0

    def setup(self, source: str, out: str, **kwargs: Any) -> None:
        self.writer = None
        self._t = threading.Thread(target=self._work, daemon=True)
        self._t.start()

    def setup_Nd(self, N_d: int, **kwargs: Any) -> None:  # noqa: N802, N803 - yazarların adı
        pass

    def run_chunk(self, chunk: np.ndarray, chunksize: tuple[int, int, int]) -> None:
        assert len(chunk) == ditto.WINDOW
        for _ in range(chunksize[1]):
            self._q.put(int(np.abs(chunk).max() > 0))

    def _work(self) -> None:
        held: list[int] = []
        while (item := self._q.get()) is not None:
            held.append(item)
            if len(held) > self.delay_frames:
                v = held.pop(0)
                self.writer(np.full((4, 4, 3), 255 * v, np.uint8), fmt="rgb")

    def close(self) -> None:
        self._q.put(None)
        self._t.join()


class FakeModel:
    _sdk_cls = FakeSDK
    _cfg = _data = ""

    def __init__(self, tmp: str) -> None:
        self._tmp = tmp


def _stream(tmp_path: Any) -> ditto.DittoStream:
    from PIL import Image

    return ditto.DittoStream(FakeModel(str(tmp_path)), Image.new("RGB", (8, 8)))  # type: ignore[arg-type]


def test_ditto_flush_returns_every_frame_of_the_speech(tmp_path: Any) -> None:
    s = _stream(tmp_path)
    got = s.push_audio(_speech(20))
    got += s.flush()
    assert len(got) == 20 + TAIL_FRAMES
    s.close()


def test_ditto_interrupted_frames_do_not_leak_into_the_next_turn(tmp_path: Any) -> None:
    s = _stream(tmp_path)
    s.push_audio(_speech(30))  # çoğu kare hâlâ "yolda"
    s.reset()  # söz kesildi
    quiet = np.zeros(10 * SAMPLES_PER_FRAME, np.int16)
    got = s.push_audio(quiet) + s.flush()
    assert len(got) == 10 + TAIL_FRAMES
    # Kesilen sözün (parlak) kareleri yeni söze karışmadı.
    assert all(int(f[0, 0, 0]) == 0 for f in got)
    s.close()
