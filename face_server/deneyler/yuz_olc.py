"""Yüz canlıyken ölçüm: odaya izleyici olarak girer, kare hızını sayar, aynı anda TTS dener.

cd realtime && uv run python ../face_server/deneyler/yuz_olc.py <adres> <foto>
"""

import asyncio
import json
import os
import sys
import time
from itertools import pairwise
from pathlib import Path

import httpx
from dotenv import dotenv_values
from livekit import api, rtc

KOK = Path(__file__).resolve().parents[2]
E = dotenv_values(KOK / "backend" / ".env")
METIN = "Geçen hafta anlattığın o sınav vardı ya, nasıl geçti merak ettim doğrusu."
EVA = "design:A young adult woman, warm, friendly and expressive voice"


def jeton(kimlik: str, oda: str, **ek: object) -> str:
    t = api.AccessToken(E["LIVEKIT_API_KEY"], E["LIVEKIT_API_SECRET"]).with_identity(kimlik)
    t = t.with_grants(api.VideoGrants(room_join=True, room=oda, **ek))
    return t.with_attributes({"lk.publish_on_behalf": "olcum"}).to_jwt()


async def main() -> None:
    adres, foto = sys.argv[1].rstrip("/"), Path(sys.argv[2])
    anahtar = (Path(__file__).parent / ".modal_anahtar").read_text().strip()
    oda_adi = f"olcum-{os.urandom(4).hex()}"
    oda = rtc.Room()
    kareler: list[float] = []

    async def say(track: rtc.Track) -> None:
        async for olay in rtc.VideoStream(track):
            kareler.append(time.perf_counter())
            if len(kareler) == 60:
                f = olay.frame.convert(rtc.VideoBufferType.RGB24)
                from PIL import Image

                Image.frombytes("RGB", (f.width, f.height), bytes(f.data)).save(
                    Path(__file__).parent / "yarisma" / "yuz.png"
                )

    gorev: list[asyncio.Task[None]] = []

    @oda.on("track_subscribed")
    def _(track: rtc.Track, *_a: object) -> None:
        if track.kind == rtc.TrackKind.KIND_VIDEO:
            gorev.append(asyncio.create_task(say(track)))

    await oda.connect(E["LIVEKIT_URL"], jeton("olcum", oda_adi))
    async with httpx.AsyncClient(
        base_url=adres, headers={"Authorization": f"Bearer {anahtar}"}, timeout=90
    ) as c:
        print("durum:", (await c.get("/status")).json())
        t0 = time.perf_counter()
        r = await c.post(
            "/sessions",
            data={
                "payload": json.dumps(
                    {
                        "livekit_url": E["LIVEKIT_URL"],
                        "livekit_token": jeton("eva-avatar", oda_adi),
                        "idle_timeout": 60,
                        "max_duration": 90,
                    }
                )
            },
            files={"image": ("f.png", foto.read_bytes(), "image/png")},  # noqa: ASYNC240
        )
        print("oturum:", r.status_code, f"{time.perf_counter() - t0:.1f} sn", r.text[:120])
        r.raise_for_status()
        kimlik = r.json()["session_id"]
        while not kareler and time.perf_counter() - t0 < 25:  # noqa: ASYNC110
            await asyncio.sleep(0.1)
        if not kareler:
            print("GÖRÜNTÜ GELMEDİ")
        else:
            print(f"ilk kare: {kareler[0] - t0:.1f} sn")
            await asyncio.sleep(5)
            print(f"dinlerken: {sum(k > time.perf_counter() - 4 for k in kareler) / 4:.1f} kare/sn")
            yazar = await oda.local_participant.stream_bytes(
                name="ses",
                topic="lk.audio_stream",
                destination_identities=["eva-avatar"],
                attributes={"sample_rate": "16000", "num_channels": "1"},
            )
            bas = time.perf_counter()
            for _i in range(4):
                t, ilk, n, bosluk = time.perf_counter(), None, 0, 0.0
                async with c.stream(
                    "POST", "/tts", json={"text": METIN, "voice_id": EVA, "sample_rate": 16000}
                ) as s:
                    async for p in s.aiter_bytes():
                        simdi = time.perf_counter() - t
                        if ilk is None:
                            ilk = simdi
                        else:
                            bosluk = max(bosluk, simdi - ilk - n / 32000)
                        n += len(p)
                        await yazar.write(p)
                print(
                    f"yüz açıkken ilk ses {ilk * 1000:.0f} ms | ses {n / 32000:.1f} sn |"
                    f" üretim {time.perf_counter() - t:.1f} sn | takılma {bosluk * 1000:.0f} ms"
                )
            await yazar.aclose()
            son = time.perf_counter()
            ara = [b - a for a, b in pairwise(kareler) if a > bas]
            fps = len(ara) / (son - bas)
            print(f"konuşurken: {fps:.1f} kare/sn, en uzun ara {max(ara) * 1000:.0f} ms")
        await c.post(f"/sessions/{kimlik}/control", json={"event": "terminate"})
    await oda.disconnect()


asyncio.run(main())
