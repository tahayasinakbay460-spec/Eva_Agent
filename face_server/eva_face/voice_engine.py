"""VoxCPM2 ses motoru (GPU). github.com/OpenBMB/VoxCPM (Apache-2.0, ticari serbest)

Tek bir referans kayıttan (5-30 sn, metni gerekmez) sesi klonlar; Türkçe dahil 30 dil.
Güncel kaynağa göre (``src/voxcpm/core.py``, 2026-11-28):

- ``VoxCPM.from_pretrained("openbmb/VoxCPM2", load_denoiser=False)``: ~8 GB VRAM. Açılışta
  derleme ısınması yapar (``optimize=True``), birkaç saniye sürer.
- ``generate_streaming(text=..., reference_wav_path=..., cfg_value=2.0, inference_timesteps=10)``:
  1-B float32 parçalar verir, örnekleme hızı ``model.tts_model.sample_rate`` (48 kHz).
- Referans kayıt her çağrıda yeniden işlenir (açık bir önbellek API'si yok); cümle başına
  küçük bir ek süre demek. Ölçüp gerekirse alt seviye ``build_prompt_cache`` kullanılır.

Ortam değişkenleri: ``VOXCPM_MODEL`` (varsayılan ``openbmb/VoxCPM2``), ``VOXCPM_TIMESTEPS``
(varsayılan 10; düşürmek hızlandırır, kaliteyi biraz düşürür), ``VOXCPM_CFG`` (2.0).
"""

import os
import threading
from collections.abc import Callable, Iterator

import numpy as np


class VoxCPMEngine:
    name = "voxcpm2"

    def __init__(self) -> None:
        import torch
        import torchaudio
        from voxcpm import VoxCPM

        self._torch = torch
        self._resample_fn = torchaudio.functional.resample
        self._model = VoxCPM.from_pretrained(
            os.environ.get("VOXCPM_MODEL", "openbmb/VoxCPM2"), load_denoiser=False
        )
        self.sample_rate = int(self._model.tts_model.sample_rate)
        self._timesteps = int(os.environ.get("VOXCPM_TIMESTEPS", "10"))
        self._cfg = float(os.environ.get("VOXCPM_CFG", "2.0"))
        # GPU'da aynı anda tek üretim; görüşmeler cümle cümle sırayla kullanır.
        self.lock = threading.Lock()

    def resample(self, audio: np.ndarray, rate: int) -> np.ndarray:
        if rate == self.sample_rate:
            return audio
        tensor = self._torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))
        out: np.ndarray = self._resample_fn(tensor, self.sample_rate, rate).numpy()
        return out

    def stream(
        self, text: str, reference_path: str | None, cancelled: Callable[[], bool]
    ) -> Iterator[np.ndarray]:
        with self.lock:
            chunks = self._model.generate_streaming(
                text=text,
                reference_wav_path=reference_path,
                cfg_value=self._cfg,
                inference_timesteps=self._timesteps,
            )
            try:
                for chunk in chunks:
                    if cancelled():
                        break
                    yield np.asarray(chunk, dtype=np.float32)
            finally:
                close = getattr(chunks, "close", None)
                if close is not None:
                    close()
