"""Model ↔ LiveKit köprüsü: ses-görüntü eşlemesi, söz sonu, söz kesme, boşta kare."""

import asyncio

import numpy as np
from livekit import rtc
from livekit.agents.voice.avatar import AudioSegmentEnd

from eva_face.config import HEIGHT, SAMPLE_RATE, WIDTH
from eva_face.generators.mock import MockFaceModel
from eva_face.video import SAMPLES_PER_FRAME, FaceVideoGenerator


def audio(seconds: float, amplitude: int = 8000) -> rtc.AudioFrame:
    n = int(SAMPLE_RATE * seconds)
    t = np.arange(n) / SAMPLE_RATE
    pcm = (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
    return rtc.AudioFrame(pcm.tobytes(), SAMPLE_RATE, 1, n)


async def collect(gen: FaceVideoGenerator, until_end: int = 1, limit: int = 500) -> list[object]:
    out: list[object] = []
    ends = 0
    it = gen.__aiter__()
    while ends < until_end and len(out) < limit:
        item = await asyncio.wait_for(it.__anext__(), timeout=2)
        out.append(item)
        if isinstance(item, AudioSegmentEnd):
            ends += 1
    return out


async def test_every_video_frame_is_paired_with_its_audio() -> None:
    gen = FaceVideoGenerator(MockFaceModel().open(None))
    await gen.push_audio(audio(0.5))  # 0,5 sn = 12,5 kare
    await gen.push_audio(AudioSegmentEnd())
    items = await collect(gen)

    videos = [i for i in items if isinstance(i, rtc.VideoFrame)]
    audios = [i for i in items if isinstance(i, rtc.AudioFrame)]
    assert isinstance(items[-1], AudioSegmentEnd)
    assert all(v.width == WIDTH and v.height == HEIGHT for v in videos)
    assert all(a.samples_per_channel == SAMPLES_PER_FRAME for a in audios)
    # Bütün ses çalınır (son yarım kare sessizlikle tamamlanır).
    assert sum(a.samples_per_channel for a in audios) >= SAMPLE_RATE * 0.5
    assert len(videos) == 13
    assert len(audios) == 13


async def test_idle_frames_when_silent() -> None:
    gen = FaceVideoGenerator(MockFaceModel().open(None))
    it = gen.__aiter__()
    first = await asyncio.wait_for(it.__anext__(), timeout=1)
    assert isinstance(first, rtc.VideoFrame)


async def test_clear_buffer_drops_pending_audio() -> None:
    gen = FaceVideoGenerator(MockFaceModel().open(None))
    await gen.push_audio(audio(2.0))
    gen.clear_buffer()  # kullanıcı söze girdi
    await gen.push_audio(audio(0.2))
    await gen.push_audio(AudioSegmentEnd())
    items = await collect(gen)
    audios = [i for i in items if isinstance(i, rtc.AudioFrame)]
    # Yalnızca kesmeden sonraki 0,2 sn çalınır (5 kare).
    assert len(audios) == 5


async def test_mouth_moves_with_loud_audio() -> None:
    stream = MockFaceModel().open(None)
    quiet = stream.push_audio(np.zeros(SAMPLES_PER_FRAME, dtype=np.int16))[0]
    loud = stream.push_audio(np.full(SAMPLES_PER_FRAME, 12000, dtype=np.int16))[0]
    assert not np.array_equal(quiet, loud)
    assert np.array_equal(quiet, stream.idle_frame())


async def test_last_audio_time_updates() -> None:
    gen = FaceVideoGenerator(MockFaceModel().open(None))
    before = gen.last_audio_at
    await asyncio.sleep(0.05)  # Windows'ta saat çözünürlüğü ~15 ms
    await gen.push_audio(audio(0.04))
    assert gen.last_audio_at > before
