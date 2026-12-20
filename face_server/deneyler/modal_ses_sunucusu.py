"""EVA'nın ses + yüz sunucusu Modal'da: Chatterbox ve AVTR-1 aynı GPU'da.

    modal deploy deneyler/modal_ses_sunucusu.py

- Açılışta derleme yok: Chatterbox'ın derlemesi yok; AVTR-1'in TensorRT motorları imaj
  hazırlanırken bir kez derlenir ve ağırlıklarla birlikte imajda saklanır.
- TensorRT motorları GPU mimarisine özeldir (L40S = 8.9). GPU türü değişirse imaj yeniden derlenir.
- Klon kayıtları ``eva-modeller`` diskinde kalır, makine kapansa da silinmez.
- İstek yokken makine kapalıdır (para yazmaz); son istekten 10 dk sonra kapanır.
- Makine ve giriş noktası Avrupa'da (gecikme için). Giriş bölgesi yalnızca ilk yüklemede seçilir.

Secret'lar: ``eva-face`` (``FACE_SERVER_API_KEY``; backend aynı değeri kullanır), ``huggingface``
(``HF_TOKEN``; yalnızca imaj hazırlanırken AVTR-1 ağırlıklarını indirmek için).
"""

import subprocess
from pathlib import Path

import modal

app = modal.App("eva-ses")
disk = modal.Volume.from_name("eva-modeller", create_if_missing=True)
DISK = "/modeller"
PORT, SES_PORT, YUZ_PORT = 8100, 8101, 8102
BURASI = Path(__file__).resolve().parent
KOD = BURASI.parent / "eva_face"
# Motorumuz modelin iç parçalarını kullanıyor: sürüm sabit (2026-12-13 master).
CHATTERBOX = (
    "chatterbox-tts @ git+https://github.com/resemble-ai/chatterbox.git"
    "@ab55923c27757c90cfcc407baa57dc25a7d25217"
)
INDIR = (
    "from chatterbox.mtl_tts import ChatterboxMultilingualTTS as M; "
    "M.from_pretrained(device='cpu', t3_model='v3')"
)
AVTR1 = "/opt/avtr-1"
AVTR1_SURUM = "eb1e5a89ed7bec3debe712b090efd676b3a420bd"
YUZ_PY = f"{AVTR1}/.pixi/envs/renderer/bin/python"
PIXI = f"cd {AVTR1} && pixi run -e renderer"

ses_imaji = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "git")
    .uv_pip_install(
        CHATTERBOX,
        "fastapi>=0.115",
        "uvicorn>=0.30",
        "python-multipart>=0.0.9",
        "pillow>=11",
        "livekit-agents~=1.8.8",
    )
    .env({"HF_HOME": "/opt/hf"})
    .run_commands(f'python -c "{INDIR}"')
)

image = (
    ses_imaji.apt_install("curl", "git-lfs", "ca-certificates")
    .run_commands("curl -fsSL https://pixi.sh/install.sh | PIXI_HOME=/usr/local bash")
    .env(
        {
            "AVTR1_LOCAL_STORAGE": "/opt/avtr1_storage",
            "CONDA_OVERRIDE_CUDA": "12.8",  # GPU'suz kurulumda da CUDA paketleri gelsin
        }
    )
    .run_commands(
        f"git clone -q https://github.com/avaturn-live/avtr-1.git {AVTR1}"
        f" && cd {AVTR1} && git checkout -q {AVTR1_SURUM} && pixi install -e renderer --frozen"
    )
    .run_commands(
        f"{PIXI} python scripts/download_artifacts.py",
        secrets=[modal.Secret.from_name("huggingface")],
    )
    .run_commands(
        f"{PIXI} build-trt-engines-avtr1",
        f"{PIXI} build-trt-engines-renderer",
        f"{PIXI} build-trt-engines-hubert",
        gpu="L40S",
        secrets=[modal.Secret.from_name("huggingface")],
    )
    .run_commands(
        # En sonda: pixi kendi kurmadığı paketleri silebilir. Yüz sunucumuzun bağımlılıkları;
        # AVTR-1'in kendi sürümleri (torch, numpy...) kilitli kalır.
        "pip install -q uv",
        f"uv pip freeze --python {YUZ_PY} | grep -v -e '^-e ' -e ' @ ' > /tmp/pins.txt",
        f"uv pip install -q --python {YUZ_PY} -c /tmp/pins.txt"
        " --extra-index-url https://download.pytorch.org/whl/cu128"
        " --index-strategy unsafe-best-match 'livekit-agents~=1.8.8' 'pillow>=11'",
    )
    .env({"PYTHONPATH": "/root", "FACE_ALLOWED_LIVEKIT_HOSTS": ".livekit.cloud"})
    .add_local_file(BURASI / "yonlendirici.py", "/root/yonlendirici.py")
    .add_local_dir(KOD, remote_path="/root/eva_face", ignore=["__pycache__"])
)

SES_ORTAMI = {
    "FACE_SERVER_PORT": str(SES_PORT),
    "FACE_GENERATOR": "mock",
    "FACE_VOICE": "chatterbox",
    "FACE_VOICE_SPEED": "1",  # %8 yavaşlatma VoxCPM2 içindi
    "FACE_VOICE_DIR": f"{DISK}/eva_voices",
    "CHATTERBOX_WARM_DIR": f"{DISK}/eva_voices/tarif",
    "HF_HUB_OFFLINE": "1",  # ağırlıklar imajda; açılışta internete bakılmaz
}
YUZ_ORTAMI = {
    "FACE_SERVER_PORT": str(YUZ_PORT),
    "FACE_GENERATOR": "avtr1",
    "FACE_VOICE": "",
    "AVTR1_DIR": AVTR1,
    "FACE_WIDTH": "576",  # telefondaki görüşme kutusu 3:4 dik
    "FACE_HEIGHT": "768",
}


@app.function(
    image=image,
    gpu="L40S",
    cpu=8,
    memory=24 * 1024,
    # Makine her bölgede açılabilir (2026-12-14): Avrupa'da boş L40S bulunamadı. Giriş adresi
    # (routing_region) aynı kalır; VPS bu adrese bağlı.
    routing_region="eu-west",
    volumes={DISK: disk},
    secrets=[modal.Secret.from_name("eva-face")],
    scaledown_window=10 * 60,
    max_containers=1,  # tek GPU: fatura kaçmasın, görüşmenin ses ve yüzü aynı makinede kalsın
    timeout=24 * 60 * 60,
)
@modal.concurrent(max_inputs=50)
@modal.web_server(PORT, startup_timeout=120)
def sunucu() -> None:
    import os

    # Sunucular hemen dinler, modeller arkada yüklenir: /ping yüklenirken 204, hazırken 200.
    adresler = {"PORT": str(PORT), "SES_PORT": str(SES_PORT), "YUZ_PORT": str(YUZ_PORT)}
    ortak = {**os.environ, "FACE_SERVER_HOST": "127.0.0.1"}
    subprocess.Popen(["python", "-m", "eva_face"], env=ortak | SES_ORTAMI)  # noqa: S607
    subprocess.Popen([YUZ_PY, "-m", "eva_face"], env=ortak | YUZ_ORTAMI, cwd=AVTR1)  # noqa: S603
    subprocess.Popen(["python", "/root/yonlendirici.py"], env=ortak | adresler)  # noqa: S607
