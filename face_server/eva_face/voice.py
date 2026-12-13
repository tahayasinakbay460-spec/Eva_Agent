"""Ses klonu ve metinden ses (yüz sunucusuyla aynı GPU, aynı anahtar).

- ``POST /voices``: çok parçalı ``sample`` (kullanıcının rızalı ses kaydı; webm/wav/mp3/ogg).
  16 kHz mono WAV'a çevrilip ``FACE_VOICE_DIR`` altına yazılır (0600). Cevap ``voice_id``.
  Model kaydı her cümlede "örnek" olarak kullanır; önceden eğitim yoktur.
- ``DELETE /voices/{id}``: kaydı siler (rıza geri alınınca). Bilinmeyen id de 204 (idempotent).
- ``POST /tts``: ``{"text", "voice_id", "sample_rate"}``; cevap akışlı ham PCM (s16le, mono).
  ``voice_id`` ``design:<tarif>`` ise klon yerine tariften ses üretilir (ör. EVA'nın stok sesi:
  ``design:genç, sıcak bir kadın sesi``).

Konuşma temposu: VoxCPM2'de sayısal hız ayarı yok; metne yazılan tempo tarifi ("biraz yavaş")
güvenilir çalışmadı (2026-12-02). Üretilen ses ``FACE_VOICE_SPEED`` oranında perdesi bozulmadan
yavaşlatılır (``eva_face.tempo``, varsayılan 0,92 = %8 yavaş; 1 kapatır). ``VOXCPM_STYLE`` hâlâ
verilebilir (her cümlenin başına parantezle eklenir), varsayılanı boş. İkisi de RunPod endpoint
ortamından değiştirilir, imaj yeniden derlenmez.

Gecikme ölçümü: her cümle için ilk sesin süresi ve toplam üretim hızı loglanır (``tts first
audio``); metin loglanmaz.

Kayıtlar biyometrik veridir: loglanmaz, yalnızca bu klasörde durur, silinince gider. Bağlantı
koparsa (söz kesme) üretim bir sonraki parçada durur.
"""

import asyncio
import contextlib
import hashlib
import io
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import wave
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Annotated, Protocol

import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from eva_face.tempo import TimeStretch

log = logging.getLogger("eva_face.voice")

VOICE_ID = re.compile(r"^v_[A-Za-z0-9_-]{16,64}$")
DESIGN_PREFIX = "design:"
REFERENCE_RATE = 16_000
MAX_SAMPLE_BYTES = 10 * 1024 * 1024
MAX_REFERENCE_S = 30  # model 5-30 sn öneriyor; fazlası kesilir
MIN_REFERENCE_S = 3
DEFAULT_STYLE = ""
DEFAULT_SPEED = 0.92


def _style_prefix(design: str, style: str) -> str:
    """Ses tarifi ve tempo tek parantezde: ``(genç kadın sesi, slightly slower...)``."""
    parts = [p for p in (design.strip(), style.strip()) if p]
    return f"({', '.join(parts)})" if parts else ""


def design_file(design: str) -> str:
    """Tarifin örnek kaydının dosya adı (tariften ses üretemeyen motorlar bunu klonlar)."""
    return hashlib.sha256(design.strip().encode()).hexdigest()[:24] + ".wav"


class VoiceEngine(Protocol):
    name: str
    sample_rate: int

    def stream(
        self, text: str, reference_path: str | None, cancelled: Callable[[], bool]
    ) -> Iterator[np.ndarray]: ...

    def resample(self, audio: np.ndarray, rate: int) -> np.ndarray: ...

    def forget(self, reference_path: str) -> None:
        """Silinen sesin bellekteki işlenmiş hâlini bırakır."""
        ...


class MockVoiceEngine:
    """GPU istemez: her harf için kısa bir ton (testler ve tesisat denemesi)."""

    name = "mock"
    sample_rate = 16_000

    def stream(
        self, text: str, reference_path: str | None, cancelled: Callable[[], bool]
    ) -> Iterator[np.ndarray]:
        t = np.arange(int(self.sample_rate * 0.02)) / self.sample_rate
        tone = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        for _ in text.strip():
            if cancelled():
                return
            yield tone

    def resample(self, audio: np.ndarray, rate: int) -> np.ndarray:
        if rate == self.sample_rate:
            return audio
        n = int(len(audio) * rate / self.sample_rate)
        out: np.ndarray = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio)
        return out.astype(np.float32)

    def forget(self, reference_path: str) -> None:
        return None


def _load_voxcpm() -> VoiceEngine:
    from eva_face.voice_engine import VoxCPMEngine

    return VoxCPMEngine()


def _load_voxcpm_nano() -> VoiceEngine:
    from eva_face.voice_nano import NanoVoxCPMEngine

    return NanoVoxCPMEngine()


def _load_chatterbox() -> VoiceEngine:
    from eva_face.voice_chatterbox import ChatterboxEngine

    return ChatterboxEngine()


def load_engine(
    name: str,
    *,
    nano: Callable[[], VoiceEngine] = _load_voxcpm_nano,
    standard: Callable[[], VoiceEngine] = _load_voxcpm,
    chatterbox: Callable[[], VoiceEngine] = _load_chatterbox,
) -> VoiceEngine:
    """``voxcpm2`` için çalıştırıcı ``VOXCPM_BACKEND`` ile seçilir: ``nano`` (Nano-vLLM, hızlı)
    ya da ``torch`` (VoxCPM'in kendi paketi). Nano açılamazsa (paket yok, bellek yetmedi...)
    sunucu sessiz kalmasın diye kendi paketine düşülür ve loga yazılır. ``chatterbox``:
    Chatterbox Multilingual (deneme, ``eva_face.voice_chatterbox``)."""
    if name == "mock":
        return MockVoiceEngine()
    if name == "chatterbox":
        return chatterbox()
    if name == "voxcpm2":
        if os.environ.get("VOXCPM_BACKEND", "torch") == "nano":
            try:
                return nano()
            except Exception:
                # Yüz modeli yüklenirken log ayarları kapanabiliyor (2026-12-05: bu uyarı
                # görünmedi); hata her durumda konsola da yazılır.
                log.exception("nano voice engine failed, using standard")
                traceback.print_exc()
                sys.stderr.flush()
        return standard()
    raise ValueError(f"unknown voice engine {name!r}")


def _to_wav16k(data: bytes) -> bytes:
    """Kaydı 16 kHz mono WAV'a çevirir (ffmpeg; tarayıcı kaydı genelde webm/opus)."""
    try:
        result = subprocess.run(  # noqa: S603 - sabit argümanlar, girdi stdin'den
            [  # noqa: S607
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-t",
                str(MAX_REFERENCE_S),
                "-ac",
                "1",
                "-ar",
                str(REFERENCE_RATE),
                "-f",
                "wav",
                "pipe:1",
            ],
            input=data,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(500, "audio_decoder_unavailable") from exc
    if result.returncode != 0 or not result.stdout:
        raise HTTPException(415, "unsupported_audio")
    return result.stdout


def _wav_seconds(wav: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav)) as w:
            frames: int = w.getnframes()
            rate: int = w.getframerate()
            return frames / float(rate)
    except (wave.Error, EOFError) as exc:
        raise HTTPException(415, "unsupported_audio") from exc


class VoiceStore:
    def __init__(self, root: Path, decode: Callable[[bytes], bytes] = _to_wav16k) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.root, 0o700)
        self._decode = decode

    def path(self, voice_id: str) -> Path | None:
        if not VOICE_ID.match(voice_id):
            return None
        p = self.root / f"{voice_id}.wav"
        return p if p.is_file() else None

    def design(self, design: str) -> Path | None:
        p = self.root / "tarif" / design_file(design)
        return p if p.is_file() else None

    def add(self, data: bytes) -> str:
        wav = self._decode(data)
        if _wav_seconds(wav) < MIN_REFERENCE_S:
            raise HTTPException(422, "sample_too_short")
        # Aynı kayıt aynı id'yi almasın (tahmin edilemez id); içerik özeti yalnızca ek tuz.
        digest = hashlib.sha256(wav).hexdigest()[:8]
        voice_id = f"v_{secrets.token_urlsafe(18)}{digest}"
        target = self.root / f"{voice_id}.wav"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(wav)
        return voice_id

    def delete(self, voice_id: str) -> str | None:
        """Kaydı siler; silinen dosyanın yolunu döner (motor önbelleği için)."""
        p = self.path(voice_id)
        if p is None:
            return None
        p.unlink(missing_ok=True)
        return str(p)


class TTSBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice_id: str = Field(min_length=1, max_length=300)
    sample_rate: int = Field(default=16_000, ge=8_000, le=48_000)


class VoiceCreated(BaseModel):
    voice_id: str


def _pcm16(audio: np.ndarray) -> bytes:
    pcm: np.ndarray = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    return pcm.tobytes()


def voice_router(
    require_key: Callable[..., None], store: VoiceStore, engine: Callable[[], VoiceEngine]
) -> APIRouter:
    """``engine``: açılışta (lifespan) yüklenen motoru veren işlev."""
    router = APIRouter(dependencies=[Depends(require_key)])
    style = os.environ.get("VOXCPM_STYLE", DEFAULT_STYLE)
    speed = float(os.environ.get("FACE_VOICE_SPEED", str(DEFAULT_SPEED)))

    @router.post("/voices", status_code=201)
    async def add_voice(sample: Annotated[UploadFile, File()]) -> VoiceCreated:
        data = await sample.read(MAX_SAMPLE_BYTES + 1)
        if len(data) > MAX_SAMPLE_BYTES:
            raise HTTPException(413, "sample_too_large")
        voice_id = await asyncio.to_thread(store.add, data)
        return VoiceCreated(voice_id=voice_id)

    @router.delete("/voices/{voice_id}", status_code=204)
    async def delete_voice(voice_id: str) -> Response:
        removed = await asyncio.to_thread(store.delete, voice_id)
        if removed is not None:
            await asyncio.to_thread(engine().forget, removed)
        return Response(status_code=204)

    @router.post("/tts")
    async def tts(body: TTSBody) -> StreamingResponse:
        text = body.text.strip()
        reference: str | None = None
        design = ""
        if body.voice_id.startswith(DESIGN_PREFIX):
            design = body.voice_id[len(DESIGN_PREFIX) :]  # VoxCPM2'nin "ses tasarımı" biçimi
        else:
            path = store.path(body.voice_id)
            if path is None:
                raise HTTPException(404, "voice_not_found")
            reference = str(path)
        if not text:
            raise HTTPException(422, "empty_text")
        if getattr(engine(), "reads_style", True):
            text = _style_prefix(design, style) + text
        elif design:
            # Chatterbox metnin başındaki tarifi sesli okurdu: tarifin hazır kaydı klonlanır
            # (``deneyler/tarif_sesleri.py``); kayıt yoksa modelin varsayılan sesi.
            sample = await asyncio.to_thread(store.design, design)
            if sample is None:
                log.warning("design voice has no sample, using model default")
            reference = str(sample) if sample else None
        return StreamingResponse(
            _stream_pcm(engine(), text, reference, body.sample_rate, speed),
            media_type="application/octet-stream",
            headers={"X-Sample-Rate": str(body.sample_rate)},
        )

    return router


async def _stream_pcm(
    engine: VoiceEngine, text: str, reference: str | None, rate: int, speed: float = 1.0
) -> AsyncIterator[bytes]:
    """Model ayrı iş parçacığında üretir; parçalar geldikçe gönderilir. İstemci giderse
    (söz kesme) iş parçacığı bir sonraki parçada durur."""
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
    stop = threading.Event()
    tempo = TimeStretch(rate, speed)

    def produce() -> None:
        start = time.perf_counter()
        first_ms: float | None = None
        produced = 0  # model çıktısı, örnek (``rate`` hızında)
        try:
            for chunk in engine.stream(text, reference, stop.is_set):
                if stop.is_set():
                    break
                audio = engine.resample(chunk, rate)
                produced += len(audio)
                audio = tempo.push(audio)
                if not len(audio):
                    continue
                if first_ms is None:
                    first_ms = (time.perf_counter() - start) * 1000
                loop.call_soon_threadsafe(out.put_nowait, _pcm16(audio))
            if not stop.is_set():
                tail = tempo.flush()
                if len(tail):
                    loop.call_soon_threadsafe(out.put_nowait, _pcm16(tail))
        except Exception as exc:  # model hatası: istemciye bağlantı kesilerek bildirilir
            log.warning("tts generation failed: %s", type(exc).__name__)
            loop.call_soon_threadsafe(out.put_nowait, exc)
            return
        took = time.perf_counter() - start
        # RTF < 1: gerçek zamandan hızlı. Metin değil yalnızca süreler (§2 kural 6).
        log.info(
            "tts first audio %.0f ms, audio %.1f s, rtf %.2f, chars %d",
            first_ms or -1,
            produced / rate,
            took / max(produced / rate, 1e-6),
            len(text),
        )
        loop.call_soon_threadsafe(out.put_nowait, None)

    worker = loop.run_in_executor(None, produce)
    try:
        while True:
            item = await out.get()
            if item is None:
                break
            if isinstance(item, BaseException):
                raise RuntimeError("tts generation failed") from item
            yield item
    finally:
        stop.set()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(worker), timeout=30)
