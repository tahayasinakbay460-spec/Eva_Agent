"""Yüz üreticileri: sesten konuşan yüz kareleri üreten modeller.

Model ile LiveKit tesisatı ayrıdır. Model yalnızca ``FaceModel`` / ``FaceStream`` arayüzünü
uygular (sayılar girer, kareler çıkar); odaya bağlanma, ses-görüntü eşleme ve söz kesme
``eva_face.video`` içindedir. Yeni bir model eklemek = bu arayüzü uygulamak. Modeller:
``mock`` (GPU istemez), ``avtr1``, ``ditto``, ``flashhead`` (``FACE_GENERATOR`` ile seçilir).
"""

import os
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
        """Söz kesildi: bekleyen ses atılır (ekrandaki pozdan devam edilir)."""
        ...

    def close(self) -> None:
        """Görüşme bitti: bu akışın tuttuğu kaynakları (ör. GPU belleği) bırakır."""
        ...


class FaceModel(Protocol):
    name: str

    def open(self, image: Image.Image | None) -> FaceStream:
        """Bir görüşme için yüz akışı açar. ``image`` yoksa modelin varsayılan yüzü kullanılır."""
        ...


def load_model(name: str, *, isolate: bool | None = None) -> FaceModel:
    """``isolate``: modeli ayrı süreçte çalıştır (bkz. ``process``). Varsayılan: GPU modelinde
    evet, sahte modelde hayır. ``FACE_MODEL_PROCESS=0|1`` ile değiştirilebilir."""
    if isolate is None:
        env = os.environ.get("FACE_MODEL_PROCESS")
        isolate = name != "mock" if env is None else env == "1"
    if isolate:
        from eva_face.config import gpu_ids
        from eva_face.generators.process import isolated

        # FACE_GPUS verilmişse her GPU'da bir kopya (bkz. process.ModelPool).
        return isolated(name, gpu_ids())
    if name == "mock":
        from eva_face.generators.mock import MockFaceModel

        return MockFaceModel()
    if name == "flashhead":
        # GPU ve model ağırlıkları gerektirir; yalnızca GPU makinesinde kurulur.
        from eva_face.generators.flashhead import FlashHeadFaceModel

        return FlashHeadFaceModel.from_env()
    if name == "avtr1":
        from eva_face.generators.avtr1 import AVTR1FaceModel

        return AVTR1FaceModel.from_env()
    if name == "ditto":
        from eva_face.generators.ditto import DittoFaceModel

        return DittoFaceModel.from_env()
    raise ValueError(f"unknown face generator {name!r}")
