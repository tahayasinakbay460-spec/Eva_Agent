"""Yüz üreticileri: sesten konuşan yüz kareleri üreten modeller.

Model ile LiveKit tesisatı ayrıdır. Model yalnızca ``FaceModel`` / ``FaceStream`` arayüzünü
uygular (sayılar girer, kareler çıkar); odaya bağlanma, ses-görüntü eşleme ve söz kesme
``eva_face.video`` içindedir. Yeni bir model (ör. FlashHead) eklemek = bu arayüzü uygulamak.
"""

from typing import Protocol

import numpy as np
from numpy.typing import NDArray
from PIL import Image

# Bir kare: (yükseklik, genişlik, 4) RGBA, uint8.
Frame = NDArray[np.uint8]
# Ses: 16 kHz, mono, int16 örnekler.
Pcm = NDArray[np.int16]


class FaceStream(Protocol):
    """Tek bir görüşmenin yüz durumu (model ağırlıkları değil; onlar ``FaceModel``'de ortak)."""

    def idle_frame(self) -> Frame:
        """Kimse konuşmazken gösterilecek kare (dinleme hali)."""
        ...

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        """Yeni sesi alır, hazır olan kareleri döndürür (sıfır ya da daha fazla).

        Her kare tam olarak ``SAMPLE_RATE / FPS`` (16000 / 25 = 640) örnek sese karşılık gelir;
        model ses biriktirip kareleri toplu üretebilir. Ağır iş: ayrı bir iş parçacığında çağrılır.
        """
        ...

    def flush(self) -> list[Frame]:
        """Söz bitti: bekleyen sesin karelerini (gerekirse sessizlikle tamamlayarak) üretir."""
        ...

    def reset(self) -> None:
        """Söz kesildi: bekleyen ses ve model durumu atılır."""
        ...


class FaceModel(Protocol):
    name: str

    def open(self, image: Image.Image | None) -> FaceStream:
        """Bir görüşme için yüz akışı açar. ``image`` yoksa modelin varsayılan yüzü kullanılır."""
        ...


def load_model(name: str) -> FaceModel:
    if name == "mock":
        from eva_face.generators.mock import MockFaceModel

        return MockFaceModel()
    if name == "flashhead":
        # GPU ve model ağırlıkları gerektirir; yalnızca GPU makinesinde kurulur.
        from eva_face.generators.flashhead import FlashHeadFaceModel

        return FlashHeadFaceModel.from_env()
    raise ValueError(f"unknown face generator {name!r}")
