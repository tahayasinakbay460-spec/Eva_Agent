"""Hazır seslerin (``design:<tarif>``) örnek kayıtlarını VoxCPM2 ile bir kez üretir.

    modal run deneyler/tarif_sesleri.py

Chatterbox tariften ses üretemez, kayıttan klonlar. Kayıtlar ``eva-modeller`` diskinde
``eva_voices/tarif/<özet>.wav`` olarak durur (``eva_face.voice.design_file``); olan yeniden
üretilmez. Kopyaları dinlemek için ``yarisma/tarif/`` altına iner.
"""

import os
import re
import sys
from pathlib import Path

import modal

BURASI = Path(__file__).resolve().parent
KATALOG = BURASI.parent.parent / "config" / "media.yaml"
METIN = (
    "Merhaba, seninle konuşmak gerçekten çok güzel. Bugün hava biraz serin ama içim sıcacık. "
    "Anlat bakalım, günün nasıl geçti?"
)
app = modal.App("eva-tarif-sesleri")
disk = modal.Volume.from_name("eva-modeller", create_if_missing=True)
image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg")
    .uv_pip_install(
        "torch==2.7.1", "torchaudio==2.7.1", "torchcodec==0.5", "voxcpm==2.0.3", "soundfile"
    )
    .env({"HF_HOME": "/modeller/hf"})
)


@app.function(image=image, gpu="A10", memory=16384, volumes={"/modeller": disk}, timeout=1500)
def uret(sesler: dict[str, str]) -> dict[str, bytes]:
    import io

    import numpy as np
    import soundfile as sf
    from voxcpm import VoxCPM

    klasor = Path("/modeller/eva_voices/tarif")
    klasor.mkdir(parents=True, exist_ok=True)
    model, cikti = None, {}
    for dosya, tarif in sesler.items():
        yol = klasor / dosya
        if not yol.exists():
            model = model or VoxCPM.from_pretrained(
                "openbmb/VoxCPM2", load_denoiser=False, optimize=False
            )
            ses = model.generate(text=f"({tarif}){METIN}", cfg_value=2.0, inference_timesteps=10)
            tampon = io.BytesIO()
            sf.write(tampon, np.asarray(ses), model.tts_model.sample_rate, format="WAV")
            yol.write_bytes(tampon.getvalue())
            disk.commit()
        cikti[dosya] = yol.read_bytes()
    return cikti


@app.local_entrypoint()
def main() -> None:
    sys.path.insert(0, str(BURASI.parent))
    from eva_face.voice import design_file

    adlar = {}
    katalog = Path(os.environ.get("EVA_KATALOG", KATALOG))
    for satir in katalog.read_text(encoding="utf-8").splitlines():
        if m := re.search(r'"design:([^"]+)"', satir):
            ad = re.match(r"\s*([\w-]+):", satir)
            adlar[design_file(m[1])] = (ad[1] if ad and ad[1] != "eva_voice" else "eva", m[1])
    print(len(adlar), "ses")
    klasor = BURASI / "yarisma" / "tarif"
    klasor.mkdir(parents=True, exist_ok=True)
    for dosya, veri in uret.remote({d: t for d, (_, t) in adlar.items()}).items():
        (klasor / f"{adlar[dosya][0]}.wav").write_bytes(veri)
        print("SES", adlar[dosya][0], len(veri))
