"""Görüşmeyi uçtan uca ölçer: "Ara"ya basıldığı andan EVA'nın ilk sesine ve konuşma turlarına kadar.

Tarayıcının yaptığını yapar: dev-login → ``POST /voice/calls`` → LiveKit odasına katıl → mikrofon
yayınla → ajanın odaya girmesini, "dinliyorum" durumuna geçmesini ve ilk sesini (selam) bekle.
``--speech`` verilirse selam bitince o sesi mikrofondan "konuşur" ve sustuktan sonra EVA'nın
cevabının ilk sesine kadar geçen süreyi ölçer (kullanıcının hissettiği gecikme).
Ajan (``python -m eva_realtime dev``) ve API açık olmalı.

    cd realtime
    uv run python scripts/measure_call.py --runs 3
    uv run python scripts/measure_call.py --runs 3 --speech scripts/speech_tr.pcm --turns 2

Konuşma sesi (24 kHz, 16 bit mono PCM): ``cd backend && uv run python scripts/bench_voice.py
--save-speech ../realtime/scripts/speech_tr.pcm``.

Sağlayıcı ücreti: ajan hangi sağlayıcılarla açıldıysa onlar kullanılır. Ücretsiz ölçüm için ajanı
ve API'yi sahte sağlayıcılarla aç (bkz. GECMIS.md).
"""

import argparse
import asyncio
import statistics
import time
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from livekit import rtc

MIC_RATE = 24_000
FRAME_MS = 20
LOUD = 300  # bu genliğin üstü "ses var" (sessizlik ve kodlama gürültüsü altında kalır)
QUIET_AFTER_S = 1.2  # EVA bu kadar susunca sözü bitmiş sayılır


@dataclass
class Timeline:
    """Her olayın "Ara"ya basıldıktan sonraki zamanı (ms)."""

    t0: float = field(default_factory=time.perf_counter)
    marks: dict[str, float] = field(default_factory=dict)
    loud: list[float] = field(default_factory=list)  # EVA'nın sesli karelerinin zamanları
    turns: list[float] = field(default_factory=list)  # sustuktan sonra cevabın ilk sesi (ms)

    def now(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def mark(self, name: str) -> None:
        self.marks.setdefault(name, self.now())


ORDER = (
    "api_call_created",
    "room_connected",
    "agent_joined",
    "agent_listening",
    "first_audio",
)


def _frames(pcm: bytes) -> list[rtc.AudioFrame]:
    step = MIC_RATE * FRAME_MS // 1000
    out = []
    for i in range(0, len(pcm) // 2, step):
        chunk = pcm[i * 2 : (i + step) * 2]
        chunk += b"\x00" * (step * 2 - len(chunk))
        out.append(rtc.AudioFrame(chunk, MIC_RATE, 1, step))
    return out


class Mic:
    """Sürekli sessizlik yayınlar; ``say`` çağrılınca araya konuşmayı koyar."""

    def __init__(self) -> None:
        self.source = rtc.AudioSource(MIC_RATE, 1, queue_size_ms=100)
        self._silence = _frames(b"\x00\x00" * (MIC_RATE * FRAME_MS // 1000))[0]
        self._speech: list[rtc.AudioFrame] = []
        self._spoken = asyncio.Event()

    async def run(self) -> None:
        while True:
            if self._speech:
                await self.source.capture_frame(self._speech.pop(0))
                if not self._speech:
                    await self.source.wait_for_playout()
                    self._spoken.set()
            else:
                await self.source.capture_frame(self._silence)

    async def say(self, pcm: bytes) -> None:
        self._spoken.clear()
        self._speech = _frames(pcm)
        await self._spoken.wait()


async def _watch_audio(track: rtc.Track, timeline: Timeline) -> None:
    stream = rtc.AudioStream(track)
    try:
        async for event in stream:
            samples = np.frombuffer(event.frame.data, dtype=np.int16)
            if samples.size and int(np.abs(samples).max()) > LOUD:
                timeline.loud.append(timeline.now())
                timeline.mark("first_audio")
    finally:
        await stream.aclose()


async def _until(condition: Any, timeout_s: float) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if condition():
            return True
        await asyncio.sleep(0.02)
    return False


async def _wait_quiet(timeline: Timeline, timeout_s: float) -> None:
    """EVA'nın sözü bitene (QUIET_AFTER_S boyunca ses yok) kadar bekle."""
    await _until(
        lambda: timeline.loud and timeline.now() - timeline.loud[-1] > QUIET_AFTER_S * 1000,
        timeout_s,
    )


async def one_call(
    client: httpx.AsyncClient, timeout_s: float, speech: bytes | None, turns: int
) -> Timeline:
    timeline = Timeline()
    response = await client.post("/voice/calls", json={"mode": "voice"})
    response.raise_for_status()
    call = response.json()
    timeline.mark("api_call_created")

    room = rtc.Room()
    tasks: set[asyncio.Task[None]] = set()

    def spawn(coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @room.on("participant_connected")
    def _joined(participant: rtc.RemoteParticipant) -> None:
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            timeline.mark("agent_joined")

    @room.on("participant_attributes_changed")
    def _attrs(changed: dict[str, str], participant: rtc.Participant) -> None:
        if participant.attributes.get("lk.agent.state") == "listening":
            timeline.mark("agent_listening")

    @room.on("track_subscribed")
    def _track(track: rtc.Track, *_: object) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            spawn(_watch_audio(track, timeline))

    mic = Mic()
    try:
        await room.connect(call["livekit_url"], call["token"])
        timeline.mark("room_connected")
        for participant in room.remote_participants.values():
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                timeline.mark("agent_joined")
        track = rtc.LocalAudioTrack.create_audio_track("mic", mic.source)
        await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )
        spawn(mic.run())

        if await _until(lambda: "first_audio" in timeline.marks, timeout_s) and speech:
            for _ in range(turns):
                await _wait_quiet(timeline, 30)
                await mic.say(speech)
                ended = timeline.now()
                heard = await _until(
                    lambda ended=ended: any(t > ended for t in timeline.loud), timeout_s
                )
                if heard:
                    timeline.turns.append(next(t for t in timeline.loud if t > ended) - ended)
    finally:
        for task in list(tasks):
            task.cancel()
        await room.disconnect()
        await client.post(f"/voice/calls/{call['call_id']}/end")
    return timeline


def summary(name: str, values: list[float], total: int) -> None:
    if not values:
        print(f"{name}: hiç ölçülemedi")
        return
    print(
        f"{name} (ms): en iyi {min(values):.0f}  ortanca {statistics.median(values):.0f}  "
        f"en kötü {max(values):.0f}  ({len(values)}/{total})"
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--pause", type=float, default=4.0, help="aramalar arası bekleme (sn)")
    parser.add_argument("--timeout", type=float, default=45.0)
    parser.add_argument("--speech", type=Path, help="konuşulacak ses (24 kHz 16 bit mono PCM)")
    parser.add_argument("--turns", type=int, default=2, help="arama başına konuşma turu")
    parser.add_argument("--handle", default="olcum-botu", help="hangi hesapla aranacak (dev)")
    args = parser.parse_args()
    speech = args.speech.read_bytes() if args.speech else None

    async with httpx.AsyncClient(base_url=args.api, timeout=30) as client:
        login = await client.post(
            "/auth/dev-login", json={"handle": args.handle, "display_name": "Ölçüm"}
        )
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        client.cookies.clear()  # çerez varsa CSRF ister; ölçüm Bearer ile gider

        results: list[Timeline] = []
        for i in range(args.runs):
            timeline = await one_call(client, args.timeout, speech, args.turns)
            results.append(timeline)
            row = "  ".join(
                f"{name}={timeline.marks[name]:6.0f}" if name in timeline.marks else f"{name}=  —"
                for name in ORDER
            )
            turns = " ".join(f"{t:.0f}" for t in timeline.turns) or "—"
            print(f"arama {i + 1}: {row}  turlar={turns}", flush=True)
            if i + 1 < args.runs:
                await asyncio.sleep(args.pause)

    summary(
        "selamın ilk sesi",
        [t.marks["first_audio"] for t in results if "first_audio" in t.marks],
        len(results),
    )
    if speech:
        summary(
            "sustuktan sonra cevabın ilk sesi",
            [t for r in results for t in r.turns],
            len(results) * args.turns,
        )


if __name__ == "__main__":
    asyncio.run(main())
