"""Yüz modeli ile LiveKit arasındaki köprü (``VideoGenerator``).

Ajan sesi parça parça yollar; köprü bu sesi modele verir, model kare ürettikçe her kareyi
tam karşılık gelen ses parçasıyla birlikte yayına çıkarır. Böylece model ne kadar
gecikirse geciksin ses ile ağız hep aynı anda oynar (ses, görüntüsü hazır olmadan yayınlanmaz).

Gösterilecek kare yokken (henüz kimse konuşmadı, model bir sonraki paketi hazırlıyor ya da
söz bitti) **son üretilen kare** tutulur; fotoğrafa geri dönülmez. Fotoğraf yalnızca görüşmenin
en başında, model ilk kareyi üretmeden önce gösterilir. Aksi halde baş çevrilmişken bir anda
fotoğraf pozuna zıplar ("ışınlanma").

Söz kesilince bekleyen ses ve kareler atılır; o sırada model hâlâ eski sesi işliyorsa sonucu
çöpe gider. Model durumu sıfırlama işi de üreticiye bırakılır: ağ döngüsü (ve onunla gelen
"sus" mesajı) asla modeli beklemez.
"""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import numpy as np
from livekit import rtc
from livekit.agents.voice.avatar import AudioSegmentEnd, VideoGenerator

from eva_face.config import FPS, SAMPLE_RATE
from eva_face.generators import FaceStream, Frame, Pcm

SAMPLES_PER_FRAME = int(SAMPLE_RATE / FPS)
# Dinleme hareketi: bir seferde üretilen sessizlik paketi (FlashHead Lite'ın bir paketi, 24 kare)
# ve elde bu kadar kare kalınca bir sonrakine başlanır (paket üretimi ~0,2-0,3 sn sürüyor).
IDLE_CHUNK_FRAMES = 24
IDLE_LOW_WATER = 12

OutItem = rtc.VideoFrame | rtc.AudioFrame | AudioSegmentEnd

log = logging.getLogger("eva_face.video")


@dataclass
class TurnStats:
    """Bir sözün yayın kalitesi. Ses kesintisinin nereden geldiğini ölçmek için loglanır."""

    # Söz sürerken gösterilecek kare hazır olmadığı için sessiz geçen kare sayısı (ses kopması).
    underruns: int = 0
    # Modelin bir paketi üretmesinin en uzun süresi (ms); 960 ms'yi geçerse gerçek zamanın gerisi.
    max_chunk_ms: float = 0.0
    # Ağ döngüsünün en uzun takılması (ms); yayın tamponunu (AV_BUFFER_MS) aşarsa ses kopar.
    max_loop_lag_ms: float = 0.0
    frames: int = 0


def to_video_frame(frame: Frame) -> rtc.VideoFrame:
    height, width = frame.shape[:2]
    return rtc.VideoFrame(width, height, rtc.VideoBufferType.RGBA, frame.tobytes())


def to_audio_frame(pcm: Pcm) -> rtc.AudioFrame:
    return rtc.AudioFrame(pcm.tobytes(), SAMPLE_RATE, 1, len(pcm))


def _mono_pcm(frame: rtc.AudioFrame) -> Pcm:
    if frame.sample_rate != SAMPLE_RATE:
        # Ajan sesi bizim istediğimiz hızda yollar (backend adaptöründeki input_format).
        raise ValueError(f"expected {SAMPLE_RATE} Hz audio, got {frame.sample_rate}")
    data = np.frombuffer(frame.data, dtype=np.int16)
    if frame.num_channels > 1:
        data = data.reshape(-1, frame.num_channels).mean(axis=1).astype(np.int16)
    return data


class FaceVideoGenerator(VideoGenerator):
    def __init__(self, stream: FaceStream, *, idle_motion: bool = False) -> None:
        self._stream = stream
        # Dinlerken canlı yüz (bkz. config.IDLE_MOTION): sessizlikten üretilmiş, sessiz yayınlanan
        # kareler. Söz başlayınca kalanlar atılır.
        self._idle_motion = idle_motion
        self._idle: deque[rtc.VideoFrame] = deque()
        self._inbox: asyncio.Queue[rtc.AudioFrame | AudioSegmentEnd] = asyncio.Queue()
        # Üretilmiş, oynatılmayı bekleyen kareler ve sesleri (hangi söze ait olduklarıyla).
        self._outbox: asyncio.Queue[tuple[int, OutItem]] = asyncio.Queue()
        self._audio = np.zeros(0, dtype=np.int16)  # görüntüsü henüz çıkmamış ses
        self._generation = 0  # her söz kesmede artar; eski işin sonucu atılır
        self._reset_pending = False  # söz kesildi, model durumu üreticide sıfırlanacak
        self._still: rtc.VideoFrame | None = None  # gösterilecek kare yokken tutulan kare
        self.last_audio_at = time.monotonic()  # boşta kalma sınırı için
        self._speaking = False  # bir sözün kareleri yayında (kesinti sayımı için)
        self.stats = TurnStats()  # içinde bulunulan söz; söz bitince loglanıp sıfırlanır

    async def push_audio(self, frame: rtc.AudioFrame | AudioSegmentEnd) -> None:
        if isinstance(frame, rtc.AudioFrame):
            self.last_audio_at = time.monotonic()
        await self._inbox.put(frame)

    def clear_buffer(self) -> None:
        # Ağ döngüsünde çalışır (söz kesme mesajı): hızlı olmalı, modeli beklememeli.
        self._generation += 1
        while not self._inbox.empty():
            self._inbox.get_nowait()
        while not self._outbox.empty():
            self._outbox.get_nowait()
        self._audio = np.zeros(0, dtype=np.int16)
        self._reset_pending = True
        self._end_turn_stats(interrupted=True)

    def close_stream(self) -> None:
        self._stream.close()

    def __aiter__(self) -> AsyncIterator[OutItem]:
        return self._run()

    @staticmethod
    def _convert(produce: Callable[..., list[Frame]], *args: object) -> list[rtc.VideoFrame]:
        """Modeli çalıştırır ve kareleri yayın biçimine çevirir (ayrı iş parçacığında).

        Bir paket 24 kare x 1 MB; çevirmeyi ağ döngüsünde yapmak döngüyü takıp yayın tamponunu
        boşaltıyor, ses kopuyordu.
        """
        return [to_video_frame(f) for f in produce(*args)]

    def _end_turn_stats(self, *, interrupted: bool) -> None:
        if self._speaking or self.stats.frames:
            s = self.stats
            log.info(
                "face turn: frames=%d underruns=%d max_chunk_ms=%.0f max_loop_lag_ms=%.0f%s",
                s.frames,
                s.underruns,
                s.max_chunk_ms,
                s.max_loop_lag_ms,
                " (interrupted)" if interrupted else "",
            )
        self._speaking = False
        self.stats = TurnStats()

    async def _watch_loop_lag(self) -> None:
        """Ağ döngüsünün takılmasını ölçer: 20 ms uyuyup ne kadar geç uyandığına bakar."""
        while True:
            t0 = time.perf_counter()
            await asyncio.sleep(0.02)
            lag_ms = (time.perf_counter() - t0 - 0.02) * 1000
            if self._speaking:
                self.stats.max_loop_lag_ms = max(self.stats.max_loop_lag_ms, lag_ms)

    async def _next_ready(self, deadline: float) -> tuple[int, OutItem] | None:
        """Kuyruktaki sıradaki öğe; ``deadline``'a kadar gelmezse None.

        Önce kuyruğa bakılır. ``asyncio.wait_for(..., 0)`` kuyrukta öğe varken bile zaman aşımı
        veriyor; yayın (AVSynchronizer) bizi tam kare anında çağırdığı için süre çoğu zaman 0
        oluyordu ve hazır kare varken sessiz kare basılıyordu: ses kesik kesik geliyordu
        (2026-11-23 canlı deneme).
        """
        with contextlib.suppress(asyncio.QueueEmpty):
            return self._outbox.get_nowait()
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            return None
        try:
            return await asyncio.wait_for(self._outbox.get(), timeout)
        except asyncio.TimeoutError:  # 3.10'da yerleşik TimeoutError'dan ayrı
            return None

    def _quiet(self) -> bool:
        """EVA susuyor: yayında söz yok ve sırada işlenecek ses yok."""
        return (
            not self._speaking
            and self._inbox.empty()
            and self._outbox.empty()
            and len(self._audio) == 0
        )

    async def _next_input(self) -> rtc.AudioFrame | AudioSegmentEnd | None:
        """Sıradaki ses; None = susarken dinleme hareketi üretme zamanı."""
        while True:
            with contextlib.suppress(asyncio.QueueEmpty):
                return self._inbox.get_nowait()
            if self._idle_motion and self._quiet() and len(self._idle) < IDLE_LOW_WATER:
                return None
            try:
                return await asyncio.wait_for(self._inbox.get(), 0.1)
            except asyncio.TimeoutError:
                continue

    def _idle_chunk(self) -> list[Frame]:
        """Sessizlikten bir paket kare (ayrı iş parçacığında). Ardından model durumu sıfırlanır:
        sessizlik bir sonraki sözün ses geçmişine karışmasın. Hareket hafızası korunur, yüz
        dinleme pozundan konuşmaya kesintisiz geçer."""
        frames = self._stream.push_audio(
            np.zeros(IDLE_CHUNK_FRAMES * SAMPLES_PER_FRAME, dtype=np.int16)
        )
        self._stream.reset()
        return frames

    def _take_audio(self) -> Pcm:
        chunk = self._audio[:SAMPLES_PER_FRAME]
        self._audio = self._audio[SAMPLES_PER_FRAME:]
        if len(chunk) < SAMPLES_PER_FRAME:
            chunk = np.pad(chunk, (0, SAMPLES_PER_FRAME - len(chunk)))
        return chunk

    async def _produce(self) -> None:
        """Üretici: sesi modele verir, çıkan kareleri sesleriyle çıkış kuyruğuna koyar.

        Oynatmadan ayrı çalışır: model, önceki paket oynatılırken bir sonrakini üretir. Aksi
        halde (FlashHead gibi paket paket üreten modelde) her paketin üretim süresi kadar
        görüntü durur ve takılır.
        """
        while True:
            item = await self._next_input()
            if self._reset_pending:
                self._reset_pending = False
                await asyncio.to_thread(self._stream.reset)
            if item is None:
                idle = await asyncio.to_thread(self._convert, self._idle_chunk)
                if self._quiet():  # bu arada söz başladıysa dinleme kareleri gösterilmez
                    self._idle.extend(idle)
                continue
            generation = self._generation
            started = time.perf_counter()
            if isinstance(item, AudioSegmentEnd):
                frames = await asyncio.to_thread(self._convert, self._stream.flush)
            else:
                pcm = _mono_pcm(item)
                self._audio = np.concatenate([self._audio, pcm])
                frames = await asyncio.to_thread(self._convert, self._stream.push_audio, pcm)
            if frames:
                self.stats.max_chunk_ms = max(
                    self.stats.max_chunk_ms, (time.perf_counter() - started) * 1000
                )
            if generation != self._generation:
                continue  # model çalışırken söz kesildi

            for frame in frames:
                self._outbox.put_nowait((generation, frame))
                self._outbox.put_nowait((generation, to_audio_frame(self._take_audio())))
            if isinstance(item, AudioSegmentEnd):
                # Modelin karesini üretmediği kısa bir kuyruk kalabilir; son kareyle çal.
                while len(self._audio) > 0:
                    self._outbox.put_nowait((generation, to_audio_frame(self._take_audio())))
                self._outbox.put_nowait((generation, AudioSegmentEnd()))

    async def _run(self) -> AsyncIterator[OutItem]:
        producer = asyncio.create_task(self._produce())
        lag_watch = asyncio.create_task(self._watch_loop_lag())
        self._still = to_video_frame(await asyncio.to_thread(self._stream.idle_frame))
        period = 1 / FPS
        next_frame = time.monotonic() + period
        try:
            while True:
                if producer.done():
                    producer.result()  # üretici çöktüyse hatayı yukarı taşı
                ready = await self._next_ready(next_frame)
                if ready is None:
                    if not self._speaking and self._idle:
                        self._still = self._idle.popleft()  # dinleme hareketi (sessiz)
                    # Gösterilecek yeni kare yoksa son kare tutulur. Zamanlama bir sonraki kare
                    # anına göre yapılır ki bekleme süreleri birikip kare hızı düşmesin.
                    elif self._speaking:
                        self.stats.underruns += 1  # söz sürerken kare yok: ses kopuyor
                    yield self._still
                    next_frame = max(next_frame + period, time.monotonic())
                    continue
                generation, item = ready
                next_frame = time.monotonic() + period
                if generation != self._generation:
                    continue
                if isinstance(item, rtc.VideoFrame):
                    self._still = item
                    self._speaking = True
                    self._idle.clear()  # söz başladı: bekleyen dinleme kareleri eskidi
                    self.stats.frames += 1
                elif isinstance(item, AudioSegmentEnd):
                    self._end_turn_stats(interrupted=False)
                yield item
        finally:
            producer.cancel()
            lag_watch.cancel()
