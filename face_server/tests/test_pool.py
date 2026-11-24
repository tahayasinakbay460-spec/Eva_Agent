"""GPU havuzu: görüşmeler en boş GPU'ya gider, kapanınca yük düşer, hız en yavaş GPU'dur."""

from typing import Any, cast

from PIL import Image

from eva_face.generators.mock import MockFaceModel
from eva_face.generators.process import ModelPool, ProcessFaceModel


class FakeWorker:
    def __init__(self, gpu: str, fps: float | None) -> None:
        self.gpu = gpu
        self.name = "mock"
        self.bench_fps = fps
        self.opened = 0
        self._model = MockFaceModel()

    def open(self, image: Image.Image | None) -> Any:
        self.opened += 1
        return self._model.open(image)

    def shutdown(self) -> None:
        pass


def pool(*fps: float | None) -> tuple[ModelPool, list[FakeWorker]]:
    workers = [FakeWorker(str(i), f) for i, f in enumerate(fps)]
    return ModelPool(cast(list[ProcessFaceModel], workers)), workers


def test_spreads_sessions_over_gpus() -> None:
    p, workers = pool(30.0, 30.0)
    a = p.open(None)
    b = p.open(None)
    assert [w.opened for w in workers] == [1, 1]
    a.close()
    p.open(None)  # boşalan GPU'ya gider
    assert [w.opened for w in workers] == [2, 1]
    b.close()


def test_close_twice_releases_once() -> None:
    p, workers = pool(30.0, 30.0)
    s = p.open(None)
    s.close()
    s.close()
    p.open(None)
    p.open(None)
    assert [w.opened for w in workers] == [2, 1]


def test_bench_is_slowest_gpu() -> None:
    assert pool(31.0, 27.5)[0].bench_fps == 27.5
    assert pool(31.0, None)[0].bench_fps is None
    assert pool(31.0, 27.5)[0].gpus == 2
