"""HTTP arayüzü: kimlik doğrulama, girdi doğrulama, kapasite, sonlandırma (LiveKit'siz)."""

import asyncio
import io
import json
import time
from collections.abc import AsyncIterator

import httpx
import pytest
from PIL import Image

from eva_face.api import create_app
from eva_face.config import Settings
from eva_face.generators import FaceModel
from eva_face.generators.mock import MockFaceModel
from eva_face.sessions import SessionRequest

KEY = "test-key-0123456789abcdef"
PAYLOAD = json.dumps(
    {"livekit_url": "wss://lk.example.com", "livekit_token": "jwt", "idle_timeout": 60}
)


class FakeRunning:
    def __init__(self, request: SessionRequest) -> None:
        self.request = request
        self.closed = False
        self._done = asyncio.Event()
        self.audio_at = time.monotonic()

    def last_audio_at(self) -> float:
        return self.audio_at

    async def wait_closed(self) -> None:
        await self._done.wait()

    def leave(self) -> None:
        self._done.set()

    async def aclose(self) -> None:
        self.closed = True


class FakeConnector:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.sessions: list[FakeRunning] = []

    async def __call__(self, request: SessionRequest, model: FaceModel) -> FakeRunning:
        if self.fail is not None:
            raise self.fail
        running = FakeRunning(request)
        self.sessions.append(running)
        return running


@pytest.fixture
def connector() -> FakeConnector:
    return FakeConnector()


@pytest.fixture
async def client(connector: FakeConnector) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        Settings(api_key=KEY, max_sessions=2), model=MockFaceModel(), connect=connector
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://face") as c:
            yield c


def auth(key: str = KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 150, 120)).save(buf, format="PNG")
    return buf.getvalue()


async def start(client: httpx.AsyncClient, **kw: object) -> httpx.Response:
    files: dict[str, tuple[str | None, bytes | str, str]] = {
        "payload": (None, kw.pop("payload", PAYLOAD), "application/json")  # type: ignore[dict-item]
    }
    if "image" in kw:
        files["image"] = ("face.png", kw.pop("image"), "image/png")  # type: ignore[assignment]
    headers = kw.pop("headers", auth())
    return await client.post("/sessions", files=files, headers=headers)  # type: ignore[arg-type]


async def test_health_is_public_and_has_no_secrets(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "generator": "mock", "active": 0, "capacity": 2}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong-key-0123456789"}])
async def test_rejects_missing_or_wrong_key(
    client: httpx.AsyncClient, connector: FakeConnector, headers: dict[str, str]
) -> None:
    r = await start(client, headers=headers)
    assert r.status_code == 401
    assert connector.sessions == []
    r = await client.post("/sessions/x/control", json={"event": "terminate"}, headers=headers)
    assert r.status_code == 401


async def test_starts_session_with_photo(
    client: httpx.AsyncClient, connector: FakeConnector
) -> None:
    r = await start(client, image=png_bytes())
    assert r.status_code == 201
    assert r.json()["session_id"]
    [running] = connector.sessions
    assert running.request.livekit_token == "jwt"
    assert running.request.image is not None
    assert running.request.image.size == (64, 64)


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        json.dumps({"livekit_url": "http://x", "livekit_token": "t"}),  # ws(s) değil
        json.dumps({"livekit_url": "wss://x", "livekit_token": ""}),
        json.dumps({"livekit_url": "wss://x", "livekit_token": "t", "idle_timeout": 0}),
    ],
)
async def test_rejects_bad_payload(client: httpx.AsyncClient, payload: str) -> None:
    r = await start(client, payload=payload)
    assert r.status_code == 422


async def test_rejects_non_image_by_magic_bytes(client: httpx.AsyncClient) -> None:
    r = await start(client, image=b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
    assert r.status_code == 415


async def test_capacity_limit(client: httpx.AsyncClient) -> None:
    assert (await start(client)).status_code == 201
    assert (await start(client)).status_code == 201
    r = await start(client)
    assert r.status_code == 503
    assert r.json()["detail"] == "capacity_full"


async def test_terminate_frees_slot(client: httpx.AsyncClient, connector: FakeConnector) -> None:
    sid = (await start(client)).json()["session_id"]
    r = await client.post(f"/sessions/{sid}/control", json={"event": "terminate"}, headers=auth())
    assert r.status_code == 200
    assert connector.sessions[0].closed
    assert (await client.get("/health")).json()["active"] == 0
    r = await client.post(f"/sessions/{sid}/control", json={"event": "terminate"}, headers=auth())
    assert r.status_code == 404


async def test_session_ends_when_room_closes(
    client: httpx.AsyncClient, connector: FakeConnector
) -> None:
    await start(client)
    connector.sessions[0].leave()
    for _ in range(50):
        if (await client.get("/health")).json()["active"] == 0:
            break
        await asyncio.sleep(0.02)
    assert connector.sessions[0].closed


async def test_join_failure_is_reported_without_details() -> None:
    connector = FakeConnector(fail=RuntimeError("token=secret-jwt"))
    app = create_app(Settings(api_key=KEY), model=MockFaceModel(), connect=connector)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://face") as c:
            r = await start(c)
    assert r.status_code == 502
    assert "secret" not in r.text


def test_refuses_to_start_without_strong_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACE_SERVER_API_KEY", "short")
    with pytest.raises(RuntimeError):
        create_app(model=MockFaceModel())
