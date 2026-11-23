"""Sunucu ayarları: hepsi ortam değişkeninden okunur (sırlar dahil, §2 kural 1)."""

import os
from dataclasses import dataclass

# Görüntü ve ses biçimi. FlashHead 512x512 üretir ve sesi 16 kHz okur (wav2vec2);
# ajan da sesi bu hızda yollar (backend adaptöründeki input_format ile aynı olmalı).
WIDTH = 512
HEIGHT = 512
FPS = 25.0
SAMPLE_RATE = 16_000


@dataclass(frozen=True, slots=True)
class Settings:
    # Backend'in bu sunucuya erişirken kullandığı ortak gizli anahtar (FACE_SERVER_API_KEY).
    api_key: str
    # Hangi yüz üreticisi: "mock" (GPU istemez, test için) ya da "flashhead" (GPU).
    generator: str = "mock"
    # Aynı anda kaç görüşme? FlashHead Lite tek RTX 4090'da 3 gerçek zamanlı yayın yapabiliyor.
    max_sessions: int = 3
    # Görüşme başına üst sınırlar (backend daha kısa bir değer isteyebilir, daha uzun değil).
    max_duration_s: int = 1800
    max_idle_timeout_s: int = 300
    # Yüklenen fotoğrafın en büyük boyutu.
    max_image_bytes: int = 10 * 1024 * 1024


def load_settings() -> Settings:
    key = os.environ.get("FACE_SERVER_API_KEY", "")
    if len(key) < 16:
        # Anahtarsız ya da tahmin edilebilir anahtarla sunucu açılmaz.
        raise RuntimeError("FACE_SERVER_API_KEY must be set (at least 16 characters)")
    return Settings(
        api_key=key,
        generator=os.environ.get("FACE_GENERATOR", "mock"),
        max_sessions=int(os.environ.get("FACE_MAX_SESSIONS", "3")),
    )
