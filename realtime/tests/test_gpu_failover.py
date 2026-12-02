"""GPU görüşmede düşerse: ses yedeğe geçer, yüz yeniden açılır, görüşme kopmaz.

Ses ve yüz aynı GPU'da (kendi sunucumuz). Worker çökünce hem yüz katılımcısı odadan çıkar hem de
ses isteği hata verir. ``call_tts`` sesi yedek sağlayıcıya, ``AvatarGuard`` sesi odaya geri verip
yüzü yeniden açar. Görüşme zaten bitiyorsa boşuna yeni GPU oturumu açılmaz.
"""

import asyncio
from typing import Any

import pytest
from livekit.agents import tts

from app.providers.mock import MockTTSProvider
from eva_realtime import agent as agent_mod
from eva_realtime.adapters import EvaTTS
from eva_realtime.agent import AVATAR_ATTRIBUTE, AvatarGuard, call_tts
from eva_realtime.avatar import AVATAR_IDENTITY

USER = "user-1"


class FakeSink:
    def __init__(self, name: str, nxt: "FakeSink | None" = None) -> None:
        self.name = name
        self.next_in_chain = nxt


class FakeOutput:
    def __init__(self) -> None:
        self.tail: Any = FakeSink("room")
        self.audio = FakeSink("transcript", self.tail)

    def replace_audio_tail(self, sink: Any) -> None:
        self.tail = sink


class FakeSession:
    def __init__(self) -> None:
        self.output = FakeOutput()


class FakeParticipant:
    def __init__(self, identity: str) -> None:
        self.identity = identity


class FakeLocal:
    def __init__(self) -> None:
        self.attributes: list[str] = []

    async def set_attributes(self, attrs: dict[str, str]) -> None:
        self.attributes.append(attrs[AVATAR_ATTRIBUTE])


class FakeRoom:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.remote_participants: dict[str, Any] = {USER: object(), AVATAR_IDENTITY: object()}
        self.local_participant = FakeLocal()

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler

    def off(self, event: str, handler: Any) -> None:
        self.handlers.pop(event, None)

    def avatar_leaves(self) -> None:
        self.remote_participants.pop(AVATAR_IDENTITY, None)
        self.handlers["participant_disconnected"](FakeParticipant(AVATAR_IDENTITY))


class FakeCtx:
    def __init__(self) -> None:
        self.room = FakeRoom()


class FakeAvatar:
    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _avatar_output(monkeypatch: pytest.MonkeyPatch) -> None:
    # Gerçek çıkış LiveKit odası ister; burada hangi avatara bağlandığı yeterli.
    monkeypatch.setattr(
        agent_mod, "room_avatar_output", lambda room, avatar: FakeSink(f"avatar:{avatar.name}")
    )


async def _settle(guard: AvatarGuard) -> None:
    for _ in range(20):
        await asyncio.sleep(0)
        if guard._task is None:
            return


def _guard(
    restarts: list[FakeAvatar | None],
) -> tuple[FakeCtx, FakeSession, AvatarGuard, list[int]]:
    ctx, session = FakeCtx(), FakeSession()
    calls: list[int] = []

    async def restart() -> Any:
        calls.append(1)
        return restarts.pop(0) if restarts else None

    guard = AvatarGuard(
        ctx,  # type: ignore[arg-type]
        session,  # type: ignore[arg-type]
        FakeAvatar("ilk"),  # type: ignore[arg-type]
        restart,
        user_identity=USER,
    )
    return ctx, session, guard, calls


async def test_avatar_is_attached_at_start() -> None:
    _ctx, session, _g, _calls = _guard([])
    assert session.output.tail.name == "avatar:ilk"


async def test_gpu_drop_moves_voice_to_room_and_brings_face_back() -> None:
    ctx, session, guard, calls = _guard([FakeAvatar("yeni")])
    ctx.room.avatar_leaves()
    await _settle(guard)
    assert calls == [1]
    assert session.output.tail.name == "avatar:yeni"
    assert ctx.room.local_participant.attributes == ["reconnecting", "ready"]


async def test_face_cannot_return_call_continues_with_voice() -> None:
    ctx, session, guard, calls = _guard([None, None])
    ctx.room.avatar_leaves()
    await _settle(guard)
    assert len(calls) == AvatarGuard.MAX_RESTARTS
    assert session.output.tail.name == "room"
    assert ctx.room.local_participant.attributes == ["reconnecting", "unavailable"]


async def test_no_new_gpu_session_when_call_is_ending() -> None:
    ctx, session, guard, calls = _guard([FakeAvatar("yeni")])
    ctx.room.remote_participants.pop(USER)
    ctx.room.avatar_leaves()
    await _settle(guard)
    assert calls == []
    assert session.output.tail.name == "avatar:ilk"


async def test_close_stops_watching() -> None:
    ctx, _session, guard, calls = _guard([FakeAvatar("yeni")])
    await guard.close()
    assert "participant_disconnected" not in ctx.room.handlers
    assert calls == []


def test_call_tts_uses_backup_when_configured() -> None:
    primary = MockTTSProvider()
    assert isinstance(call_tts(primary, "v", None, None), EvaTTS)
    assert isinstance(call_tts(primary, "v", MockTTSProvider(), None), EvaTTS)
    adapter = call_tts(primary, "v", MockTTSProvider(), "yedek")
    assert isinstance(adapter, tts.FallbackAdapter)
    assert len(adapter._tts_instances) == 2
