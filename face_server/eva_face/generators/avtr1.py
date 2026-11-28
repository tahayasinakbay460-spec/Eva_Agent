"""AVTR-1 üreticisi (GPU). github.com/avaturn-live/avtr-1

Tek fotoğraftan, sesle sürülen konuşan yüz; susarken de mikro hareket (dinleme) üretir.
Yazarların ``scripts/generate_offline.py`` döngüsünün canlı sesle beslenen hali:

- ``Pipeline.from_artifacts`` motorları (TensorRT) bir kez yükler; ağırlıklar ortak.
- Kullanıcının fotoğrafı ``AvatarLoader.load`` ile "avatar"a çevrilir (yüz bulma + kırpma +
  görünüş çıkarımı; görüşme başına bir kez). Yükleyici yalnızca dosya yolu aldığı için
  fotoğraf geçici bir PNG'ye yazılır ve hemen silinir.
- ``process_chunk(avatar, Chunk(audio_speech, audio_listen), state, options)`` her çağrıda
  5 kare (200 ms) üretir; ``state`` görüşmenin hareket hafızasıdır.

LİSANS UYARISI (2026-11-28): model ağırlıkları "AVTR-1 Community License" (yıllık geliri 10 M$
altına ticari serbest), ama ``avtr1_renderer`` kodu PolyForm Noncommercial: ticari kullanım
için Avaturn'dan ayrıca lisans gerekir. Ayrıca yüz bulma InsightFace (ticari olmayan). Bu
üretici şimdilik yalnızca DENEME içindir; seçilirse lisans çözülmeden yayına alınmaz.

Ortam değişkenleri: ``AVTR1_DIR`` (repo klasörü), ``AVTR1_BG`` (arka plan id'si; varsayılan
``transparent`` → ``AVTR1_BG_COLOR`` rengine oturtulur), ``AVTR1_CFG`` (ses/kp yönlendirme
gücü, ör. ``2.0,2.0,3.0``).
"""

import os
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
from eva_face.generators.windowed import SAMPLES_PER_FRAME, WindowedAudio


def _hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


class AVTR1FaceModel:
    name = "avtr1"

    def __init__(self, repo_dir: str) -> None:
        sys.path.insert(0, os.path.join(repo_dir, "src"))
        from avtr1_renderer.avatar_loader import AvatarLoader
        from avtr1_renderer.pipeline import Pipeline
        from avtr1_renderer.types import Chunk, RenderOptions

        self._chunk_cls = Chunk
        self._loader_cls = AvatarLoader
        bg = os.environ.get("AVTR1_BG", "transparent")
        self._transparent = bg == "transparent"
        cfg = [float(x) for x in os.environ.get("AVTR1_CFG", "2.0,2.0,3.0").split(",")]
        self._options = RenderOptions(
            pixel_format="yuv_i420_stacked_alpha" if self._transparent else "yuv_i420",
            bg_id=bg,
            cfg_self_audio=cfg[0],
            cfg_other_audio=cfg[1],
            cfg_kp=cfg[2],
            stream_frames=False,
        )
        self._bg = np.array(_hex_rgb(os.environ.get("AVTR1_BG_COLOR", "#1d1714")), np.float32)
        self.pipeline, _ = Pipeline.from_artifacts(avatar_ids=[], out_size=(HEIGHT, WIDTH))
        mg = self.pipeline._motion_generator
        self.frames_per_step = int(mg.chunk_size)
        self.step = int(mg.chunk_size * mg.frame_len)
        self.window = int((mg.chunk_size + mg.future_size) * mg.frame_len + mg.audio_shift)
        self._loader = self._find_loader()
        self.lock = threading.Lock()
        self.bench_fps: float | None = None
        self._bench()

    @classmethod
    def from_env(cls) -> "AVTR1FaceModel":
        return cls(os.environ.get("AVTR1_DIR", "/workspace/avtr-1"))

    def _find_loader(self) -> Any:
        """``from_artifacts`` yükleyiciyi dışarı vermiyor; boru hattının içinden bulunur."""
        for value in vars(self.pipeline).values():
            if isinstance(value, self._loader_cls):
                return value
        raise RuntimeError(
            "AVTR-1: AvatarLoader not found on Pipeline; check avtr1_renderer.pipeline version"
        )

    def _bench(self) -> None:
        # İlk çağrı (motor ısınması) yavaş; sonra gerçek hızı ölç (kare/sn).
        sample = Image.new("RGB", (WIDTH, HEIGHT), (128, 128, 128))
        try:
            stream = self.open(sample)
        except RuntimeError:
            return  # düz gri görüntüde yüz yok; hız ilk gerçek görüşmede belli olur
        zeros = np.zeros(self.window, np.float32)
        stream._run(zeros)
        start = time.perf_counter()
        for _ in range(3):
            stream._run(zeros)
        self.bench_fps = round(self.frames_per_step * 3 / (time.perf_counter() - start), 1)
        stream.close()

    def make_avatar(self, image: Image.Image) -> Any:
        # Fotoğraf diske yalnızca yükleyici okuyana kadar yazılır (0600, hemen silinir).
        fd, path = tempfile.mkstemp(suffix=".png")
        try:
            with os.fdopen(fd, "wb") as fh:
                image.convert("RGB").save(fh, format="PNG")
            with self.lock:
                return self._loader.load(path, avatar_id=f"s{time.monotonic_ns()}")
        finally:
            Path(path).unlink(missing_ok=True)

    def to_rgba(self, frame: Any) -> Frame:
        import cv2

        h, w = int(frame.height), int(frame.width)
        data = np.asarray(frame.data)
        if self._transparent:
            # Y, AY, U, AU, V, AV ardışık; renkli kısım I420'ye toplanır, alfa ayrı.
            q = h // 4
            y, a = data[:h], data[h : 2 * h]
            u = data[2 * h : 2 * h + q]
            v = data[2 * h + 2 * q : 2 * h + 3 * q]
            rgb = cv2.cvtColor(np.concatenate([y, u, v]), cv2.COLOR_YUV2RGB_I420)
            alpha = a.astype(np.float32)[..., None] / 255.0
            rgb = (rgb.astype(np.float32) * alpha + self._bg * (1 - alpha)).astype(np.uint8)
        else:
            rgb = cv2.cvtColor(data, cv2.COLOR_YUV2RGB_I420)
        if (h, w) != (HEIGHT, WIDTH):
            rgb = cv2.resize(rgb, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        out = np.empty((HEIGHT, WIDTH, 4), np.uint8)
        out[..., :3] = rgb
        out[..., 3] = 255
        return out

    def open(self, image: Image.Image | None) -> "AVTR1Stream":
        if image is None:
            raise RuntimeError("AVTR-1 needs a face photo")
        return AVTR1Stream(self, self.make_avatar(image))


class AVTR1Stream:
    def __init__(self, model: AVTR1FaceModel, avatar: Any) -> None:
        self._m = model
        self._avatar = avatar
        self._state: Any = None  # hareket hafızası; söz kesilince de korunur (ışınlanma olmaz)
        self._audio = WindowedAudio(
            step=model.step,
            window=model.window,
            frames_per_step=model.frames_per_step,
            generate=self._run,
        )
        self._idle: Frame | None = None

    def _run(self, window: np.ndarray) -> list[Frame]:
        m = self._m
        speech = np.ascontiguousarray(window, dtype=np.float32)
        listen = np.zeros_like(speech)  # karşı tarafın sesi yüz sunucusuna gelmiyor
        with m.lock:
            self._state, frames = m.pipeline.process_chunk(
                self._avatar,
                m._chunk_cls(audio_speech=speech, audio_listen=listen),
                self._state,
                m._options,
            )
            out = [m.to_rgba(f) for f in frames]
        if out:
            self._idle = out[-1]
        return out

    def idle_frame(self) -> Frame:
        if self._idle is None:
            self._audio.silence(SAMPLES_PER_FRAME)
        assert self._idle is not None
        return self._idle

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        if self._audio.pending == 0 and not pcm.any():
            # Video döngüsünün dinleme paketi (sessizlik): ileriye bakmadan üret.
            return self._audio.silence(len(pcm))
        return self._audio.push(pcm)

    def flush(self) -> list[Frame]:
        return self._audio.flush()

    def reset(self) -> None:
        self._audio.clear()

    def close(self) -> None:
        self._avatar = self._state = None
