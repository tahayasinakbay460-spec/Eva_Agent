"""Sağlayıcı bağlantı yardımcıları (``providers/http.py``): hız ve donmama.

En önemli test: karşı taraf "kapandı" cevabı vermezse (yavaş/kopuk internet) bağlantıyı kapatmak
en fazla yarım saniye sürmeli. Önceden 10 sn bekleniyordu; kullanıcı EVA'nın sözünü kesince
EVA 5 sn donuyordu (2026-11-25 canlı deneme).
"""

import asyncio
import base64
import hashlib
import time

import httpx

from app.providers.http import WS_CLOSE_TIMEOUT_S, SharedClient, ssl_context, ws_connect

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def _silent_websocket_server() -> tuple[asyncio.Server, int]:
    """El sıkışmayı yapar, sonra hiçbir şeye (kapanış çerçevesine de) cevap vermez."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await reader.readuntil(b"\r\n\r\n")
        key = next(
            line.split(b":", 1)[1].strip()
            for line in request.split(b"\r\n")
            if line.lower().startswith(b"sec-websocket-key")
        )
        accept = base64.b64encode(hashlib.sha1(key + _WS_GUID.encode()).digest())  # noqa: S324
        writer.write(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
        )
        await writer.drain()
        await asyncio.sleep(30)  # sessiz: kapanışa cevap yok

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def test_closing_a_silent_connection_does_not_freeze() -> None:
    server, port = await _silent_websocket_server()
    try:
        ws = await ws_connect(f"ws://127.0.0.1:{port}/")
        started = time.perf_counter()
        await ws.close()
        took = time.perf_counter() - started
    finally:
        server.close()
    assert took < WS_CLOSE_TIMEOUT_S + 0.5, f"closing took {took:.2f}s"


def test_secure_sockets_share_one_certificate_store() -> None:
    assert ssl_context() is ssl_context(), "loaded once per process"


async def test_shared_client_keeps_one_client_per_event_loop() -> None:
    shared = SharedClient(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    first = shared.get()
    assert shared.get() is first, "same loop -> same client (connections stay open)"
    assert (await first.get("https://example.test/")).status_code == 200

    other_loop: list[httpx.AsyncClient] = []

    def in_another_loop() -> None:
        async def grab() -> None:
            other_loop.append(shared.get())

        asyncio.run(grab())

    await asyncio.to_thread(in_another_loop)
    assert other_loop[0] is not first, "a different event loop gets its own client"
