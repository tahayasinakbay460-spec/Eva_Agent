"""Sahte yüz üreticisi: GPU istemez, uçtan uca tesisatı denemek için.

Fotoğrafı olduğu gibi gösterir; ağız bölgesine ses yüksekliğiyle açılıp kapanan bir elips
çizer ve köşeye "MOCK" yazar. Gerçek dudak senkronu değildir, ama ses-görüntü eşlemesi,
söz kesme ve "konuşmaya başladım / bitirdim" bildirimleri gerçek modeldekiyle aynı yoldan geçer.
"""

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from eva_face.config import FPS, HEIGHT, SAMPLE_RATE, WIDTH
from eva_face.generators import Frame, Pcm

SAMPLES_PER_FRAME = int(SAMPLE_RATE / FPS)
LEVELS = 8  # ağız açıklığı kaç kademede çizilir (kareler önceden hazırlanır, CPU harcamaz)


def _base_image(image: Image.Image | None) -> Image.Image:
    if image is None:
        # Fotoğraf yoksa düz bir siluet.
        base = Image.new("RGBA", (WIDTH, HEIGHT), (40, 44, 60, 255))
        draw = ImageDraw.Draw(base)
        draw.ellipse((WIDTH * 0.3, HEIGHT * 0.15, WIDTH * 0.7, HEIGHT * 0.65), fill=(90, 96, 120))
        draw.rectangle((WIDTH * 0.15, HEIGHT * 0.7, WIDTH * 0.85, HEIGHT), fill=(90, 96, 120))
        return base
    # Kareyi doldurup ortalar (yüz genelde ortada).
    return ImageOps.fit(image.convert("RGBA"), (WIDTH, HEIGHT))


def _render(base: Image.Image, level: int) -> Frame:
    im = base.copy()
    draw = ImageDraw.Draw(im)
    if level > 0:
        cx, cy = WIDTH * 0.5, HEIGHT * 0.66
        half_w = WIDTH * 0.06
        half_h = HEIGHT * 0.006 * level
        draw.ellipse((cx - half_w, cy - half_h, cx + half_w, cy + half_h), fill=(60, 20, 25, 255))
    draw.rectangle((8, 8, 70, 26), fill=(0, 0, 0, 160))
    draw.text((14, 11), "MOCK", fill=(255, 220, 0, 255))
    frame: Frame = np.asarray(im, dtype=np.uint8).copy()
    return frame


class MockFaceStream:
    def __init__(self, image: Image.Image | None) -> None:
        base = _base_image(image)
        self._frames = [_render(base, level) for level in range(LEVELS)]
        self._pending = np.zeros(0, dtype=np.int16)

    def idle_frame(self) -> Frame:
        return self._frames[0]

    def _frame_for(self, chunk: Pcm) -> Frame:
        rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))) / 32768.0
        level = min(LEVELS - 1, int(rms * 4 * LEVELS))
        return self._frames[level]

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        self._pending = np.concatenate([self._pending, pcm])
        out: list[Frame] = []
        while len(self._pending) >= SAMPLES_PER_FRAME:
            out.append(self._frame_for(self._pending[:SAMPLES_PER_FRAME]))
            self._pending = self._pending[SAMPLES_PER_FRAME:]
        return out

    def flush(self) -> list[Frame]:
        if len(self._pending) == 0:
            return []
        frame = self._frame_for(self._pending)
        self._pending = np.zeros(0, dtype=np.int16)
        return [frame]

    def reset(self) -> None:
        self._pending = np.zeros(0, dtype=np.int16)

    def close(self) -> None:
        return None


class MockFaceModel:
    name = "mock"

    def open(self, image: Image.Image | None) -> MockFaceStream:
        return MockFaceStream(image)
