"""Görüşmeye katılma süresini uçtan uca ölçer: "Ara"ya basıldığı andan EVA'nın ilk sesine kadar.

Tarayıcının yaptığını yapar: dev-login → ``POST /voice/calls`` → LiveKit odasına katıl → sessiz
mikrofon yayınla → ajanın odaya girmesini, "dinliyorum" durumuna geçmesini ve ilk sesini bekle.
Her aşamanın süresini yazar. Ajan (``python -m eva_realtime dev``) ve API açık olmalı.

    cd realtime
    uv run python scripts/measure_call.py --api http://localhost:8000 --runs 3

Sağlayıcı ücreti: ajan hangi sağlayıcılarla açıldıysa onlar kullanılır (açılış selamı = bir LLM
cevabı + TTS). Ücretsiz ölçüm için ajanı ve API'yi sahte sağlayıcılarla aç (bkz. GECMIS.md).
"""

import argparse
import asyncio
import statistics
import time
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

import httpx
from livekit import rtc

SILENCE_RATE = 48_000
SILENCE_MS = 20


@dataclass
class Timeline:
    """Her olayın "Ara"ya basıldıktan sonraki zamanı (ms)."""

    t0: float = field(default_factory=time.perf_counter)
    marks: dict[str, float] = field(default_factory=dict)

    def mark(self, name: str) -> None:
        self.marks.setdefault(name, (time.perf_counter() - self.t0) * 1000)


ORDER = (
    "api_call_created",
    "room_connected",
    "agent_joined",
    "agent_listening",
    "agent_speaking",
    "first_audio",
)


async def _silence(source: rtc.AudioSource, stop: asyncio.Event) -> None:
    samples = SILENCE_RATE * SILENCE_MS // 1000
    frame = rtc.AudioFrame(b"\x00\x00" * samples, SILENCE_RATE, 1, samples)
    while not stop.is_set():
        await source.capture_frame(frame)


async def _first_loud_frame(track: rtc.Track, timeline: Timeline, done: asyncio.Event) -> None:
    stream = rtc.AudioStream(track)
    try:
        async for event in stream:
            if any(event.frame.data):
                timeline.mark("first_audio")
                done.set()
                return
    finally:
        await stream.aclose()


async def one_call(client: httpx.AsyncClient, timeout_s: float) -> Timeline:
    timeline = Timeline()
    response = await client.post("/voice/calls", json={"mode": "voice"})
    response.raise_for_status()
    call = response.json()
    timeline.mark("api_call_created")

    room = rtc.Room()
    done = asyncio.Event()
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
        state = participant.attributes.get("lk.agent.state")
        if state in ("listening", "speaking", "thinking"):
            timeline.mark(f"agent_{state}")

    @room.on("track_subscribed")
    def _track(track: rtc.Track, *_: object) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            spawn(_first_loud_frame(track, timeline, done))

    await room.connect(call["livekit_url"], call["token"])
    timeline.mark("room_connected")
    for participant in room.remote_participants.values():
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            timeline.mark("agent_joined")

    source = rtc.AudioSource(SILENCE_RATE, 1)
    mic = rtc.LocalAudioTrack.create_audio_track("mic", source)
    await room.local_participant.publish_track(
        mic, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
    )
    stop = asyncio.Event()
    spawn(_silence(source, stop))
    try:
        await asyncio.wait_for(done.wait(), timeout_s)
    except TimeoutError:
        pass
    stop.set()
    for task in list(tasks):
        task.cancel()
    await room.disconnect()
    await client.post(f"/voice/calls/{call['call_id']}/end")
    return timeline


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--pause", type=float, default=4.0, help="aramalar arası bekleme (sn)")
    parser.add_argument("--timeout", type=float, default=45.0)
    args = parser.parse_args()

    async with httpx.AsyncClient(base_url=args.api, timeout=30) as client:
        login = await client.post(
            "/auth/dev-login", json={"handle": "olcum-botu", "display_name": "Ölçüm"}
        )
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        client.cookies.clear()  # çerez varsa CSRF ister; ölçüm Bearer ile gider

        results: list[Timeline] = []
        for i in range(args.runs):
            timeline = await one_call(client, args.timeout)
            results.append(timeline)
            row = "  ".join(
                f"{name}={timeline.marks[name]:7.0f}" if name in timeline.marks else f"{name}=  —"
                for name in ORDER
            )
            print(f"arama {i + 1}: {row}", flush=True)
            if i + 1 < args.runs:
                await asyncio.sleep(args.pause)

    audio = [t.marks["first_audio"] for t in results if "first_audio" in t.marks]
    if audio:
        print(
            f"ilk ses (ms): en iyi {min(audio):.0f}  ortanca {statistics.median(audio):.0f}  "
            f"en kötü {max(audio):.0f}  ({len(audio)}/{len(results)} arama ses aldı)"
        )
    else:
        print("hiçbir aramada EVA'nın sesi gelmedi")


if __name__ == "__main__":
    asyncio.run(main())
