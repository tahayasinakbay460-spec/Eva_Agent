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
import time
from collections.abc import AsyncIterator

import numpy as np
from livekit import rtc
from livekit.agents.voice.avatar import AudioSegmentEnd, VideoGenerator

from eva_face.config import FPS, SAMPLE_RATE
from eva_face.generators import FaceStream, Frame, Pcm

SAMPLES_PER_FRAME = int(SAMPLE_RATE / FPS)

OutItem = rtc.VideoFrame | rtc.AudioFrame | AudioSegmentEnd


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
    def __init__(self, stream: FaceStream) -> None:
        self._stream = stream
        self._inbox: asyncio.Queue[rtc.AudioFrame | AudioSegmentEnd] = asyncio.Queue()
        # Üretilmiş, oynatılmayı bekleyen kareler ve sesleri (hangi söze ait olduklarıyla).
        self._outbox: asyncio.Queue[tuple[int, OutItem]] = asyncio.Queue()
        self._audio = np.zeros(0, dtype=np.int16)  # görüntüsü henüz çıkmamış ses
        self._generation = 0  # her söz kesmede artar; eski işin sonucu atılır
        self._reset_pending = False  # söz kesildi, model durumu üreticide sıfırlanacak
        self._still: rtc.VideoFrame | None = None  # gösterilecek kare yokken tutulan kare
        self.last_audio_at = time.monotonic()  # boşta kalma sınırı için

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

    def close_stream(self) -> None:
        self._stream.close()

    def __aiter__(self) -> AsyncIterator[OutItem]:
        return self._run()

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
            item = await self._inbox.get()
            if self._reset_pending:
                self._reset_pending = False
                await asyncio.to_thread(self._stream.reset)
            generation = self._generation
            if isinstance(item, AudioSegmentEnd):
                frames = await asyncio.to_thread(self._stream.flush)
            else:
                pcm = _mono_pcm(item)
                self._audio = np.concatenate([self._audio, pcm])
                frames = await asyncio.to_thread(self._stream.push_audio, pcm)
            if generation != self._generation:
                continue  # model çalışırken söz kesildi

            for frame in frames:
                self._outbox.put_nowait((generation, to_video_frame(frame)))
                self._outbox.put_nowait((generation, to_audio_frame(self._take_audio())))
            if isinstance(item, AudioSegmentEnd):
                # Modelin karesini üretmediği kısa bir kuyruk kalabilir; son kareyle çal.
                while len(self._audio) > 0:
                    self._outbox.put_nowait((generation, to_audio_frame(self._take_audio())))
                self._outbox.put_nowait((generation, AudioSegmentEnd()))

    async def _run(self) -> AsyncIterator[OutItem]:
        producer = asyncio.create_task(self._produce())
        self._still = to_video_frame(await asyncio.to_thread(self._stream.idle_frame))
        period = 1 / FPS
        next_frame = time.monotonic() + period
        try:
            while True:
                if producer.done():
                    producer.result()  # üretici çöktüyse hatayı yukarı taşı
                try:
                    timeout = max(0.0, next_frame - time.monotonic())
                    generation, item = await asyncio.wait_for(self._outbox.get(), timeout)
                except asyncio.TimeoutError:  # 3.10'da yerleşik TimeoutError'dan ayrı
                    # Gösterilecek yeni kare yok: son kare tutulur. Zamanlama bir sonraki kare
                    # anına göre yapılır ki bekleme süreleri birikip kare hızı düşmesin.
                    yield self._still
                    next_frame = max(next_frame + period, time.monotonic())
                    continue
                next_frame = time.monotonic() + period
                if generation != self._generation:
                    continue
                if isinstance(item, rtc.VideoFrame):
                    self._still = item
                yield item
        finally:
            producer.cancel()
