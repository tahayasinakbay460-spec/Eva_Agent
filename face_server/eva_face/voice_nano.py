"""VoxCPM2'nin hızlı motoru: Nano-vLLM (github.com/a710128/nanovllm-voxcpm, MIT).

Aynı model ağırlıkları (``openbmb/VoxCPM2``), farklı çalıştırıcı: vLLM tarzı sayfalı bellek +
CUDA graph. Kendi ölçümlerinde RTX 4090'da RTF 0,3 → 0,13 (cümleyi ~2,3 kat hızlı üretir) ve
aynı anda gelen istekleri birlikte işler (iki görüşme birbirini sıraya sokmaz).

Kaynağa göre (``nanovllm_voxcpm/llm.py`` ve ``models/voxcpm2/server.py``, v2.0.5, 2026-12-04):

- ``VoxCPM.from_pretrained(model=..., devices=[0], gpu_memory_utilization=..., ...)`` çalışan bir
  olay döngüsü içinde çağrılırsa ``AsyncVoxCPM2ServerPool`` döner; GPU işini ayrı bir süreçte
  (spawn) yapar. ``await pool.wait_for_ready()`` ile hazır olması beklenir.
- ``pool.generate(target_text=..., cfg_value=..., ref_audio_latents=...)``: async üreteç; her
  adımda yeni üretilen sesi (float32, ``get_model_info()["sample_rate"]`` hızında) verir. Üreteç
  erken kapatılırsa (söz kesme) motor o isteği iptal eder.
- Klon ses: ``encode_latents(wav_bytes, "wav")`` referans kaydı bir kez işler; sonuç her cümlede
  ``ref_audio_latents`` olarak verilir (metni gerekmez). Ses başına bir kez yapılır, bellekte
  küçük bir önbellekte durur (mevcut motordaki gibi).
- Ses tasarımı (``design:``) metnin başındaki parantezle yapılır; model aynı olduğu için aynı
  çalışması beklenir (ilk görüşmede kulakla doğrulanacak).

Bellek: motor, GPU belleğinin ``VOXCPM_NANO_GPU_UTIL`` oranına kadar (yüz modelinin kullandığı
dahil) KV önbelleği ayırır. Yüz modeli önce yüklenir; görüşme açıldıkça yüz biraz daha bellek
istediği için oran bilerek düşük (varsayılan 0,75). Taşma olursa düşürülür.

Ayarlar (RunPod endpoint ortamı): ``VOXCPM_NANO_GPU_UTIL`` (0,75), ``VOXCPM_NANO_MAX_SEQS``
(aynı anda en çok cümle, 4), ``VOXCPM_TIMESTEPS`` (10), ``VOXCPM_CFG`` (2.0), ``VOXCPM_MODEL``.
"""

import asyncio
import atexit
import concurrent.futures
import contextlib
import logging
import os
import queue
import threading
import time
import wave
from collections import OrderedDict
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any, Protocol, TypeVar

import numpy as np

log = logging.getLogger("eva_face.voice")

T = TypeVar("T")

PROMPT_CACHE_SIZE = 16
STARTUP_TIMEOUT_S = 1800.0  # ilk açılışta CUDA graph yakalama ve indirme uzun sürebilir
CHUNK_TIMEOUT_S = 30.0  # bir ses parçası bu kadar gecikirse üretim hata sayılır
ENCODE_TIMEOUT_S = 180.0  # klon örneğini ilk işleyişte motor derlenir (ölçüm: ~40 sn)
_END = object()


def _wav_bytes(audio: np.ndarray, rate: int) -> bytes:
    """float32 sesi 16 bit mono WAV'a çevirir (ısınmada örnek kayıt olarak)."""
    import io

    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class NanoPool(Protocol):
    """``AsyncVoxCPM2ServerPool``'un kullandığımız kısmı (testler sahtesini verir)."""

    async def wait_for_ready(self) -> None: ...

    async def get_model_info(self) -> Any: ...

    async def encode_latents(self, wav: bytes, wav_format: str) -> bytes: ...

    def generate(
        self, target_text: str, *, cfg_value: float, ref_audio_latents: bytes | None
    ) -> AsyncGenerator[Any, None]: ...

    async def stop(self) -> None: ...


def _default_pool() -> NanoPool:
    """Çalışan olay döngüsü içinde çağrılır (havuz o döngüye bağlanır)."""
    from nanovllm_voxcpm import VoxCPM

    pool: NanoPool = VoxCPM.from_pretrained(
        model=os.environ.get("VOXCPM_MODEL", "openbmb/VoxCPM2"),
        inference_timesteps=int(os.environ.get("VOXCPM_TIMESTEPS", "10")),
        max_num_seqs=int(os.environ.get("VOXCPM_NANO_MAX_SEQS", "4")),
        max_num_batched_tokens=8192,
        max_model_len=4096,
        gpu_memory_utilization=float(os.environ.get("VOXCPM_NANO_GPU_UTIL", "0.75")),
        devices=[0],
    )
    return pool


class NanoVoxCPMEngine:
    name = "voxcpm2-nano"

    def __init__(
        self, make_pool: Callable[[], NanoPool] = _default_pool, *, warm_up: bool | None = None
    ) -> None:
        # Havuz async; sunucumuzun ses yolu ise iş parçacığında senkron üretici bekliyor.
        # Havuz kendi olay döngüsünde (ayrı iş parçacığı) yaşar, köprü kuyrukla kurulur.
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="voxcpm-nano", daemon=True
        )
        self._thread.start()
        self._cfg = float(os.environ.get("VOXCPM_CFG", "2.0"))
        self._latents: OrderedDict[str, bytes] = OrderedDict()
        self._cache_lock = threading.Lock()

        async def start() -> NanoPool:
            pool = make_pool()
            await pool.wait_for_ready()
            return pool

        try:
            self._pool = self._call(start(), STARTUP_TIMEOUT_S)
            info = self._call(self._pool.get_model_info(), 60)
        except BaseException:
            self._loop.call_soon_threadsafe(self._loop.stop)
            raise
        self.sample_rate = int(info["sample_rate"])
        atexit.register(self.close)
        self._resampler: Callable[[np.ndarray, int, int], np.ndarray] | None = None
        if warm_up is None:
            warm_up = os.environ.get("VOXCPM_NANO_WARMUP", "1") == "1"
        if warm_up:
            self._warm_up()

    def _warm_up(self) -> None:
        """Açılışta bir kez tarif sesi ve klon sesi üretir. Motor ilk kullanımda kendini
        derliyor: ölçümde (4090, 2026-12-05) ilk klon cümlesi 40 sn sürdü, sonrakiler 0,03 sn'de
        başladı. Bu bekleme görüşmede değil açılışta olsun diye. Üretilen ses klonun örnek kaydı
        olarak kullanılır (gerçek kişi sesi gerekmez)."""
        started = time.monotonic()
        chunks = list(self.stream("Merhaba, nasılsın? Bugün hava çok güzel.", None, lambda: False))
        audio = np.concatenate(chunks) if chunks else np.zeros(self.sample_rate, np.float32)
        latents = self._call(
            self._pool.encode_latents(_wav_bytes(audio, self.sample_rate), "wav"), ENCODE_TIMEOUT_S
        )
        for _ in self._generate("Peki sen ne yaptın bugün?", latents, lambda: False):
            pass
        log.info("nano voice warm-up done in %.0f s", time.monotonic() - started)

    def _call(self, coro: Coroutine[Any, Any, T], timeout: float) -> T:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def close(self) -> None:
        """Motorun GPU sürecini kapatır (sunucu kapanırken)."""
        if not self._loop.is_running():
            return
        with contextlib.suppress(Exception):
            self._call(self._pool.stop(), 15)
        self._loop.call_soon_threadsafe(self._loop.stop)

    def forget(self, reference_path: str) -> None:
        with self._cache_lock:
            self._latents.pop(reference_path, None)

    def _reference(self, reference_path: str) -> bytes:
        with self._cache_lock:
            cached = self._latents.get(reference_path)
            if cached is not None:
                self._latents.move_to_end(reference_path)
                return cached
        wav = Path(reference_path).read_bytes()
        latents = self._call(self._pool.encode_latents(wav, "wav"), ENCODE_TIMEOUT_S)
        with self._cache_lock:
            self._latents[reference_path] = latents
            while len(self._latents) > PROMPT_CACHE_SIZE:
                self._latents.popitem(last=False)
        return latents

    def resample(self, audio: np.ndarray, rate: int) -> np.ndarray:
        if rate == self.sample_rate:
            return audio
        if self._resampler is None:
            import torch
            import torchaudio

            def _torch_resample(a: np.ndarray, src: int, dst: int) -> np.ndarray:
                tensor = torch.from_numpy(np.ascontiguousarray(a, dtype=np.float32))
                out: np.ndarray = torchaudio.functional.resample(tensor, src, dst).numpy()
                return out

            self._resampler = _torch_resample
        return self._resampler(audio, self.sample_rate, rate)

    def stream(
        self, text: str, reference_path: str | None, cancelled: Callable[[], bool]
    ) -> Iterator[np.ndarray]:
        ref = self._reference(reference_path) if reference_path is not None else None
        return self._generate(text, ref, cancelled)

    def _generate(
        self, text: str, ref: bytes | None, cancelled: Callable[[], bool]
    ) -> Iterator[np.ndarray]:
        out: queue.Queue[Any] = queue.Queue()

        async def run() -> None:
            try:
                gen = self._pool.generate(
                    target_text=" ".join(text.split()), cfg_value=self._cfg, ref_audio_latents=ref
                )
                try:
                    async for wav in gen:
                        out.put(wav)
                        if cancelled():
                            break
                finally:
                    # Erken kapatma motora "iptal" gönderir (söz kesme: GPU boşuna çalışmasın).
                    await gen.aclose()
            except Exception as exc:
                out.put(exc)
            finally:
                out.put(_END)

        task: concurrent.futures.Future[None] = asyncio.run_coroutine_threadsafe(run(), self._loop)
        try:
            while True:
                try:
                    item = out.get(timeout=CHUNK_TIMEOUT_S)
                except queue.Empty as exc:
                    raise TimeoutError("voice chunk timeout") from exc
                if item is _END:
                    return
                if isinstance(item, BaseException):
                    raise item
                if cancelled():
                    return
                yield np.asarray(item, dtype=np.float32).reshape(-1)
        finally:
            if not task.done():
                task.cancel()
