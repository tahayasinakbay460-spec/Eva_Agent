"""İleriye bakan pencereli modeller için ses dilimleyici (AVTR-1 ve Ditto ortak).

İki model de sesi aynı biçimde okur: her adımda ``step`` örneklik (5 kare = 200 ms) yeni ses
için kare üretir, ama bunu yaparken ``window`` örneklik bir pencereye bakar; pencere adımın
ilerisini de kapsar (ağız şekli bir sonraki sesten etkilenir). Bu yüzden bir adımın kareleri,
ardından gelen ~200 ms ses de gelince üretilebilir.

Söz bitince (``flush``) eksik kısım sessizlikle tamamlanır; yalnızca gerçek sese denk gelen
kareler (+ ağzın kapanması için birkaç kare) döner. Kare ile ses sayısı eşleşmeli: video
döngüsü her kareyi sırasıyla 640 örneklik sesle eşler (bkz. ``eva_face.video``).
"""

from collections.abc import Callable

import numpy as np

from eva_face.config import FPS, SAMPLE_RATE
from eva_face.generators import Frame, Pcm

SAMPLES_PER_FRAME = int(SAMPLE_RATE / FPS)
# Söz bitince ağız kapansın diye gerçek sesin ardından eklenen sessiz kare sayısı (~0,24 sn).
TAIL_FRAMES = 6


class WindowedAudio:
    """``generate(window_audio) -> kareler`` çağıran dilimleyici. Ses float32, [-1, 1]."""

    def __init__(
        self,
        *,
        step: int,
        window: int,
        frames_per_step: int,
        generate: Callable[[np.ndarray], list[Frame]],
    ) -> None:
        if window < step or step % SAMPLES_PER_FRAME:
            raise ValueError("window must cover the step; step must be whole frames")
        self.step = step
        self.window = window
        self.frames_per_step = frames_per_step
        self._generate = generate
        self._buf = np.zeros(0, dtype=np.float32)

    @property
    def pending(self) -> int:
        return len(self._buf)

    def push(self, pcm: Pcm) -> list[Frame]:
        self._buf = np.concatenate([self._buf, pcm.astype(np.float32) / 32768.0])
        out: list[Frame] = []
        while len(self._buf) >= self.window:
            out.extend(self._generate(self._buf[: self.window]))
            self._buf = self._buf[self.step :]
        return out

    def flush(self) -> list[Frame]:
        """Kalan gerçek sesin karelerini üretir (sonu sessizlikle tamamlanır)."""
        real = len(self._buf)
        if real == 0:
            return []
        needed = -(-real // SAMPLES_PER_FRAME) + TAIL_FRAMES
        out: list[Frame] = []
        while len(out) < needed:
            if len(self._buf) < self.window:
                self._buf = np.pad(self._buf, (0, self.window - len(self._buf)))
            out.extend(self._generate(self._buf[: self.window]))
            self._buf = self._buf[self.step :]
        self.clear()
        return out[:needed]

    def silence(self, samples: int) -> list[Frame]:
        """Dinleme hali: bekleyen ses yokken sessizlikten tam ``samples`` kadar kare üretir.
        İleriye bakmaya gerek yok (zaten sessizlik), gecikme olmaz."""
        frames = samples // SAMPLES_PER_FRAME
        zeros = np.zeros(self.window, dtype=np.float32)
        out: list[Frame] = []
        while len(out) < frames:
            out.extend(self._generate(zeros))
        return out[:frames]

    def clear(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
