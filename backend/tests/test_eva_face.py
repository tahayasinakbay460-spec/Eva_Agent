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


class SeqServer(FakeServer):
    """Birden çok yüz sunucusu: adrese göre farklı cevap."""

    def __init__(self, statuses: dict[str, int]) -> None:
        super().__init__()
        self.statuses = statuses
        self.hosts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.hosts.append(f"{host}{request.url.path}")
        if request.url.path.endswith("/control"):
            return httpx.Response(200, json={"success": True})
        status = self.statuses.get(host, 201)
        if status == 0:
            raise httpx.ConnectError("down", request=request)
        body = {"session_id": f"s-{host}"} if status == 201 else {"detail": "x"}
        return httpx.Response(status, json=body)


def many(server: SeqServer) -> EvaFaceProvider:
    return EvaFaceProvider(
        api_url=["http://gpu1:8100", "http://gpu2:8100"], transport=httpx.MockTransport(server)
    )


async def test_full_server_is_skipped_and_close_goes_to_right_one() -> None:
    server = SeqServer({"gpu1": 503})
    session = await many(server).start_session(REQUEST)
    assert session.session_id == "s-gpu2"
    await session.close()
    assert server.hosts == ["gpu1/sessions", "gpu2/sessions", "gpu2/sessions/s-gpu2/control"]


async def test_unreachable_server_is_skipped() -> None:
    server = SeqServer({"gpu1": 0})
    assert (await many(server).start_session(REQUEST)).session_id == "s-gpu2"


async def test_sessions_rotate_between_servers() -> None:
    server = SeqServer({})
    p = many(server)
    ids = [(await p.start_session(REQUEST)).session_id for _ in range(3)]
    assert ids == ["s-gpu1", "s-gpu2", "s-gpu1"]


async def test_no_failover_when_server_may_still_join() -> None:
    # 502/504: sunucu isteği aldı; başka sunucu denenirse odaya iki yüz girebilir.
    server = SeqServer({"gpu1": 504})
    with pytest.raises(ProviderError):
        await many(server).start_session(REQUEST)
    assert server.hosts == ["gpu1/sessions"]


async def test_all_full_raises_capacity() -> None:
    server = SeqServer({"gpu1": 503, "gpu2": 503})
    with pytest.raises(ProviderError) as exc:
        await many(server).start_session(REQUEST)
    assert exc.value.retryable


# --- serverless (RunPod): uyandırma, soğuk açılış beklemesi, canlı tutma -----------------


async def test_runpod_gate_gets_its_own_key_and_ours_moves_to_x_face_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUNPOD_API_KEY", "rp-key")
    server = FakeServer()
    await provider(server).start_session(REQUEST)
    [(_, _, headers)] = server.calls
    assert headers["authorization"] == "Bearer rp-key"
    assert headers["x-face-key"] == "face-key"


async def test_waits_while_the_server_warms_up(monkeypatch: pytest.MonkeyPatch) -> None:

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("app.providers.eva_face.asyncio.sleep", no_sleep)
    answers = [503, 503, 201]

    def handler(request: httpx.Request) -> httpx.Response:
        status = answers.pop(0)
        if status == 503:
            return httpx.Response(503, json={"detail": "warming_up"})
        return httpx.Response(201, json={"session_id": "f-9"})

    p = EvaFaceProvider(
        api_url="http://gpu:8100", warm_wait_s=60, transport=httpx.MockTransport(handler)
    )
    session = await p.start_session(REQUEST)
    assert session.session_id == "f-9"
    assert answers == []


async def test_warming_up_without_wait_fails_fast() -> None:
    server = FakeServer(status=503, body={"detail": "warming_up"})
    with pytest.raises(ProviderError):
        await provider(server).start_session(REQUEST)
    assert len(server.calls) == 1


async def test_warmup_pings_and_swallows_errors() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        raise httpx.ConnectError("down")

    p = EvaFaceProvider(api_url="http://gpu:8100", transport=httpx.MockTransport(handler))
    await p.warmup()
    assert seen == ["/ping"]


async def test_keepalive_runs_during_the_call_and_stops_on_close() -> None:
    import asyncio

    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/sessions":
            return httpx.Response(201, json={"session_id": "f-1"})
        return httpx.Response(200, json={"status": "ok"})

    p = EvaFaceProvider(
        api_url="http://gpu:8100", keepalive_s=0.01, transport=httpx.MockTransport(handler)
    )
    session = await p.start_session(REQUEST)
    for _ in range(100):
        if "/status" in paths:
            break
        await asyncio.sleep(0.01)
    await session.close()
    count = paths.count("/status")
    assert count >= 1
    await asyncio.sleep(0.05)
    assert paths.count("/status") == count
    assert paths[-1] == "/sessions/f-1/control"


def _status_provider(handler: Any, *, warm_wait_s: float = 240.0) -> EvaFaceProvider:
    return EvaFaceProvider(
        api_url="https://ep.api.runpod.ai",
        warm_wait_s=warm_wait_s,
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"status": "ok"}, "ready"),
        (503, {"detail": "warming_up"}, "starting"),
        (502, {}, "starting"),
        (401, {"detail": "unauthorized"}, "unavailable"),
    ],
)
async def test_gpu_state_from_status(status: int, body: Any, expected: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ping":
            return httpx.Response(200)
        assert request.url.path == "/status"
        return httpx.Response(status, json=body)

    assert await _status_provider(handler).gpu_state() == expected


async def test_gpu_state_waits_for_the_voice_process_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # Yüz hazır, ses hâlâ yükleniyor: ortak /ping 204.
        return httpx.Response(204 if request.url.path == "/ping" else 200)

    assert await _status_provider(handler).gpu_state() == "starting"


async def test_gpu_state_timeout_means_starting_only_on_serverless() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert await _status_provider(handler).gpu_state() == "starting"
    assert await _status_provider(handler, warm_wait_s=0).gpu_state() == "unavailable"


async def test_gpu_state_is_cached_briefly() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += request.url.path == "/status"
        return httpx.Response(200, json={})

    p = _status_provider(handler)
    await p.gpu_state()
    await p.gpu_state()
    assert calls == 1
