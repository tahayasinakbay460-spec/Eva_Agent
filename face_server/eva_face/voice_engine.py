"""VoxCPM2 ses motoru (GPU). github.com/OpenBMB/VoxCPM (Apache-2.0, ticari serbest)

Tek bir referans kayıttan (5-30 sn, metni gerekmez) sesi klonlar; Türkçe dahil 30 dil.
Güncel kaynağa göre (``src/voxcpm/core.py``, 2026-11-28):

- ``VoxCPM.from_pretrained("openbmb/VoxCPM2", load_denoiser=False)``: ~8 GB VRAM. Açılışta
  derleme ısınması yapar (``optimize=True``), birkaç saniye sürer.
- ``generate_streaming(text=..., reference_wav_path=..., cfg_value=2.0, inference_timesteps=10)``:
  1-B float32 parçalar verir, örnekleme hızı ``model.tts_model.sample_rate`` (48 kHz).
- Genel ``generate_streaming`` referans kaydı (5-30 sn) her cümlede yeniden işler. Klon seste
  bu iş ses başına bir kez yapılır: ``tts_model.build_prompt_cache(reference_wav_path=...)``
  saklanır, cümleler ``tts_model._generate_with_prompt_cache`` ile üretilir (genel işlevin
  kendisinin de çağırdığı yol; ``src/voxcpm/core.py``, 2026-12-04). Alt seviye yol bir
  sürümde değişirse genel işleve düşülür. Önbellek küçük (son ``PROMPT_CACHE_SIZE`` ses) ve
  yalnızca bellekte; ses silinince atılır.

Ortam değişkenleri: ``VOXCPM_MODEL`` (varsayılan ``openbmb/VoxCPM2``), ``VOXCPM_TIMESTEPS``
(varsayılan 10; düşürmek hızlandırır, kaliteyi biraz düşürür), ``VOXCPM_CFG`` (2.0).
"""

import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterator
from typing import Any

import numpy as np

log = logging.getLogger("eva_face.voice")

PROMPT_CACHE_SIZE = 16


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
        self._prompts: OrderedDict[str, Any] = OrderedDict()
        self._fast_path = hasattr(self._model.tts_model, "_generate_with_prompt_cache")

    def forget(self, reference_path: str) -> None:
        with self.lock:
            self._prompts.pop(reference_path, None)

    def _prompt(self, reference_path: str) -> Any:
        """Kilit tutulurken çağrılır."""
        cache = self._prompts.get(reference_path)
        if cache is None:
            cache = self._model.tts_model.build_prompt_cache(reference_wav_path=reference_path)
            self._prompts[reference_path] = cache
            while len(self._prompts) > PROMPT_CACHE_SIZE:
                self._prompts.popitem(last=False)
        else:
            self._prompts.move_to_end(reference_path)
        return cache

    def _chunks(self, text: str, reference_path: str | None) -> Generator[np.ndarray, None, None]:
        if reference_path is not None and self._fast_path:
            try:
                prompt = self._prompt(reference_path)
            except Exception as exc:  # alt seviye yol değişmişse genel yola düş
                log.warning("prompt cache unavailable: %s", type(exc).__name__)
                self._fast_path = False
            else:
                result = self._model.tts_model._generate_with_prompt_cache(
                    target_text=" ".join(text.split()),
                    prompt_cache=prompt,
                    inference_timesteps=self._timesteps,
                    cfg_value=self._cfg,
                    streaming=True,
                )
                try:
                    for wav, _, _ in result:
                        yield wav.squeeze(0).cpu().numpy()
                finally:
                    result.close()
                return
        chunks = self._model.generate_streaming(
            text=text,
            reference_wav_path=reference_path,
            cfg_value=self._cfg,
            inference_timesteps=self._timesteps,
        )
        try:
            yield from chunks
        finally:
            close = getattr(chunks, "close", None)
            if close is not None:
                close()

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
            chunks = self._chunks(text, reference_path)
            try:
                for chunk in chunks:
                    if cancelled():
                        break
                    yield np.asarray(chunk, dtype=np.float32)
            finally:
                chunks.close()
