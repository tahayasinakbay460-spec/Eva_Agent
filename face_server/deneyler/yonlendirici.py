"""Tek adres arkasında iki sunucu: ses (Chatterbox) ve yüz (AVTR-1) aynı GPU'da, ayrı süreçlerde.

İki model farklı PyTorch sürümü istiyor, tek Python ortamına sığmıyor. Backend ise ikisini aynı
adreste bekliyor: ``/tts`` ve ``/voices`` ses sürecine, geri kalan her şey yüz sürecine gider.
Kimlik kontrolü süreçlerin kendisinde; başlıklar olduğu gibi geçer. ``/ping`` ikisi de hazırsa 200.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

SES = f"http://127.0.0.1:{os.environ['SES_PORT']}"
YUZ = f"http://127.0.0.1:{os.environ['YUZ_PORT']}"
# Bağlantıya özel başlıklar bir sonraki durağa taşınmaz.
ATLA = {"host", "connection", "transfer-encoding", "keep-alive"}


@asynccontextmanager
async def omur(app: FastAPI) -> AsyncIterator[None]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5)) as c:
        app.state.c = c
        yield


app = FastAPI(lifespan=omur, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/ping")
async def ping(request: Request) -> Response:
    cevap = await asyncio.gather(
        *(request.app.state.c.get(f"{u}/ping") for u in (SES, YUZ)), return_exceptions=True
    )
    hazir = all(isinstance(r, httpx.Response) and r.status_code == 200 for r in cevap)
    return Response(status_code=200 if hazir else 204)


@app.api_route("/{yol:path}", methods=["GET", "POST", "DELETE"])
async def ilet(yol: str, request: Request) -> Response:
    hedef = SES if yol.split("/")[0] in ("tts", "voices") else YUZ
    c: httpx.AsyncClient = request.app.state.c
    istek = c.build_request(
        request.method,
        f"{hedef}/{yol}",
        params=request.query_params,
        headers={k: v for k, v in request.headers.items() if k.lower() not in ATLA},
        content=await request.body(),
    )
    try:
        r = await c.send(istek, stream=True)
    except httpx.ConnectError:  # süreç henüz dinlemiyor
        return JSONResponse({"detail": "warming_up"}, status_code=503)

    async def govde() -> AsyncIterator[bytes]:
        try:
            async for parca in r.aiter_raw():
                yield parca
        finally:  # istemci gittiyse (söz kesme) üretim de dursun
            await r.aclose()

    basliklar = {k: v for k, v in r.headers.items() if k.lower() not in ATLA}
    return StreamingResponse(govde(), status_code=r.status_code, headers=basliklar)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ["PORT"]), access_log=False)  # noqa: S104
