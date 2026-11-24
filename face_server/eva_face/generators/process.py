"""Yüz modelini ayrı bir süreçte çalıştırır.

Neden: model (ör. FlashHead) aynı Python sürecinde çalışırken GIL'i ve CPU'yu uzun süre tutup
ağ döngüsünü bekletiyordu. Söz kesme mesajı (LiveKit RPC) zamanında cevaplanamıyor, ajan
"düşünüyor"da takılıyor, kareler kümeler halinde gidip yüz zıplıyordu. Ayrı süreçte model ne
kadar ağır çalışırsa çalışsın sunucunun ağ tarafı akıcı kalır.

Model ağırlıkları alt süreçte bir kez yüklenir; her görüşmenin yüz akışı orada bir kimlikle
tutulur. Ana süreçteki vekiller (``ProcessFaceModel`` / ``ProcessFaceStream``) aynı
``FaceModel`` / ``FaceStream`` arayüzünü uygular; köprü kodu farkı bilmez. Çağrılar zaten ayrı
iş parçacığından (``asyncio.to_thread``) yapılır; GPU tek olduğu için aynı anda tek istek gider.
"""

import itertools
import multiprocessing as mp
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.connection import Connection
from typing import Any

import numpy as np
from PIL import Image

from eva_face.generators import FaceModel, FaceStream, Frame, Pcm


def _pack(frames: list[Frame]) -> np.ndarray | None:
    return np.stack(frames) if frames else None


def _unpack(packed: np.ndarray | None) -> list[Frame]:
    return [] if packed is None else list(packed)


def _worker(conn: Connection, model_name: str, gpu: str | None) -> None:
    """Alt süreç: modeli yükler, istekleri sırayla cevaplar."""
    if gpu is not None:
        # Torch yüklenmeden önce: bu süreç yalnızca kendi GPU'sunu görür (orada "cuda:0" olur).
        os.environ["CUDA_VISIBLE_DEVICES"] = gpu
    from eva_face.generators import load_model

    try:
        model = load_model(model_name, isolate=False)
    except BaseException as exc:
        conn.send(("err", f"{type(exc).__name__}: {exc}"))
        return
    conn.send(("ok", (model.name, getattr(model, "bench_fps", None))))
    streams: dict[int, FaceStream] = {}
    ids = itertools.count(1)
    while True:
        try:
            op, args = conn.recv()
        except EOFError:
            return
        try:
            result: Any = None
            if op == "open":
                sid = next(ids)
                streams[sid] = model.open(args[0])
                result = sid
            elif op == "idle":
                result = streams[args[0]].idle_frame()
            elif op == "push":
                result = _pack(streams[args[0]].push_audio(args[1]))
            elif op == "flush":
                result = _pack(streams[args[0]].flush())
            elif op == "reset":
                streams[args[0]].reset()
            elif op == "close":
                stream = streams.pop(args[0], None)
                if stream is not None:
                    stream.close()
            else:
                raise ValueError(f"unknown op {op!r}")
            conn.send(("ok", result))
        except Exception as exc:
            conn.send(("err", f"{type(exc).__name__}: {exc}"))


class ProcessFaceModel:
    def __init__(self, model_name: str, gpu: str | None = None) -> None:
        ctx = mp.get_context("spawn")  # CUDA, fork edilmiş süreçte çalışmaz
        self._conn, child = ctx.Pipe()
        self._proc = ctx.Process(target=_worker, args=(child, model_name, gpu), daemon=True)
        self._proc.start()
        child.close()
        self._lock = threading.Lock()
        status, value = self._conn.recv()  # model yüklenene kadar bekler
        if status != "ok":
            raise RuntimeError(f"face model failed to load: {value}")
        self.name: str = value[0]
        # Açılışta ölçülen kare hızı (gerçek model); sahte modelde None.
        self.bench_fps: float | None = value[1]

    def call(self, op: str, *args: Any) -> Any:
        with self._lock:
            try:
                self._conn.send((op, args))
                status, value = self._conn.recv()
            except (EOFError, OSError) as exc:
                raise RuntimeError("face model process died") from exc
        if status != "ok":
            raise RuntimeError(f"face model error: {value}")
        return value

    def open(self, image: Image.Image | None) -> "ProcessFaceStream":
        return ProcessFaceStream(self, self.call("open", image))

    def shutdown(self) -> None:
        self._conn.close()
        self._proc.join(timeout=5)
        if self._proc.is_alive():
            self._proc.kill()


class ProcessFaceStream:
    def __init__(self, model: ProcessFaceModel, stream_id: int) -> None:
        self._m = model
        self._id = stream_id

    def idle_frame(self) -> Frame:
        frame: Frame = self._m.call("idle", self._id)
        return frame

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        return _unpack(self._m.call("push", self._id, pcm))

    def flush(self) -> list[Frame]:
        return _unpack(self._m.call("flush", self._id))

    def reset(self) -> None:
        self._m.call("reset", self._id)

    def close(self) -> None:
        self._m.call("close", self._id)


class ModelPool:
    """Birden çok GPU: her GPU'da modelin ayrı bir kopyası (ayrı süreç).

    Yeni görüşme en az görüşmesi olan kopyaya verilir. Bir görüşme tek bir GPU'da kalır
    (hareket hafızası o süreçte). Daha fazla makine gerekirse backend birden çok yüz sunucusu
    adresine dağıtır; bu sınıf tek makinenin içindeki GPU'lardır.
    """

    def __init__(self, workers: list[ProcessFaceModel]) -> None:
        self._workers = workers
        self._load = [0] * len(workers)
        self._lock = threading.Lock()
        self.name = workers[0].name
        # En yavaş GPU belirler: her görüşme herhangi birine düşebilir.
        fps = [w.bench_fps for w in workers if w.bench_fps is not None]
        self.bench_fps: float | None = min(fps) if len(fps) == len(workers) else None

    @property
    def gpus(self) -> int:
        return len(self._workers)

    def open(self, image: Image.Image | None) -> "PooledStream":
        with self._lock:
            i = min(range(len(self._workers)), key=self._load.__getitem__)
            self._load[i] += 1
        try:
            stream = self._workers[i].open(image)
        except BaseException:
            self._release(i)
            raise
        return PooledStream(stream, lambda: self._release(i))

    def _release(self, i: int) -> None:
        with self._lock:
            self._load[i] = max(0, self._load[i] - 1)

    def shutdown(self) -> None:
        for w in self._workers:
            w.shutdown()


class PooledStream:
    """Havuzdaki bir kopyanın akışı; kapanınca o GPU'nun yükü bir azalır."""

    def __init__(self, stream: FaceStream, release: Callable[[], None]) -> None:
        self._s = stream
        self._release: Callable[[], None] | None = release

    def idle_frame(self) -> Frame:
        return self._s.idle_frame()

    def push_audio(self, pcm: Pcm) -> list[Frame]:
        return self._s.push_audio(pcm)

    def flush(self) -> list[Frame]:
        return self._s.flush()

    def reset(self) -> None:
        self._s.reset()

    def close(self) -> None:
        try:
            self._s.close()
        finally:
            if self._release is not None:
                self._release()
                self._release = None


def isolated(model_name: str, gpus: list[str] | None = None) -> FaceModel:
    if not gpus:
        return ProcessFaceModel(model_name)
    # Kopyalar paralel yüklenir: GPU sayısı artınca açılış süresi uzamasın.
    with ThreadPoolExecutor(max_workers=len(gpus)) as pool:
        workers = list(pool.map(lambda g: ProcessFaceModel(model_name, g), gpus))
    return ModelPool(workers)
