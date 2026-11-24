"""SoulX-FlashHead üreticisi (GPU). github.com/Soul-AILab/SoulX-FlashHead

Yazarların kendi "stream" çıkarım döngüsünün (``generate_video.py --audio_encode_mode stream``)
aynısıdır, yalnızca dosya yerine canlı sesle beslenir:

- Ses dilimlere bölünür (Lite: 24 kare = 0,96 sn). Her dilim son 8 sn'lik ses penceresine
  eklenir, wav2vec2 ile özellik çıkarılır, model bir paket kare üretir.
- Model bir önceki paketin son karelerini ("hareket hafızası") hatırlar; paketler birbirinin
  devamı olur. Bu hafıza görüşmeye özeldir, model ağırlıkları ise ortaktır.
- GPU aynı anda tek paket üretir (kilit); birden fazla görüşme sırayla GPU'yu kullanır.

Ortam değişkenleri: ``FLASHHEAD_DIR`` (repo klasörü; içinde ``models/``), ``FLASHHEAD_MODEL``
(``lite`` | ``pro``, varsayılan lite).
"""

import os
import sys
import threading
import time
from collections import deque
from typing import Any

import numpy as np
from PIL import Image

from eva_face.config import FPS, HEIGHT, SAMPLE_RATE, WIDTH
from eva_face.generators import Frame, Pcm

SAMPLES_PER_FRAME = int(SAMPLE_RATE / FPS)
# Söz bitince ağız kapansın diye gerçek sesin ardından eklenen sessiz kare sayısı (~0,24 sn).
TAIL_FRAMES = 6


def _to_rgba(frames: Any) -> list[Frame]:
    """Modelin çıktısı (T, H, W, 3) 0-255 float tensör → RGBA uint8 kareler."""
    arr = frames.to("cpu").numpy().astype(np.uint8)
    alpha = np.full((*arr.shape[:3], 1), 255, dtype=np.uint8)
    rgba = np.concatenate([arr, alpha], axis=-1)
    return [np.ascontiguousarray(f) for f in rgba]


class FlashHeadFaceModel:
    name = "flashhead"

    def __init__(self, repo_dir: str, model_type: str) -> None:
        # FlashHead kendi config'ini göreli yoldan okuyor; repo klasöründen çalışmalı.
        os.chdir(repo_dir)
        sys.path.insert(0, repo_dir)
        from flash_head import inference as fh
        from flash_head.utils.utils import resize_and_centercrop

        self._fh = fh
        self._resize = resize_and_centercrop
        self.pipeline = fh.get_pipeline(
            world_size=1,
            ckpt_dir=os.path.join(repo_dir, "models", "SoulX-FlashHead-1_3B"),
            model_type=model_type,
            wav2vec_dir=os.path.join(repo_dir, "models", "wav2vec2-base-960h"),
        )
        # Zaman adımları vb. için yazarların hazırlığı; örnek yüzle bir kez.
        fh.get_base_data(
            self.pipeline,
            cond_image_path_or_dir=os.path.join(repo_dir, "examples", "girl.png"),
            base_seed=42,
            use_face_crop=False,
        )
        self.params = fh.get_infer_params()
        self.lock = threading.Lock()
        # İlk çağrı (derleme vb.) yavaş; kullanıcı beklemesin diye açılışta bir kez.
        warm = self.open(None)
        warm.push_audio(np.zeros(warm.slice_samples, dtype=np.int16))
        # Sonra gerçek hızı ölç: bu GPU gerçek zamanı (25 kare/sn) tutuyor mu? Sunucu durum
        # ucunda bildirir; tutmuyorsa kullanıcıya görüşme açılmadan anlaşılır (2026-11-24).
        noise = (np.random.default_rng(0).standard_normal(warm.slice_samples) * 3000).astype(
            np.int16
        )
        warm.push_audio(noise)
        start = time.perf_counter()
        for _ in range(3):
            warm.push_audio(noise)
        elapsed = (time.perf_counter() - start) / 3
        self.bench_fps: float = round(warm.slice_frames / elapsed, 1)
        warm.close()

    @classmethod
    def from_env(cls) -> "FlashHeadFaceModel":
        repo = os.environ.get("FLASHHEAD_DIR", "/root/SoulX-FlashHead")
        return cls(repo, os.environ.get("FLASHHEAD_MODEL", "lite"))

    def encode_face(self, image: Image.Image) -> dict[str, Any]:
        """Fotoğrafı modelin "referans yüz" durumuna çevirir (yazarların prepare_params'ı)."""
        p = self.pipeline
        with self.lock:
            tensor = self._resize(image.convert("RGB"), (p.target_h, p.target_w)).to(
                p.device, dtype=p.param_dtype
            )
            tensor = (tensor / 255 - 0.5) * 2
            ref_latent = p.vae.encode(tensor.repeat(1, 1, p.frame_num, 1, 1))
        return {"cond": tensor, "ref": ref_latent}

    def default_face(self) -> dict[str, Any]:
        p = self.pipeline
        return {"cond": p.original_color_reference, "ref": p.ref_img_latent}

    def open(self, image: Image.Image | None) -> "FlashHeadStream":
        face = self.default_face() if image is None else self.encode_face(image)
        return FlashHeadStream(self, face)


class FlashHeadStream:
    def __init__(self, model: FlashHeadFaceModel, face: dict[str, Any]) -> None:
        self._m = model
        prm = model.params
        self._motion_num = prm["motion_frames_num"]
        self.slice_frames = prm["frame_num"] - self._motion_num
        self.slice_samples = self.slice_frames * SAMPLES_PER_FRAME
        self._cache_len = SAMPLE_RATE * prm["cached_audio_duration"]
        self._audio_end = prm["cached_audio_duration"] * prm["tgt_fps"]
        self._audio_start = self._audio_end - prm["frame_num"]
        self._window: deque[float] = deque([0.0] * self._cache_len, maxlen=self._cache_len)
        self._pending = np.zeros(0, dtype=np.float32)
        self._cond = face["cond"]
        self._ref = face["ref"]
        self._motion = self._ref[:, :1].clone()
        self._idle = self._render_idle()

    def _render_idle(self) -> Frame:
        img = ((self._cond[0, :, 0].float() + 1) / 2 * 255).clamp(0, 255)
        arr = img.permute(1, 2, 0).to("cpu").numpy().astype(np.uint8)
        if arr.shape[:2] != (HEIGHT, WIDTH):
            arr = np.asarray(Image.fromarray(arr).resize((WIDTH, HEIGHT)))
        alpha = np.full((*arr.shape[:2], 1), 255, dtype=np.uint8)
        return np.ascontiguousarray(np.concatenate([arr, alpha], axis=-1))

    def idle_frame(self) -> Frame:
        return self._idle

    def _generate(self, chunk: np.ndarray) -> list[Frame]:
        m = self._m
        p = m.pipeline
        self._window.extend(chunk.tolist())
        with m.lock:
            # Ortak boru hattına bu görüşmenin yüzünü ve hareket hafızasını yükle.
            p.original_color_reference = self._cond
            p.ref_img_latent = self._ref
            p.latent_motion_frames = self._motion
            emb = m._fh.get_audio_embedding(
                p, np.array(self._window), self._audio_start, self._audio_end
            )
            video = m._fh.run_pipeline(p, emb)[self._motion_num :]
            self._motion = p.latent_motion_frames
            frames = _to_rgba(video)
        return frames

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        audio = pcm.astype(np.float32) / 32768.0
        self._pending = np.concatenate([self._pending, audio])
        out: list[Frame] = []
        while len(self._pending) >= self.slice_samples:
            out.extend(self._generate(self._pending[: self.slice_samples]))
            self._pending = self._pending[self.slice_samples :]
        return out

    def flush(self) -> list[Frame]:
        n = len(self._pending)
        frames: list[Frame] = []
        if n > 0:
            # Son yarım dilim sessizlikle tamamlanır. Gerçek sese denk gelen karelere birkaç
            # sessiz kare eklenir: söz ağız açıkken donup kalmasın, kapanarak bitsin.
            chunk = np.pad(self._pending, (0, self.slice_samples - n))
            needed = min(-(-n // SAMPLES_PER_FRAME) + TAIL_FRAMES, self.slice_frames)
            frames = self._generate(chunk)[:needed]
        self._end_turn()
        return frames

    def reset(self) -> None:
        self._end_turn()

    def close(self) -> None:
        # GPU'daki referans yüz ve hareket hafızası serbest kalsın.
        self._cond = self._ref = self._motion = None

    def _end_turn(self) -> None:
        # Söz bitti / kesildi: bekleyen ses ve ses geçmişi atılır. Hareket hafızası KORUNUR:
        # ekranda son üretilen kare duruyor; bir sonraki söz oradan devam eder. Fotoğraf pozuna
        # dönmek baş çevrilmişken bir anda zıplamaya ("ışınlanma") yol açıyordu.
        self._pending = np.zeros(0, dtype=np.float32)
        self._window = deque([0.0] * self._cache_len, maxlen=self._cache_len)
