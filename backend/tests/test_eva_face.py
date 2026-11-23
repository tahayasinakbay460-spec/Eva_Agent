"""Kendi yüz sunucumuzun adaptörü: sahte HTTP sunucusuyla, ağsız."""

import json
from email.parser import BytesParser
from email.policy import default
from typing import Any

import httpx
import pytest

from app.providers.base import (
    AvatarSessionRequest,
    EnrollmentSample,
    MediaRoom,
    ProviderError,
)
from app.providers.eva_face import EvaFaceAvatarEnrollmentProvider, EvaFaceProvider
from app.providers.registry import create_adapter, registered_adapters

ROOM = MediaRoom(url="ws://localhost:7880", token="avatar-jwt", session_id="RM_abc")
REQUEST = AvatarSessionRequest(
    avatar_id="eva", room_name="eva-room", max_duration_s=600, idle_timeout_s=60, room=ROOM
)
PHOTO = EnrollmentSample(data=b"\x89PNG\r\n\x1a\nfake", media_type="image/png")


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACE_SERVER_API_KEY", "face-key")


class FakeServer:
    def __init__(self, status: int = 201, body: Any = None, control_status: int = 200) -> None:
        self.status = status
        self.body = {"session_id": "f-1"} if body is None else body
        self.control_status = control_status
        self.calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.images: list[tuple[str, bytes]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        content_type = request.headers.get("content-type", "")
        if content_type.startswith("multipart/form-data"):
            body = self._multipart(content_type, request.content)
        else:
            body = json.loads(request.content)
        self.calls.append((request.url.path, body, dict(request.headers)))
        if request.url.path.endswith("/control"):
            return httpx.Response(self.control_status, json={"success": True})
        return httpx.Response(self.status, json=self.body)

    def _multipart(self, content_type: str, content: bytes) -> dict[str, Any]:
        raw = f"Content-Type: {content_type}\r\n\r\n".encode() + content
        message = BytesParser(policy=default).parsebytes(raw)
        body: dict[str, Any] = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True)
            assert isinstance(data, bytes)
            if name == "payload":
                body = json.loads(data)
            elif name == "image":
                self.images.append((part.get_content_type(), data))
        return body


def provider(server: FakeServer) -> EvaFaceProvider:
    return EvaFaceProvider(api_url="http://gpu:8100/", transport=httpx.MockTransport(server))


async def test_starts_face_in_our_room() -> None:
    server = FakeServer()
    session = await provider(server).start_session(REQUEST)

    assert session.session_id == "f-1"
    assert session.audio_via_room is True
    assert session.input_format.sample_rate == 16_000
    assert session.reports_playback
    [(path, body, headers)] = server.calls
    assert path == "/sessions"
    assert headers["authorization"] == "Bearer face-key"
    assert body == {
        "livekit_url": "ws://localhost:7880",
        "livekit_token": "avatar-jwt",
        "idle_timeout": 60,
        "max_duration": 600,
    }
    assert server.images == []  # fotoğraf yoksa sunucunun varsayılan yüzü


async def test_sends_users_photo_only_for_this_call() -> None:
    server = FakeServer()
    request = AvatarSessionRequest(
        avatar_id="own", room_name="r", max_duration_s=60, idle_timeout_s=30, room=ROOM, image=PHOTO
    )
    await provider(server).start_session(request)
    assert server.images == [("image/png", PHOTO.data)]


async def test_rejects_non_image_sample() -> None:
    request = AvatarSessionRequest(
        avatar_id="own",
        room_name="r",
        max_duration_s=60,
        idle_timeout_s=30,
        room=ROOM,
        image=EnrollmentSample(data=b"RIFF", media_type="audio/wav"),
    )
    with pytest.raises(ProviderError):
        await provider(FakeServer()).start_session(request)


async def test_needs_room() -> None:
    request = AvatarSessionRequest(
        avatar_id="eva", room_name="r", max_duration_s=60, idle_timeout_s=30
    )
    with pytest.raises(ProviderError):
        await provider(FakeServer()).start_session(request)


async def test_needs_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACE_SERVER_API_KEY")
    with pytest.raises(ProviderError) as err:
        await provider(FakeServer()).start_session(REQUEST)
    assert not err.value.retryable


@pytest.mark.parametrize(("status", "retryable"), [(503, True), (502, True), (401, False)])
async def test_server_errors(status: int, retryable: bool) -> None:
    server = FakeServer(status=status, body={"detail": "capacity_full"})
    with pytest.raises(ProviderError) as err:
        await provider(server).start_session(REQUEST)
    assert err.value.retryable is retryable


async def test_close_terminates_once_and_tolerates_gone_session() -> None:
    server = FakeServer(control_status=404)
    session = await provider(server).start_session(REQUEST)
    await session.close()
    await session.close()
    paths = [path for path, _, _ in server.calls]
    assert paths == ["/sessions", "/sessions/f-1/control"]
    assert server.calls[1][1] == {"event": "terminate"}


async def test_connection_error_is_retryable() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    p = EvaFaceProvider(transport=httpx.MockTransport(boom))
    with pytest.raises(ProviderError) as err:
        await p.start_session(REQUEST)
    assert err.value.retryable


async def test_enrollment_keeps_photo_with_us() -> None:
    ref = await EvaFaceAvatarEnrollmentProvider().create_avatar([PHOTO], label="enr-1")
    assert (ref.provider, ref.asset_id) == ("eva_face", "enr-1")
    with pytest.raises(ProviderError):
        await EvaFaceAvatarEnrollmentProvider().create_avatar(
            [EnrollmentSample(data=b"x", media_type="audio/wav")], label="x"
        )


def test_registered() -> None:
    assert "eva_face" in registered_adapters("avatar")
    assert "eva_face" not in registered_adapters("avatar", offline_only=True)
    assert "eva_face" in registered_adapters("avatar_enrollment", offline_only=True)
    assert isinstance(create_adapter("avatar", "eva_face"), EvaFaceProvider)
