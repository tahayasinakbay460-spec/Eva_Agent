"""Sesli görüşmenin her parçasını GERÇEK sağlayıcılarla ayrı ayrı ölçer (para harcar, birkaç cent).

Ölçülenler (hepsi milisaniye; ilk deneme yeni bağlantı açar, sonrakiler de çoğu zaman öyle):
- ağ: OpenAI ve ElevenLabs'e TCP + TLS bağlantı kurma süresi
- llm: OpenAI'nin ilk kelimesi (TTFT) ve cevabın tamamı (görüşmedeki ``llm.realtime`` ayarıyla)
- tts: ElevenLabs'e ilk kelime gittikten sonra ilk sesin gelmesi; metin LLM gibi kelime kelime
  verilir. Üç ayar karşılaştırılır: varsayılan (120 karakter bekler), 50 karakter, auto_mode.
- stt: kullanıcı sustuktan (VAD sınırı) sonra OpenAI'nin kesin yazıyı vermesi
- moderasyon: kriz kontrolü (0,25 sn içinde yetişmeli)

    cd backend
    uv run python scripts/bench_voice.py            # her şey
    uv run python scripts/bench_voice.py --only tts # tek parça
"""

import argparse
import asyncio
import ssl
import statistics
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from urllib.parse import urlparse

from app.core.config import get_settings
from app.persona.media import load_catalog
from app.providers.base import (
    AudioChunk,
    AudioFormat,
    FinalTranscript,
    LLMMessage,
    LLMRequest,
    SpeechBoundary,
    STTInput,
    SystemBlock,
    TextDelta,
    TTSRequest,
)
from app.providers.elevenlabs import ElevenLabsTTSProvider
from app.providers.http import ssl_context
from app.providers.openai_moderation import OpenAIModerationProvider
from app.providers.openai_stt import OpenAISTTProvider
from app.providers.registry import build_registry

REPLY = (
    "Selam! Ben de iyiyim, sorduğun için sağ ol. Bugün biraz yorgun gibisin ama, ne oldu? "
    "İş mi yordu yoksa uykunu mu alamadın? Anlat bakalım, dinliyorum."
)
USER_SENTENCE = "Merhaba EVA, bugün işte çok yoruldum, biraz konuşalım mı?"
WORD_GAP_S = 0.035  # LLM'in kelime akış hızı (ölçülen ~25-35 kelime/sn)
FMT = AudioFormat(sample_rate=24_000)


def ms(seconds: float) -> float:
    return round(seconds * 1000, 0)


def show(name: str, values: list[float], note: str = "") -> None:
    if not values:
        print(f"  {name:<42} ölçülemedi {note}")
        return
    print(
        f"  {name:<42} ilk {values[0]:>6.0f}  ortanca {statistics.median(values):>6.0f}  "
        f"en kötü {max(values):>6.0f}   {note}"
    )


async def bench_network() -> None:
    print("\nAğ: TCP + TLS bağlantısı (ms)")
    for url in ("https://api.openai.com", "https://api.elevenlabs.io"):
        host = urlparse(url).hostname or ""
        times = []
        for _ in range(4):
            started = time.perf_counter()
            _, writer = await asyncio.open_connection(host, 443, ssl=ssl_context())
            times.append(ms(time.perf_counter() - started))
            writer.close()
        show(host, times)


async def bench_llm() -> None:
    settings = get_settings()
    provider, cfg = build_registry(settings).llm("realtime")
    print(f"\nLLM: {cfg.provider} {cfg.model} (effort={cfg.effort}) (ms)")
    request = LLMRequest(
        model=cfg.model,
        system=(
            SystemBlock("Sen EVA'sın, samimi bir arkadaş. Kısa, konuşur gibi cevap ver.", True),
        ),
        messages=(LLMMessage("user", "Selam EVA, bugün nasılsın?"),),
        max_tokens=cfg.max_tokens,
        effort=cfg.effort,
    )
    ttft, total = [], []
    for _ in range(4):
        started = time.perf_counter()
        first = None
        async for event in provider.stream(request):
            if isinstance(event, TextDelta) and first is None:
                first = time.perf_counter() - started
        total.append(ms(time.perf_counter() - started))
        ttft.append(ms(first or 0))
    show("ilk kelime (TTFT)", ttft)
    show("cevabın tamamı", total)


async def _words(text: str) -> AsyncIterator[str]:
    words = text.split(" ")
    for i, word in enumerate(words):
        yield word if i == len(words) - 1 else word + " "
        await asyncio.sleep(WORD_GAP_S)


def _voice_id() -> str:
    settings = get_settings()
    catalog = load_catalog(settings.media_config)
    return catalog.provider_id("voice", catalog.default("eva", "voice"), "elevenlabs")


async def bench_tts() -> None:
    request = TTSRequest(voice_id=_voice_id(), language="tr", output=FMT)
    print("\nTTS: ElevenLabs flash v2.5, metin kelime kelime verilirken ilk ses (ms)")
    variants: list[tuple[str, ElevenLabsTTSProvider]] = [
        ("varsayılan (120 karakter bekler)", ElevenLabsTTSProvider()),
        ("50 karakter", ElevenLabsTTSProvider(first_chunk_chars=50)),
        ("auto_mode", ElevenLabsTTSProvider(auto_mode=True)),
    ]
    for name, provider in variants:
        first_audio, total = [], []
        for _ in range(3):
            started = time.perf_counter()
            first = None
            async for _chunk in provider.synthesize(_words(REPLY), request):
                if first is None:
                    first = time.perf_counter() - started
            first_audio.append(ms(first or 0))
            total.append(ms(time.perf_counter() - started))
        show(name, first_audio, f"(hepsi {statistics.median(total):.0f})")


async def _speech_audio() -> bytes:
    """STT testi için Türkçe bir cümlenin sesi (ElevenLabs ile üretilir)."""
    request = TTSRequest(voice_id=_voice_id(), language="tr", output=FMT)

    async def one() -> AsyncIterator[str]:
        yield USER_SENTENCE

    chunks = [c.data async for c in ElevenLabsTTSProvider().synthesize(one(), request)]
    return b"".join(chunks)


async def bench_stt() -> None:
    settings = get_settings()
    registry = build_registry(settings)
    provider = registry.stt("realtime")
    if not isinstance(provider, OpenAISTTProvider):
        print("\nSTT: gerçek sağlayıcı seçili değil, atlandı")
        return
    audio = await _speech_audio()
    frame = FMT.sample_rate * 2 // 50  # 20 ms
    print(f"\nSTT: OpenAI, {len(audio) / (FMT.sample_rate * 2):.1f} sn konuşma (ms)")
    after_silence, texts = [], []
    for _ in range(3):
        boundary_at: list[float] = []

        async def feed(boundary_at: list[float] = boundary_at) -> AsyncIterator[STTInput]:
            for i in range(0, len(audio), frame):
                yield AudioChunk(audio[i : i + frame], FMT)
                await asyncio.sleep(0.02)  # gerçek zamanlı, mikrofon gibi
            boundary_at.append(time.perf_counter())
            yield SpeechBoundary()
            await asyncio.sleep(5)

        async for event in provider.transcribe(feed(), language="tr"):
            if isinstance(event, FinalTranscript) and event.text:
                after_silence.append(ms(time.perf_counter() - boundary_at[0]))
                texts.append(event.text)
                break
    show("sustuktan sonra kesin yazı", after_silence)
    for text in sorted(set(texts)):
        print(f"    duyduğu: «{text}»")


async def bench_moderation() -> None:
    provider = OpenAIModerationProvider()
    print("\nKriz kontrolü: OpenAI moderasyon (ms; görüşmede 250 ms beklenir)")
    times = []
    for _ in range(5):
        started = time.perf_counter()
        await provider.classify("Bugün çok yoruldum", direction="input", language="tr")
        times.append(ms(time.perf_counter() - started))
    show("sınıflandırma (aynı bağlantı)", times)


PARTS: dict[str, Callable[[], Awaitable[None]]] = {
    "net": bench_network,
    "llm": bench_llm,
    "tts": bench_tts,
    "stt": bench_stt,
    "moderation": bench_moderation,
}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=sorted(PARTS), action="append")
    parser.add_argument(
        "--save-speech",
        metavar="DOSYA",
        help="test cümlesinin sesini (24 kHz, 16 bit mono PCM) kaydet ve çık; "
        "realtime/scripts/measure_call.py --speech ile kullanılır",
    )
    args = parser.parse_args()
    if args.save_speech:
        audio = await _speech_audio()
        await asyncio.to_thread(Path(args.save_speech).write_bytes, audio)
        print(f"kaydedildi: {args.save_speech}")
        return
    for name in args.only or list(PARTS):
        try:
            await PARTS[name]()
        except Exception as exc:  # bir parça düşse de diğerleri ölçülsün
            print(f"  {name}: HATA {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    ssl.create_default_context()  # ilk yüklemeyi ölçüme katma
    asyncio.run(main())
