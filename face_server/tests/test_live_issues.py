"""Sahibin canlı denemesinde görülen iki sorunun tekrarı (2026-11-23).

1. "Işınlanma": model paket paket ve gecikmeli üretirken araya fotoğraf karesi giriyor,
   söz bitince yüz fotoğraf pozuna dönüyordu.
2. "Düşünüyor'da takılma": söz kesme mesajı, model meşgulken ağ döngüsünü bekletiyordu.
"""

import asyncio
import time
from typing import TYPE_CHECKING

import numpy as np
from livekit import rtc
from livekit.agents.voice.avatar import AudioSegmentEnd
from PIL import Image

from eva_face.config import HEIGHT, SAMPLE_RATE, WIDTH
from eva_face.generators import Frame, Pcm
from eva_face.generators.process import ProcessFaceModel
from eva_face.video import SAMPLES_PER_FRAME, FaceVideoGenerator

if TYPE_CHECKING:
    import pytest

CHUNK = 24  # FlashHead Lite gibi: 24 karelik paketler
PHOTO = 0  # fotoğraf karesinin işareti (ilk pikselin değeri)


def _frame(mark: int) -> Frame:
    f = np.zeros((HEIGHT, WIDTH, 4), dtype=np.uint8)
    f[0, 0, 0] = mark
    return f


def _mark(v: rtc.VideoFrame) -> int:
    return int(np.frombuffer(v.data, dtype=np.uint8)[0])


class ChunkyModelStream:
    """Paket paket, gecikmeli üreten sahte model (FlashHead'in davranışı)."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self._pending = 0
        self._n = 0
        self.resets = 0

    def idle_frame(self) -> Frame:
        return _frame(PHOTO)

    def _make(self, count: int) -> list[Frame]:
        time.sleep(self.delay_s)  # GPU'da üretim süresi
        out = []
        for _ in range(count):
            self._n += 1
            out.append(_frame(1 + self._n % 250))
        return out

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        self._pending += len(pcm)
        out: list[Frame] = []
        while self._pending >= CHUNK * SAMPLES_PER_FRAME:
            self._pending -= CHUNK * SAMPLES_PER_FRAME
            out += self._make(CHUNK)
        return out

    def flush(self) -> list[Frame]:
        n = -(-self._pending // SAMPLES_PER_FRAME)
        self._pending = 0
        return self._make(n) if n else []

    def reset(self) -> None:
        time.sleep(self.delay_s)
        self.resets += 1
        self._pending = 0

    def close(self) -> None:
        return None


def _audio(seconds: float) -> rtc.AudioFrame:
    n = int(SAMPLE_RATE * seconds)
    pcm = (3000 * np.sin(np.arange(n) / 10)).astype(np.int16)
    return rtc.AudioFrame(pcm.tobytes(), SAMPLE_RATE, 1, n)


async def _feed_slowly(gen: FaceVideoGenerator, seconds: float, step_s: float = 0.2) -> None:
    """TTS gibi: sesi gerçek zamandan biraz yavaş, parça parça gönderir."""
    sent = 0.0
    while sent < seconds:
        await gen.push_audio(_audio(step_s))
        sent += step_s
        await asyncio.sleep(step_s * 0.3)
    await gen.push_audio(AudioSegmentEnd())


async def test_never_falls_back_to_photo_once_talking() -> None:
    gen = FaceVideoGenerator(ChunkyModelStream(delay_s=0.05))
    it = gen.__aiter__()
    feeder = asyncio.create_task(_feed_slowly(gen, 3.0))
    marks: list[int] = []
    ended = False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        item = await asyncio.wait_for(it.__anext__(), 2)
        if isinstance(item, rtc.VideoFrame):
            marks.append(_mark(item))
            if ended and len(marks) > 20:
                break  # söz bittikten sonra bir süre daha izle
        elif isinstance(item, AudioSegmentEnd):
            ended = True
            marks_at_end = len(marks)
    await feeder
    first_model = next(i for i, m in enumerate(marks) if m != PHOTO)
    # İlk model karesinden sonra (paket beklerken de, söz bittikten sonra da) fotoğraf yok.
    assert PHOTO not in marks[first_model:]
    # Söz bitince ekranda son kare kalır.
    assert len(set(marks[marks_at_end:])) == 1


async def test_clear_buffer_does_not_wait_for_busy_model() -> None:
    stream = ChunkyModelStream(delay_s=0.5)  # model her paket ve sıfırlamada 0,5 sn meşgul
    gen = FaceVideoGenerator(stream)
    it = gen.__aiter__()
    await gen.push_audio(_audio(2.0))
    await asyncio.sleep(0.1)  # üretici modeli çalıştırıyor

    t0 = time.perf_counter()
    gen.clear_buffer()  # kullanıcı söze girdi (LiveKit RPC'si ağ döngüsünde çağrılır)
    assert time.perf_counter() - t0 < 0.01

    # Ağ döngüsü bu sırada serbest: model meşgulken bile hemen başka iş yapılabiliyor.
    t1 = time.perf_counter()
    await asyncio.sleep(0)
    assert time.perf_counter() - t1 < 0.05

    # Kesilen sözün kareleri yayına çıkmaz; yeni söz normal çalınır.
    await gen.push_audio(_audio(CHUNK / 25))
    await gen.push_audio(AudioSegmentEnd())
    audio_frames = 0
    while True:
        item = await asyncio.wait_for(it.__anext__(), 5)
        if isinstance(item, rtc.AudioFrame):
            audio_frames += 1
        if isinstance(item, AudioSegmentEnd):
            break
    assert audio_frames == CHUNK
    assert stream.resets == 1


def test_model_runs_in_separate_process() -> None:
    model = ProcessFaceModel("mock")
    try:
        assert model.name == "mock"
        stream = model.open(Image.new("RGB", (64, 64), (200, 150, 120)))
        assert stream.idle_frame().shape == (HEIGHT, WIDTH, 4)
        loud = np.full(SAMPLES_PER_FRAME * 3 + 100, 9000, dtype=np.int16)
        frames = stream.push_audio(loud)
        assert len(frames) == 3
        assert all(f.shape == (HEIGHT, WIDTH, 4) and f.dtype == np.uint8 for f in frames)
        assert len(stream.flush()) == 1  # kalan 100 örnek
        stream.reset()
        stream.close()
        # Bilinmeyen akış: hata ana sürece taşınır, süreç ayakta kalır.
        try:
            stream.push_audio(loud)
            raise AssertionError("closed stream should fail")
        except RuntimeError:
            pass
        assert len(model.open(None).push_audio(loud)) == 3
    finally:
        model.shutdown()


class _FakeRoom:
    """Yalnızca ``on`` ve ``remote_participants`` taşıyan sahte oda."""

    def __init__(self) -> None:
        self.remote_participants: dict[str, object] = {}

    def on(self, *_args: object) -> None:
        pass


def test_agent_present_silence_is_not_idle() -> None:
    """3. sorun (2026-11-23): EVA 60 sn susunca yüz odadan çıkıyordu.

    Ajan odadayken sessizlik boşta sayılmamalı; ajan çıkınca eski davranış sürer.
    """
    from eva_face.sessions import LiveKitSession

    gen = FaceVideoGenerator(ChunkyModelStream())
    gen.last_audio_at = time.monotonic() - 120  # 2 dakikadır ses yok
    room = _FakeRoom()
    session = LiveKitSession(room, runner=None, generator=gen)  # type: ignore[arg-type]
    session.watch_sender("agent-1")

    room.remote_participants["agent-1"] = object()
    assert time.monotonic() - session.last_audio_at() < 1  # ajan odada: canlı

    del room.remote_participants["agent-1"]
    assert time.monotonic() - session.last_audio_at() >= 119  # ajan yok: sessizlik sayılır


async def _play_turn(gen: FaceVideoGenerator, seconds: float) -> None:
    """Yayın gibi tüketir: kare başına 40 ms (AVSynchronizer'ın temposu), söz bitene kadar."""
    it = gen.__aiter__()
    feeder = asyncio.create_task(_feed_slowly(gen, seconds))
    while True:
        item = await asyncio.wait_for(it.__anext__(), 5)
        if isinstance(item, rtc.VideoFrame):
            await asyncio.sleep(1 / 25)
        elif isinstance(item, AudioSegmentEnd):
            break
    await feeder


def _turn_log(caplog: "pytest.LogCaptureFixture") -> str:
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("face turn")]
    assert lines, "söz sonunda istatistik loglanmalı"
    return lines[-1]


async def test_turn_stats_no_underrun_when_model_keeps_up(
    caplog: "pytest.LogCaptureFixture",
) -> None:
    """4. sorun (2026-11-23): ses kesik kesik. Model yetişiyorsa söz içinde kopma olmamalı."""
    caplog.set_level("INFO", logger="eva_face.video")
    await _play_turn(FaceVideoGenerator(ChunkyModelStream(delay_s=0.1)), 3.0)
    line = _turn_log(caplog)
    assert "underruns=0" in line, line


async def test_turn_stats_report_underruns_when_model_is_slow(
    caplog: "pytest.LogCaptureFixture",
) -> None:
    """Model gerçek zamanın gerisindeyse (paket > 0,96 sn) kopmalar sayılıp loglanır."""
    caplog.set_level("INFO", logger="eva_face.video")
    await _play_turn(FaceVideoGenerator(ChunkyModelStream(delay_s=1.3)), 3.0)
    line = _turn_log(caplog)
    assert "underruns=0" not in line, line
    assert "max_chunk_ms=" in line


async def test_frame_conversion_does_not_block_loop() -> None:
    """Paket çevirme ağ döngüsünü takmamalı (yoksa 100 ms'lik yayın tamponu boşalıyordu)."""
    gen = FaceVideoGenerator(ChunkyModelStream(delay_s=0.3))
    it = gen.__aiter__()
    await gen.push_audio(_audio(2.0))
    worst = 0.0
    for _ in range(30):  # model çalışırken döngü 20 ms'lik uykulardan zamanında uyanmalı
        t0 = time.perf_counter()
        await asyncio.sleep(0.02)
        worst = max(worst, time.perf_counter() - t0 - 0.02)
    assert worst < 0.1, worst
    await gen.push_audio(AudioSegmentEnd())
    await asyncio.wait_for(it.__anext__(), 5)


async def test_idle_motion_while_listening() -> None:
    """5. sorun (2026-11-23): EVA susarken ekranda düz fotoğraf duruyordu.

    Dinlerken model sessizlikten kare üretir; bu kareler sessiz yayınlanır (ajana "EVA konuşuyor"
    gitmez). Söz başlayınca konuşma kareleri gelir.
    """
    gen = FaceVideoGenerator(ChunkyModelStream(delay_s=0.05), idle_motion=True)
    it = gen.__aiter__()
    marks: list[int] = []
    audio_items = 0
    t_end = time.monotonic() + 1.5
    while time.monotonic() < t_end:  # kimse konuşmuyor
        item = await asyncio.wait_for(it.__anext__(), 2)
        if isinstance(item, rtc.VideoFrame):
            marks.append(_mark(item))
            await asyncio.sleep(1 / 25)
        elif isinstance(item, rtc.AudioFrame):
            audio_items += 1
    assert audio_items == 0  # dinleme kareleri sessiz
    assert len(set(marks)) > 10  # fotoğraf değil, hareket eden yüz

    # Söz başlar: ses kareleri gelir ve söz normal biter.
    await gen.push_audio(_audio(CHUNK / 25))
    await gen.push_audio(AudioSegmentEnd())
    speech_audio = 0
    while True:
        item = await asyncio.wait_for(it.__anext__(), 5)
        if isinstance(item, rtc.AudioFrame):
            speech_audio += 1
        elif isinstance(item, AudioSegmentEnd):
            break
        else:
            await asyncio.sleep(1 / 25)
    assert speech_audio == CHUNK


def test_idle_motion_is_off_by_default() -> None:
    assert FaceVideoGenerator(ChunkyModelStream())._idle_motion is False
