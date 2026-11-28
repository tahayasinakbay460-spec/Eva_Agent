"""Ditto üreticisi (GPU). github.com/antgroup/ditto-talkinghead (Apache-2.0)

Yazarların "online" modu (``stream_pipeline_online.StreamSDK``) canlı sesle beslenir:

- ``StreamSDK(cfg_pkl, data_root)`` motorları (TensorRT) yükler; ``setup(foto, ...)`` yüzü
  kaydeder ve iş parçacıklarını başlatır; ``run_chunk(6480 örnek, (3, 5, 2))`` her çağrıda
  200 ms'lik yeni ses için özellik çıkarıp kuyruğa koyar.
- Kareler ayrı bir iş parçacığında, ``sdk.writer(kare_rgb)`` çağrısıyla çıkar. Yazıcıyı kendi
  toplayıcımızla değiştiriyoruz: kareler mp4'e değil, bize gelir.
- Model içeride ses biriktirir (ilk karelere kadar ~2-3 sn); kareler sıralı çıkar. Kaç kare
  "yolda" olduğunu sayarız: söz kesilince yoldaki kareler atılır, söz bitince sesin tüm
  kareleri gelene kadar sessizlik eklenir.

Her görüşme kendi ``StreamSDK``'sını açar (yazarların SDK'sı tek yüz, tek akış içindir); GPU
başına aynı anda 1 görüşme önerilir (``FACE_SESSIONS_PER_GPU=1``).

Ortam değişkenleri: ``DITTO_DIR`` (repo klasörü), ``DITTO_CFG`` (varsayılan
``checkpoints/ditto_cfg/v0.4_hubert_cfg_trt_online.pkl``), ``DITTO_DATA`` (varsayılan
``checkpoints/ditto_trt_Ampere_Plus``).
"""

import os
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from eva_face.config import HEIGHT, WIDTH
from eva_face.generators import Frame, Pcm
from eva_face.generators.windowed import SAMPLES_PER_FRAME, TAIL_FRAMES

# Pencere: 3 kare geçmiş + 5 kare yeni + 2 kare ileri (yazarların varsayılanı).
CHUNKSIZE = (3, 5, 2)
PAST = CHUNKSIZE[0] * SAMPLES_PER_FRAME  # zaten karesi üretilmiş, bağlam için tutulan ses
STEP = CHUNKSIZE[1] * SAMPLES_PER_FRAME  # 3200 örnek = 5 kare = 200 ms
WINDOW = int(sum(CHUNKSIZE) * 0.04 * 16000) + 80  # 6480 (yazarların split_len'i)
# Görüşmenin en uzun süresi (kare): SDK göz kırpma/bitiş için toplam kare sayısını ister.
MAX_FRAMES = 25 * 3600
# Söz bitince gerçek sesin kareleri en fazla bu kadar beklenir.
FLUSH_TIMEOUT_S = 8.0


class _Collector:
    """SDK'nın yazıcısı yerine geçer: kareyi kuyruğa koyar (SDK'nın iş parçacığında)."""

    def __init__(self, inner: Any) -> None:
        self.frames: queue.Queue[np.ndarray] = queue.Queue()
        self._inner = inner

    def __call__(self, img: np.ndarray, fmt: str = "rgb") -> None:
        self.frames.put(img if fmt == "rgb" else img[..., ::-1])

    def close(self) -> None:
        if self._inner is not None:
            self._inner.close()


def _to_rgba(rgb: np.ndarray) -> Frame:
    if rgb.shape[:2] != (HEIGHT, WIDTH):
        rgb = np.asarray(Image.fromarray(rgb).resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR))
    out = np.empty((HEIGHT, WIDTH, 4), np.uint8)
    out[..., :3] = rgb
    out[..., 3] = 255
    return out


class DittoFaceModel:
    name = "ditto"
    bench_fps: float | None = None

    def __init__(self, repo_dir: str, cfg_pkl: str, data_root: str) -> None:
        os.chdir(repo_dir)  # yazarların kodu göreli yollarla çalışıyor
        sys.path.insert(0, repo_dir)
        from stream_pipeline_online import StreamSDK

        self._sdk_cls = StreamSDK
        self._cfg = cfg_pkl
        self._data = data_root
        self._tmp = tempfile.mkdtemp(prefix="ditto_")

    @classmethod
    def from_env(cls) -> "DittoFaceModel":
        repo = os.environ.get("DITTO_DIR", "/workspace/ditto-talkinghead")
        cfg = os.environ.get(
            "DITTO_CFG", os.path.join(repo, "checkpoints/ditto_cfg/v0.4_hubert_cfg_trt_online.pkl")
        )
        data = os.environ.get("DITTO_DATA", os.path.join(repo, "checkpoints/ditto_trt_Ampere_Plus"))
        return cls(repo, cfg, data)

    def open(self, image: Image.Image | None) -> "DittoStream":
        if image is None:
            raise RuntimeError("Ditto needs a face photo")
        return DittoStream(self, image)


class DittoStream:
    def __init__(self, model: DittoFaceModel, image: Image.Image) -> None:
        self._sdk = model._sdk_cls(model._cfg, model._data)
        fd, path = tempfile.mkstemp(suffix=".png", dir=model._tmp)
        out = os.path.join(model._tmp, f"{os.path.basename(path)}.mp4")
        try:
            with os.fdopen(fd, "wb") as fh:
                image.convert("RGB").save(fh, format="PNG")
            self._sdk.setup(path, out, online_mode=True, N_d=MAX_FRAMES)
        finally:
            Path(path).unlink(missing_ok=True)  # yüz kaydedildi; fotoğraf diskte kalmaz
        self._out_tmp = out + ".tmp.mp4"
        self._sdk.setup_Nd(N_d=MAX_FRAMES)
        self._collector = _Collector(getattr(self._sdk, "writer", None))
        self._sdk.writer = self._collector
        # Yazarların başlangıcı: geçmiş yerine 3 kare sessizlik.
        self._buf = np.zeros(PAST, dtype=np.float32)
        self._fed = 0  # SDK'ya verilen sesin kare karşılığı
        self._got = 0  # SDK'dan gelen kare
        self._skip = 0  # söz kesildiği için atılacak, yoldaki kareler
        self._lock = threading.Lock()
        self._idle = _to_rgba(np.asarray(image.convert("RGB")))

    def _feed(self) -> None:
        while len(self._buf) >= WINDOW:
            self._sdk.run_chunk(self._buf[:WINDOW], CHUNKSIZE)
            self._buf = self._buf[STEP:]
            self._fed += CHUNKSIZE[1]

    def _drain(self, *, wait_for: int = 0, timeout: float = 0.0) -> list[Frame]:
        """Gelmiş kareleri alır; ``wait_for`` kadar kare gelene dek ``timeout`` bekleyebilir."""
        out: list[Frame] = []
        deadline = time.monotonic() + timeout
        while True:
            try:
                remaining = deadline - time.monotonic()
                block = len(out) < wait_for and remaining > 0
                rgb = self._collector.frames.get(block=block, timeout=max(remaining, 0.01))
            except queue.Empty:
                break
            self._got += 1
            if self._skip > 0:
                self._skip -= 1
                continue
            out.append(_to_rgba(rgb))
        if out:
            self._idle = out[-1]
        return out

    def idle_frame(self) -> Frame:
        return self._idle

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        with self._lock:
            self._buf = np.concatenate([self._buf, pcm.astype(np.float32) / 32768.0])
            self._feed()
            return self._drain()

    def flush(self) -> list[Frame]:
        with self._lock:
            # Gerçek sesin tamamı (+ ağız kapanışı) SDK'ya girsin diye sonu sessizlikle tamamla.
            unsent = max(0, len(self._buf) - PAST)  # başındaki PAST zaten karelendi
            real_frames = -(-unsent // SAMPLES_PER_FRAME) + TAIL_FRAMES
            target = self._fed + real_frames
            while self._fed < target:
                self._pad_step()
            need = target - self._got - self._skip  # bu sözden dönmesi gereken kare
            frames: list[Frame] = []
            deadline = time.monotonic() + FLUSH_TIMEOUT_S
            # Model sesi içeride biriktiriyor: son kareler ancak arkadan ses gelince çıkar.
            # Sözün tüm kareleri gelene kadar küçük sessizlik parçaları verilir.
            while len(frames) < need and time.monotonic() < deadline:
                frames += self._drain(wait_for=need - len(frames), timeout=0.05)
                if len(frames) < need:
                    self._pad_step()
            # Fazladan çıkan ve hâlâ yolda olan sessizlik kareleri sonraki söze karışmasın.
            frames = frames[:need]
            self._skip = self._fed - self._got
            self._buf = np.zeros(PAST, dtype=np.float32)
            return frames

    def _pad_step(self) -> None:
        self._buf = np.concatenate([self._buf, np.zeros(STEP, np.float32)])
        self._feed()

    def reset(self) -> None:
        with self._lock:
            # Yoldaki kareler (kesilen söze ait) gelince atılır.
            self._drain()
            self._skip = self._fed - self._got
            self._buf = np.zeros(PAST, dtype=np.float32)

    def close(self) -> None:
        try:
            self._sdk.close()
        finally:
            Path(self._out_tmp).unlink(missing_ok=True)
