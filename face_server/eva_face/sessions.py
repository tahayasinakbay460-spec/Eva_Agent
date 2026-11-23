"""Görüşme oturumları: odaya katıl, yüzü yayınla, süre dolunca ya da istenince çık.

Backend her görüşme için bir oturum açar ve bize kendi ürettiği kısa ömürlü oda token'ını
verir (bizde LiveKit anahtarı yok). Token "eva-avatar" kimliğiyle ve ajan adına yayın yapan
katılımcı olarak işaretlidir; sesi o ajandan (``lk.publish_on_behalf``) alırız.
"""

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from livekit import rtc
from livekit.agents.voice.avatar import AvatarOptions, AvatarRunner, DataStreamAudioReceiver
from PIL import Image

from eva_face.config import AV_BUFFER_MS, FPS, HEIGHT, IDLE_MOTION, SAMPLE_RATE, WIDTH, Settings
from eva_face.generators import FaceModel
from eva_face.video import FaceVideoGenerator

log = logging.getLogger("eva_face.sessions")

PUBLISH_ON_BEHALF = "lk.publish_on_behalf"


class CapacityFullError(Exception):
    """Aynı anda görüşme sınırı dolu."""


@dataclass(frozen=True, slots=True)
class SessionRequest:
    livekit_url: str
    livekit_token: str
    idle_timeout_s: int
    max_duration_s: int
    image: Image.Image | None = None


class Running(Protocol):
    """Odaya bağlanmış, yüz yayınlayan bir oturum (testlerde sahtesi kullanılır)."""

    def last_audio_at(self) -> float: ...

    async def wait_closed(self) -> None:
        """Oda kapanınca / ajan çıkınca döner."""
        ...

    async def aclose(self) -> None: ...


Connector = Callable[[SessionRequest, FaceModel], Awaitable[Running]]


@dataclass
class _Session:
    id: str
    running: Running
    task: asyncio.Task[None] | None = None
    closed: asyncio.Event = field(default_factory=asyncio.Event)


class SessionManager:
    def __init__(
        self, settings: Settings, model: FaceModel, connect: Connector | None = None
    ) -> None:
        self._settings = settings
        self._model = model
        self._connect = connect or connect_livekit
        self._sessions: dict[str, _Session] = {}
        self._starting = 0
        self._lock = asyncio.Lock()

    @property
    def active(self) -> int:
        return len(self._sessions)

    async def start(self, request: SessionRequest) -> str:
        async with self._lock:
            if len(self._sessions) + self._starting >= self._settings.max_sessions:
                raise CapacityFullError
            self._starting += 1
        try:
            running = await self._connect(request, self._model)
        finally:
            self._starting -= 1
        session = _Session(id=secrets.token_urlsafe(12), running=running)
        self._sessions[session.id] = session
        session.task = asyncio.create_task(self._watch(session, request))
        log.info("face session started", extra={"active": self.active})
        return session.id

    async def _watch(self, session: _Session, request: SessionRequest) -> None:
        """Oturumu şu üç durumdan biri olunca kapatır: oda kapandı, süre doldu, boşta kaldı."""
        idle = min(request.idle_timeout_s, self._settings.max_idle_timeout_s)
        deadline = time.monotonic() + min(request.max_duration_s, self._settings.max_duration_s)
        closed = asyncio.create_task(session.running.wait_closed())
        try:
            while not closed.done():
                now = time.monotonic()
                if now >= deadline:
                    reason = "max_duration"
                    break
                if now - session.running.last_audio_at() >= idle:
                    reason = "idle"
                    break
                await asyncio.wait({closed}, timeout=1.0)
            else:
                reason = "room_closed"
            log.info("face session ending (reason=%s)", reason)
        finally:
            closed.cancel()
            await self._close(session)

    async def terminate(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        if session.task is not None:
            session.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await session.task
        await self._close(session)
        return True

    async def _close(self, session: _Session) -> None:
        if session.closed.is_set():
            return
        session.closed.set()
        self._sessions.pop(session.id, None)
        with contextlib.suppress(Exception):
            await session.running.aclose()
        log.info("face session closed", extra={"active": self.active})

    async def aclose(self) -> None:
        for session_id in list(self._sessions):
            await self.terminate(session_id)


class LiveKitSession:
    """Gerçek oturum: LiveKit odasında ``AvatarRunner`` çalıştırır."""

    def __init__(self, room: rtc.Room, runner: AvatarRunner, generator: FaceVideoGenerator) -> None:
        self._room = room
        self._runner = runner
        self._generator = generator
        self._closed = asyncio.Event()
        room.on("disconnected", lambda *_: self._closed.set())
        # Ajan (sesi yollayan) odadan çıkınca bizim de işimiz biter.
        self._sender: str | None = None

    def watch_sender(self, identity: str) -> None:
        self._sender = identity

        def on_left(participant: rtc.RemoteParticipant) -> None:
            if participant.identity == identity:
                self._closed.set()

        self._room.on("participant_disconnected", on_left)

    def last_audio_at(self) -> float:
        # Boşta kalma sınırı ajan çökerse yüzün odada asılı kalmaması içindir. Ajan odadayken
        # EVA'nın susması (kullanıcı konuşuyor, düşünüyor) boşta sayılmaz; yoksa 60 sn sessizlikte
        # yüz odadan çıkıyordu. Ajan çıkınca oturum zaten ``watch_sender`` ile kapanır.
        if self._sender is not None and self._sender in self._room.remote_participants:
            return time.monotonic()
        return self._generator.last_audio_at

    async def wait_closed(self) -> None:
        await self._closed.wait()

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self._runner.aclose()
        with contextlib.suppress(Exception):
            # Modelin bu görüşme için tuttuğu kaynaklar (GPU belleği) bırakılsın.
            await asyncio.to_thread(self._generator.close_stream)
        await self._room.disconnect()


async def connect_livekit(request: SessionRequest, model: FaceModel) -> LiveKitSession:
    stream = await asyncio.to_thread(model.open, request.image)
    room = rtc.Room()
    await room.connect(request.livekit_url, request.livekit_token)
    try:
        sender = room.local_participant.attributes.get(PUBLISH_ON_BEHALF) or None
        generator = FaceVideoGenerator(stream, idle_motion=IDLE_MOTION)
        runner = AvatarRunner(
            room,
            audio_recv=DataStreamAudioReceiver(room, sender_identity=sender),
            video_gen=generator,
            options=AvatarOptions(
                video_width=WIDTH,
                video_height=HEIGHT,
                video_fps=FPS,
                audio_sample_rate=SAMPLE_RATE,
                audio_channels=1,
            ),
            # Resmî parametre (alt çizgili ama kurucuda belgeli); bkz. config.AV_BUFFER_MS.
            _queue_size_ms=AV_BUFFER_MS,
        )
        session = LiveKitSession(room, runner, generator)
        if sender:
            session.watch_sender(sender)
        # Ajanın odada olmasını bekler (ajan bizi zaten odadayken çağırır; uzun sürmez).
        await asyncio.wait_for(runner.start(), timeout=15)
    except BaseException:
        await room.disconnect()
        raise
    return session
