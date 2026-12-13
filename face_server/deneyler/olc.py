"""Modal'daki ses sunucusunu ölçer: açılış süresi, ilk ses, üretim hızı. WAV'lar yarisma/ altına.

uv run python deneyler/olc.py <adres> [klon kaydı]
"""

import sys
import time
import wave
from pathlib import Path

import httpx

BURASI = Path(__file__).parent
CUMLELER = [
    "Selam! Bugün nasılsın?",
    "Aslında ben de tam seni düşünüyordum, iyi ki aradın.",
    "Geçen hafta anlattığın o sınav vardı ya, nasıl geçti merak ettim doğrusu.",
    "Öğretmenine ne dedin peki? Şaşırdı mı, yoksa güldü geçti mi?",
    "Bence kendine biraz haksızlık ediyorsun; üç ayda bunca şeyi öğrenmek hiç kolay değil.",
]


def main() -> None:
    adres = sys.argv[1].rstrip("/")
    anahtar = (BURASI / ".modal_anahtar").read_text().strip()
    with httpx.Client(
        base_url=adres, headers={"Authorization": f"Bearer {anahtar}"}, timeout=180
    ) as c:
        t = time.perf_counter()
        while True:
            try:
                kod = c.get("/ping").status_code
            except httpx.HTTPError as exc:
                kod = type(exc).__name__
            if kod == 200:
                break
            if time.perf_counter() - t > 280:
                raise SystemExit(f"açılmadı: {kod}")
            time.sleep(1)
        print(f"hazır: {time.perf_counter() - t:.1f} sn")
        gidis = []
        for _ in range(5):
            t = time.perf_counter()
            c.get("/ping")
            gidis.append((time.perf_counter() - t) * 1000)
        print(f"ağ gidiş-dönüş: {sorted(gidis)[2]:.0f} ms")
        ses = "design:A young adult woman, warm, friendly and expressive voice"
        if len(sys.argv) > 2:
            r = c.post("/voices", files={"sample": ("s", Path(sys.argv[2]).read_bytes())})
            r.raise_for_status()
            ses = r.json()["voice_id"]
        for i, metin in enumerate(CUMLELER, 1):
            t = time.perf_counter()
            ilk, pcm, bosluk = None, b"", 0.0
            with c.stream(
                "POST", "/tts", json={"text": metin, "voice_id": ses, "sample_rate": 24000}
            ) as r:
                r.raise_for_status()
                for parca in r.iter_bytes():
                    simdi = time.perf_counter() - t
                    if ilk is None:
                        ilk = simdi
                    else:  # çalan ses bittikten sonra gelen parça = kullanıcı duraksama duyar
                        bosluk = max(bosluk, simdi - ilk - len(pcm) / 48000)
                    pcm += parca
            top, sure = time.perf_counter() - t, len(pcm) / 48000
            print(
                f"{i}: ilk ses {ilk * 1000:.0f} ms | ses {sure:.1f} sn | üretim {top:.1f} sn"
                f" | takılma {bosluk * 1000:.0f} ms | {len(metin)} harf"
            )
            with wave.open(str(BURASI / "yarisma" / f"eva_{i}.wav"), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(pcm)
        if ses.startswith("v_"):
            c.delete(f"/voices/{ses}")


main()
