"""Kendi GPU sunucumuza (``face_server/``: yüz + ses) giden isteklerin kimlik başlıkları.

İki çalışma biçimi:
- Pod / yerel: ``Authorization: Bearer <FACE_SERVER_API_KEY>``.
- RunPod serverless (yük dengeleyicili endpoint): RunPod'un kapısı ``Authorization``
  başlığında kendi anahtarını (``RUNPOD_API_KEY``) ister; bizim ortak anahtarımız o zaman
  ``X-Face-Key`` başlığına geçer. ``RUNPOD_API_KEY`` yalnızca o endpoint'e yetkili, kısıtlı
  bir anahtar olmalı. İkisi de asla loglanmaz, istemciye gitmez (§2 kural 1).
"""

import os

from app.providers.base import ProviderError


def gpu_headers() -> dict[str, str]:
    key = os.environ.get("FACE_SERVER_API_KEY")
    if not key:
        raise ProviderError("FACE_SERVER_API_KEY is not set", retryable=False)
    edge = os.environ.get("RUNPOD_API_KEY")
    if edge:
        return {"Authorization": f"Bearer {edge}", "X-Face-Key": key}
    return {"Authorization": f"Bearer {key}"}
