"""Sunucu ayarları: hepsi ortam değişkeninden okunur (sırlar dahil, §2 kural 1)."""

import os
import shutil
import subprocess
from dataclasses import dataclass

# Görüntü ve ses biçimi. FlashHead 512x512 üretir ve sesi 16 kHz okur (wav2vec2);
# ajan da sesi bu hızda yollar (backend adaptöründeki input_format ile aynı olmalı).
# AVTR-1 boyutu kendisi seçebiliyor: telefondaki görüşme kutusu 3:4 dik, en iyi FACE_WIDTH=576
# FACE_HEIGHT=768 (2026-11-28: kare görüntüde dik fotoğraf basık görünüyordu). Çift sayı olmalı.
WIDTH = int(os.environ.get("FACE_WIDTH", "512"))
HEIGHT = int(os.environ.get("FACE_HEIGHT", "512"))
FPS = 25.0
SAMPLE_RATE = 16_000
# Odaya yayında ses ve görüntü tamponu (ikisi eşit; dudak senkronu korunur). LiveKit'in
# varsayılanı 100 ms: sunucu bir an takılınca ses kesiliyordu (2026-11-23 canlı deneme, 17
# kopma). Büyüdükçe takılmalara dayanıklılık artar, EVA'nın ilk sesi de o kadar gecikir.
AV_BUFFER_MS = int(os.environ.get("FACE_AV_BUFFER_MS", "500"))
# EVA susarken (dinlerken) de model sessizlikten hafif hareket üretsin: düz fotoğraf yerine canlı
# yüz. Ayrıca görüntü hiç donmadığı için WebRTC bağlantısı veri hızını kısmıyor; söz başlarken
# yaşanan "internet yavaşladı" takılması azalıyor. Bedeli: görüşme başına GPU'nun ~%20-25'i.
IDLE_MOTION = os.environ.get("FACE_IDLE_MOTION", "1") == "1"


@dataclass(frozen=True, slots=True)
class Settings:
    # Backend'in bu sunucuya erişirken kullandığı ortak gizli anahtar (FACE_SERVER_API_KEY).
    api_key: str
    # Hangi yüz üreticisi: "mock" (GPU istemez, test için) ya da "flashhead" (GPU).
    generator: str = "mock"
    # Aynı anda kaç görüşme (tüm GPU'lar toplamı)? Varsayılan GPU başına 3: FlashHead Lite tek
    # RTX 4090'da 3 gerçek zamanlı yayın yapabiliyor. 1 vermek tehlikeli: kapatıp hemen yeniden
    # arayınca eski oturum birkaç saniye açık kalır ve yeni görüşme "dolu" alır (2026-11-24).
    max_sessions: int = 3
    # Görüşme başına üst sınırlar (backend daha kısa bir değer isteyebilir, daha uzun değil).
    max_duration_s: int = 1800
    max_idle_timeout_s: int = 300
    # Yüklenen fotoğrafın en büyük boyutu ve piksel sayısı (sıkıştırma bombasına karşı).
    max_image_bytes: int = 10 * 1024 * 1024
    max_image_pixels: int = 40_000_000
    # Sunucunun bağlanabileceği LiveKit adresleri (ör. "evakit-x.livekit.cloud" ya da
    # ".livekit.cloud" = o alanın tüm alt adresleri). Boşsa kısıt yok (yerel geliştirme).
    # Anahtar sızsa bile sunucu başka yere bağlandırılamasın diye üretimde doldurulmalı.
    allowed_livekit_hosts: tuple[str, ...] = ()
    # Ses motoru (ses klonu + metinden ses): "" kapalı, "mock" ya da "voxcpm2" (GPU).
    voice_engine: str = ""
    # Ses kayıtlarının (referans) durduğu klasör; kalıcı diskte olmalı (pod yeniden başlarsa).
    voice_dir: str = "/workspace/eva_voices"


def gpu_ids() -> list[str]:
    """``FACE_GPUS``: hangi GPU'larda modelin kopyası çalışsın. ``"0,1"`` ya da ``"all"``.
    Boşsa tek kopya, GPU seçimine karışılmaz (eski davranış)."""
    raw = os.environ.get("FACE_GPUS", "").strip()
    if not raw:
        return []
    if raw != "all":
        return [g.strip() for g in raw.split(",") if g.strip()]
    exe = shutil.which("nvidia-smi")
    if exe is None:
        raise RuntimeError("FACE_GPUS=all needs nvidia-smi")
    out = subprocess.run([exe, "-L"], capture_output=True, text=True, check=True).stdout  # noqa: S603
    return [str(i) for i, line in enumerate(out.splitlines()) if line.startswith("GPU ")]


def load_settings() -> Settings:
    key = os.environ.get("FACE_SERVER_API_KEY", "")
    if len(key) < 16:
        # Anahtarsız ya da tahmin edilebilir anahtarla sunucu açılmaz.
        raise RuntimeError("FACE_SERVER_API_KEY must be set (at least 16 characters)")
    gpus = max(1, len(gpu_ids()))
    per_gpu = int(os.environ.get("FACE_SESSIONS_PER_GPU", "3"))
    hosts = os.environ.get("FACE_ALLOWED_LIVEKIT_HOSTS", "")
    return Settings(
        api_key=key,
        generator=os.environ.get("FACE_GENERATOR", "mock"),
        max_sessions=int(os.environ.get("FACE_MAX_SESSIONS", str(per_gpu * gpus))),
        allowed_livekit_hosts=tuple(h.strip().lower() for h in hosts.split(",") if h.strip()),
        voice_engine=os.environ.get("FACE_VOICE", ""),
        voice_dir=os.environ.get("FACE_VOICE_DIR", "/workspace/eva_voices"),
    )
