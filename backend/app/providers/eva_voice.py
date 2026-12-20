"""Kendi ses sunucumuzun adaptörleri: metinden ses (TTS) ve rızalı ses klonu (§4.2).

Ses sunucusu yüz sunucusuyla aynı GPU'da, aynı programda çalışır (``face_server/``,
``eva_face.voice``; model VoxCPM2). Erişim aynı ortak anahtarla (``FACE_SERVER_API_KEY``).

- TTS: LLM metni akıtırken cümleler ayrılır; her cümle ``POST {api_url}/tts`` ile gönderilir,
  cevap akışlı ham PCM (s16le, mono, istenen hızda). Model metni kelime kelime değil cümle
  cümle okur; ilk cümle uzunsa virgülden bölünür ki ilk ses gecikmesin.
- Ses klonu: ``POST {api_url}/voices`` (rızalı kayıt, yalnızca bizim rıza + inceleme akışımız
  onayladıktan sonra). Sunucu kaydı kendi diskinde tutar, cümle başına "örnek" olarak kullanır.
  Silme: ``DELETE {api_url}/voices/{id}``, idempotent.
- Hazır sesler (katalog) ``design:<tarif>`` biçiminde: kayıt gerekmez, model sesi tariften üretir.

Söz kesmede (görev iptal) akış kapanır, sunucu üretimi bir sonraki parçada durdurur.
"""

import re
from collections.abc import AsyncIterable, AsyncIterator, Sequence

import httpx

from app.providers.base import (
    AudioChunk,
    EnrollmentSample,
    ProviderAssetRef,
    ProviderError,
    TTSRequest,
)
from app.providers.eva_gpu import gpu_headers
from app.providers.http import SharedClient, ssl_context

# Cümle sonu: nokta, ünlem, soru, üç nokta (ardından boşluk ya da metin sonu).
_SENTENCE_END = re.compile(r"[.!?…]+[\"')\]]*\s")
# İlk ses çabuk gelsin diye ilk parça bu kadar karakteri geçince virgülden de bölünür.
FIRST_SPLIT_CHARS = 40
# Görüşmede iki cevap arası saniyeler sürer; bağlantı bu kadar açık tutulur ki her cevap yeni
# TLS el sıkışması ödemesin (ölçüm 2026-12-20, VPS → Modal: ~50 ms, en çok 115 ms).
KEEPALIVE_S = 120.0
# Hiç noktalama gelmezse bu uzunlukta zorla bölünür (model uzun metinde zorlanıyor).
MAX_SENTENCE_CHARS = 300


def _cut(buffer: str, *, first: bool) -> tuple[str, str] | None:
    """Tamponda tamamlanmış bir parça varsa (parça, kalan) döner."""
    match = _SENTENCE_END.search(buffer)
    if match:
        return buffer[: match.end()].strip(), buffer[match.end() :]
    if first and len(buffer) >= FIRST_SPLIT_CHARS:
        comma = buffer.rfind(", ")
        if comma >= 20:
            return buffer[: comma + 1].strip(), buffer[comma + 2 :]
    if len(buffer) >= MAX_SENTENCE_CHARS:
        space = buffer.rfind(" ", 0, MAX_SENTENCE_CHARS)
        cut = space if space > 0 else MAX_SENTENCE_CHARS
        return buffer[:cut].strip(), buffer[cut:]
    return None


async def sentences(text: AsyncIterable[str]) -> AsyncIterator[str]:
    """Akan metni seslendirilecek parçalara böler."""
    buffer = ""
    first = True
    async for fragment in text:
        buffer += fragment
        while (piece := _cut(buffer, first=first)) is not None:
            sentence, buffer = piece
            if sentence:
                first = False
                yield sentence
    if buffer.strip():
        yield buffer.strip()


class _Client:
    def __init__(
        self, api_url: str, timeout_s: float, transport: httpx.AsyncBaseTransport | None
    ) -> None:
        self._base = api_url.rstrip("/")
        self._timeout = timeout_s
        self._transport = transport

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            verify=ssl_context(),
            base_url=self._base,
            headers=gpu_headers(),
            timeout=self._timeout,
            transport=self._transport,
        )


class EvaVoiceTTSProvider:
    name = "eva_voice"

    def __init__(
        self,
        *,
        api_url: str = "http://localhost:8100",
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._shared = SharedClient(
            base_url=api_url.rstrip("/"),
            timeout=timeout_s,
            transport=transport,
            limits=httpx.Limits(keepalive_expiry=KEEPALIVE_S),
        )

    async def synthesize(
        self, text: AsyncIterable[str], request: TTSRequest
    ) -> AsyncIterator[AudioChunk]:
        fmt = request.output
        if fmt.channels != 1 or fmt.encoding != "pcm_s16le":
            raise ProviderError("eva_voice outputs mono pcm_s16le", retryable=False)
        try:
            client = self._shared.get()
            async for sentence in sentences(text):
                body = {
                    "text": sentence,
                    "voice_id": request.voice_id,
                    "sample_rate": fmt.sample_rate,
                }
                async with client.stream("POST", "/tts", json=body, headers=gpu_headers()) as r:
                    if r.status_code != 200:
                        await r.aread()
                        raise ProviderError(
                            f"eva_voice tts failed: {r.status_code}{_reason(r)}",
                            retryable=r.status_code >= 500,
                        )
                    carry = b""
                    async for data in r.aiter_bytes():
                        data = carry + data
                        # Örnekler 2 bayt; yarım örnek bir sonraki parçaya kalır.
                        cut = len(data) - len(data) % 2
                        carry = data[cut:]
                        if cut:
                            yield AudioChunk(data[:cut], fmt)
        except httpx.HTTPError as exc:
            raise ProviderError("eva_voice connection error", retryable=True) from exc


class EvaVoiceEnrollmentProvider:
    name = "eva_voice"

    def __init__(
        self,
        *,
        api_url: str = "http://localhost:8100",
        timeout_s: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = _Client(api_url, timeout_s, transport)

    async def create_voice(
        self, samples: Sequence[EnrollmentSample], *, label: str
    ) -> ProviderAssetRef:
        audio = [s for s in samples if s.media_type.startswith("audio/")]
        if not audio:
            raise ProviderError("eva_voice needs an audio sample", retryable=False)
        # En uzun kayıt (model 5-30 sn'lik tek örnek kullanıyor).
        sample = max(audio, key=lambda s: len(s.data))
        files = {"sample": ("sample", sample.data, sample.media_type)}
        try:
            async with self._http.client() as client:
                r = await client.post("/voices", files=files)
        except httpx.HTTPError as exc:
            raise ProviderError("eva_voice connection error", retryable=True) from exc
        if r.status_code != 201:
            raise ProviderError(
                f"eva_voice clone failed: {r.status_code}{_reason(r)}",
                retryable=r.status_code >= 500,
            )
        voice_id = r.json().get("voice_id")
        if not isinstance(voice_id, str) or not voice_id:
            raise ProviderError("eva_voice returned no voice id", retryable=False)
        return ProviderAssetRef(provider=self.name, asset_id=voice_id)

    async def warm_voice(self, asset_id: str, text: str = "Merhaba, nasılsın?") -> None:
        """Yeni klon sesi hemen bir kez okutur. Ses sunucusu bir sesi ilk kullanışta hazırlar
        (örnek önbelleği + derleme; ölçüm: ~40 sn); bu iş görüşmenin ilk cümlesine kalırsa
        görüşme zaman aşımına düşer. Kayıt anında yapılınca ilk görüşme beklemez."""
        body = {"text": text, "voice_id": asset_id, "sample_rate": 16_000}
        try:
            async with self._http.client() as client:
                async with client.stream("POST", "/tts", json=body) as r:
                    if r.status_code != 200:
                        await r.aread()
                        raise ProviderError(
                            f"eva_voice warm failed: {r.status_code}{_reason(r)}",
                            retryable=r.status_code >= 500,
                        )
                    async for _ in r.aiter_bytes():
                        pass
        except httpx.HTTPError as exc:
            raise ProviderError("eva_voice connection error", retryable=True) from exc

    async def delete_voice(self, asset_id: str) -> None:
        try:
            async with self._http.client() as client:
                r = await client.delete(f"/voices/{asset_id}")
        except httpx.HTTPError as exc:
            raise ProviderError("eva_voice connection error", retryable=True) from exc
        if r.status_code in (200, 204, 404):
            return
        raise ProviderError(
            f"eva_voice delete failed: {r.status_code}{_reason(r)}",
            retryable=r.status_code >= 500,
        )


def _reason(r: httpx.Response) -> str:
    """Sunucunun kısa hata kodu (``detail``); başka bir şey alınmaz."""
    try:
        data = r.json()
    except ValueError:
        return ""
    detail = data.get("detail") if isinstance(data, dict) else None
    return f" ({detail[:60]})" if isinstance(detail, str) else ""
