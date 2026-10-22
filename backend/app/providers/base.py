"""Sağlayıcıdan bağımsız arayüzler ve veri tipleri.

Her adaptör (mock, anthropic, ileride kendi sunucumuz, ...) yalnızca bu tiplerle konuşur.
"""

from collections.abc import AsyncIterable, AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

# "none": akıl yürütme yok, en hızlı cevap (yalnızca destekleyen modellerde; ör. GPT-6 Luna).
Effort = Literal["none", "low", "medium", "high", "xhigh", "max"]
StopReason = Literal["end_turn", "max_tokens", "refusal"]


@dataclass(frozen=True, slots=True)
class SystemBlock:
    """Sistem prompt'unun bir parçası. ``cacheable``, sabit (önbelleğe alınabilir) baş kısmın
    bittiği yeri işaretler."""

    text: str
    cacheable: bool = False


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    model: str
    system: tuple[SystemBlock, ...]
    messages: tuple[LLMMessage, ...]
    max_tokens: int = 1024
    effort: Effort | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class StreamEnd:
    stop_reason: StopReason
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


LLMEvent = TextDelta | StreamEnd


class ProviderError(Exception):
    """Sağlayıcı tarafında bir hata olunca adaptörler bunu fırlatır. ``retryable``, çağırana
    "tekrar denemeye değer mi" bilgisini verir."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMProvider(Protocol):
    name: str

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        """Üretildikçe ``TextDelta`` parçaları verir, en sonda tam bir tane ``StreamEnd``."""
        ...


# --- ses ------------------------------------------------------------------------

AudioEncoding = Literal["pcm_s16le"]


@dataclass(frozen=True, slots=True)
class AudioFormat:
    """Gerçek zamanlı yoldaki ham sesin biçimi (varsayılanları docs/contracts sabitleyecek)."""

    encoding: AudioEncoding = "pcm_s16le"
    sample_rate: int = 16_000
    channels: int = 1


@dataclass(frozen=True, slots=True)
class AudioChunk:
    data: bytes
    format: AudioFormat = AudioFormat()


# --- konuşmadan metne (STT) -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class PartialTranscript:
    """Ara tahmin; sonraki olaylarla değişebilir."""

    text: str


@dataclass(frozen=True, slots=True)
class FinalTranscript:
    """Bir bölümün kesinleşmiş metni. ``end_of_turn`` = kullanıcı konuşmasını bitirdi."""

    text: str
    end_of_turn: bool


TranscriptEvent = PartialTranscript | FinalTranscript


@dataclass(frozen=True, slots=True)
class SpeechBoundary:
    """Ses akışına konan işaret: "kullanıcı sustu, bu bölümü kesinleştir".

    Tur sonunu (VAD + tur sonu modeli) gerçek zamanlı katman tespit eder; STT kendi tur
    tespitini yapamıyorsa (ör. OpenAI gpt-live-transcribe) bu işaretle bölümü kapatır.
    """


STTInput = AudioChunk | SpeechBoundary


class STTProvider(Protocol):
    name: str
    # Sağlayıcının istediği ses biçimi; gerçek zamanlı katman sesi buna çevirip (resample) verir.
    input_format: AudioFormat

    def transcribe(
        self, audio: AsyncIterable[STTInput], *, language: str
    ) -> AsyncIterator[TranscriptEvent]:
        """Sesi geldikçe işler; önce ara tahminleri, bölümler kesinleşince son metinleri verir.

        Her ``SpeechBoundary``'den sonra o bölüm için ``end_of_turn=True`` olan bir son
        metin gelir; akışın bitişi de son bölümü kapatır.
        """
        ...


# --- metinden konuşmaya (TTS) ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class TTSRequest:
    voice_id: str
    language: str
    output: AudioFormat = AudioFormat()


class TTSProvider(Protocol):
    name: str

    def synthesize(
        self, text: AsyncIterable[str], request: TTSRequest
    ) -> AsyncIterator[AudioChunk]:
        """Metin parçalarını (cümle cümle) alır ve ses hazır olur olmaz verir.

        Tüketen görev iptal edilirse ses üretimi de durmalı (söz kesme / barge-in, §4.3).
        """
        ...


# --- kayıt (rızalı ses / yüz klonları) --------------------------------------------


@dataclass(frozen=True, slots=True)
class EnrollmentSample:
    """Rızası alınmış tek bir ham örnek; kendi depomuzdan okunur (§4.2 "varlıklar bizimdir")."""

    data: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class ProviderAssetRef:
    """Bir klonun sağlayıcıdaki id'si; ``provider_assets``'te yalnızca eşleme olarak tutulur."""

    provider: str
    asset_id: str


class VoiceEnrollmentProvider(Protocol):
    name: str

    async def create_voice(
        self, samples: Sequence[EnrollmentSample], *, label: str
    ) -> ProviderAssetRef: ...

    async def delete_voice(self, asset_id: str) -> None:
        """İdempotent (kaç kez çağrılırsa çağrılsın sonuç aynı): bilinmeyen ya da zaten
        silinmiş bir sesi silmek hata değildir."""
        ...


class AvatarEnrollmentProvider(Protocol):
    name: str

    async def create_avatar(
        self, samples: Sequence[EnrollmentSample], *, label: str
    ) -> ProviderAssetRef: ...

    async def delete_avatar(self, asset_id: str) -> None:
        """``delete_voice`` gibi idempotent."""
        ...


# --- gerçek zamanlı avatar --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MediaRoom:
    """Avatarın görüntüyü (ve sesini) yayınlayacağı gerçek zamanlı oda: bizim LiveKit odamız
    ve avatar katılımcısı için bizim ürettiğimiz kısa ömürlü giriş token'ı."""

    url: str
    token: str
    # Odanın sunucudaki oturum kimliği (LiveKit "room SID"); bazı sağlayıcılar ister (LemonSlice).
    session_id: str = ""


@dataclass(frozen=True, slots=True)
class AvatarSessionRequest:
    avatar_id: str
    room_name: str
    max_duration_s: int
    idle_timeout_s: int
    room: MediaRoom | None = None
    # Kullanıcının kendi yüz fotoğrafı (bizim şifreli depomuzdan, yalnızca bu görüşme için).
    # Yalnızca ``accepts_image`` diyen sağlayıcılara verilir; o zaman ``avatar_id`` yerine geçer.
    image: EnrollmentSample | None = None


@dataclass(frozen=True, slots=True)
class AvatarPlaybackStarted:
    """Avatar konuşmaya başladı (ilk kare kullanıcıya gidiyor)."""


@dataclass(frozen=True, slots=True)
class AvatarPlaybackFinished:
    """Avatar bu sözü bitirdi; ``interrupted`` = sonuna kadar söyleyemeden kesildi."""

    interrupted: bool = False


AvatarEvent = AvatarPlaybackStarted | AvatarPlaybackFinished


class AvatarSession(Protocol):
    """Sesi bizim gönderdiğimiz avatar (ör. LiveAvatar): TTS sesi ``send_audio`` ile gider."""

    session_id: str
    audio_via_room: Literal[False]
    # Avatarın beklediği ses biçimi (ör. LiveAvatar: 24 kHz, 16 bit, mono).
    input_format: AudioFormat

    async def send_audio(self, chunk: AudioChunk) -> None:
        """TTS sesini gönderir; sağlayıcı odaya dudak senkronlu video basar."""
        ...

    async def end_of_speech(self) -> None:
        """Bu söz bitti (bütün sesi gönderildi); avatar sırayı bitirip dinlemeye geçer."""
        ...

    async def interrupt(self) -> None:
        """Sırada bekleyen sesi hemen atar (kullanıcı söz kesti / barge-in)."""
        ...

    def events(self) -> AsyncIterator[AvatarEvent]:
        """Avatarın gerçekten konuşmaya başladığı / bitirdiği anlar. Gerçek zamanlı katman
        bunlarla "EVA ne kadarını söyleyebildi" hesabını yapar."""
        ...

    async def close(self) -> None:
        """İdempotent; oturumun ücretlendirmesini bitirir."""
        ...


class RoomAvatarSession(Protocol):
    """Sesi bizim medya odamızdan kendisi alan avatar (ör. Anam).

    Avatar odaya katılımcı olarak girer; gerçek zamanlı katman TTS sesini odanın standart
    avatar kanalıyla (LiveKit data stream) ona yollar. Söz kesme ve "oynatma bitti" bilgisi de
    aynı kanaldan gelir; bu yüzden ``send_audio`` / ``events`` gibi metotlar yoktur.
    """

    session_id: str
    audio_via_room: Literal[True]
    # Odaya yollanacak sesin örnekleme hızı (ör. Anam: 24 kHz, LemonSlice: 16 kHz).
    input_format: AudioFormat
    # Avatar "konuşmaya başladım / bitirdim" bildirimini kendisi yolluyor mu? Yolluyorsa ilk
    # konuşan kare süresi tahmin değil ölçümdür ve söz kesince bildirimi beklenir.
    reports_playback: bool

    async def close(self) -> None:
        """İdempotent. Ücretlendirme avatar odadan çıkınca biter (oda kapanınca çıkar)."""
        ...


class AvatarProvider(Protocol):
    name: str
    # Tek bir fotoğraftan, önceden klon oluşturmadan konuşan yüz üretebiliyor mu (ör. LemonSlice)?
    # Öyleyse kullanıcının yüzü sağlayıcıda saklanmaz; her görüşmede bizim depomuzdan gönderilir.
    accepts_image: bool

    async def start_session(
        self, request: AvatarSessionRequest
    ) -> AvatarSession | RoomAvatarSession: ...


# --- embedding'ler (metni anlam vektörüne çevirme) ------------------------------

EmbeddingPurpose = Literal["document", "query"]


class EmbeddingProvider(Protocol):
    name: str
    dimensions: int

    async def embed(self, texts: Sequence[str], *, purpose: EmbeddingPurpose) -> list[list[float]]:
        """Her girdi metni için ``dimensions`` uzunluğunda bir vektör, girdiyle aynı sırada."""
        ...


# --- moderasyon (güvenlik sınıflandırması) --------------------------------------

ModerationCategory = Literal[
    "self_harm",
    "abuse",
    "medical_emergency",
    "sexual_real_person",
    "minor",
    "hate_violence",
    "fraud",
]
ModerationDirection = Literal["input", "output"]
CRISIS_CATEGORIES: frozenset[ModerationCategory] = frozenset(
    {"self_harm", "abuse", "medical_emergency"}
)


@dataclass(frozen=True, slots=True)
class ModerationResult:
    flagged: frozenset[ModerationCategory] = frozenset()

    @property
    def is_crisis(self) -> bool:
        return bool(self.flagged & CRISIS_CATEGORIES)


class ModerationProvider(Protocol):
    name: str

    async def classify(
        self, text: str, *, direction: ModerationDirection, language: str
    ) -> ModerationResult: ...


# --- mesajlaşma (e-posta / SMS) -------------------------------------------------

MessageChannel = Literal["email", "sms"]
# Yalnızca sabit, tanınır şablonlar (§8.3; oltalamaya karşı); serbest metin gönderilemez.
MessageTemplate = Literal[
    "signup_code",
    "login_code",
    "password_reset_code",
    "account_exists",
    "password_changed",
    "new_device_login",
    "step_up_code",
    "legacy_key_delivery",
    "legacy_redeem_code",
    "legacy_key_used",
    "legacy_posthumous_warning",
    "legacy_posthumous_delivery",
    "legacy_delete_code",
]


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    channel: MessageChannel
    to: str
    template: MessageTemplate
    locale: str
    params: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MessageReceipt:
    provider: str
    message_id: str


class MessagingProvider(Protocol):
    name: str

    async def send(self, message: OutboundMessage) -> MessageReceipt: ...


# --- ödeme (ADR 0013) ---------------------------------------------------------------

PaymentCurrency = Literal["TRY", "USD"]
PaymentItemKind = Literal["plan", "pack"]


@dataclass(frozen=True, slots=True)
class CheckoutRequest:
    """Sağlayıcının ödeme sayfasını açmak için gereken her şey. Kart bilgisi bize hiç gelmez;
    kullanıcı sağlayıcının sayfasında öder, sonuç imzalı webhook olayıyla döner."""

    # Bizim ödeme kaydımızın id'si; sağlayıcı olaylarda bunu geri yollar.
    reference: str
    item_kind: PaymentItemKind
    item_key: str
    # Ekranda görünen ürün adı (ör. "EVA Plus").
    title: str
    amount_minor: int
    currency: PaymentCurrency
    # Plan: her dönem yenilenen abonelik; paket: tek seferlik.
    recurring: bool
    success_url: str
    cancel_url: str
    customer_email: str | None = None


@dataclass(frozen=True, slots=True)
class CheckoutSession:
    provider_ref: str
    url: str


@dataclass(frozen=True, slots=True)
class PaymentSucceeded:
    reference: str
    provider_payment_ref: str
    amount_minor: int
    currency: PaymentCurrency
    # Abonelikte sağlayıcının abonelik id'si ve ilk dönem.
    subscription_ref: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None


@dataclass(frozen=True, slots=True)
class PaymentFailed:
    reference: str


@dataclass(frozen=True, slots=True)
class SubscriptionRenewed:
    subscription_ref: str
    period_start: datetime
    period_end: datetime


@dataclass(frozen=True, slots=True)
class SubscriptionPastDue:
    subscription_ref: str


@dataclass(frozen=True, slots=True)
class SubscriptionEnded:
    subscription_ref: str


@dataclass(frozen=True, slots=True)
class PaymentRefunded:
    provider_payment_ref: str


BillingEvent = (
    PaymentSucceeded
    | PaymentFailed
    | SubscriptionRenewed
    | SubscriptionPastDue
    | SubscriptionEnded
    | PaymentRefunded
)


class WebhookVerificationError(Exception):
    """Webhook imzası tutmadı ya da gövde okunamadı; olay işlenmez."""


class PaymentProvider(Protocol):
    name: str

    async def create_checkout(self, request: CheckoutRequest) -> CheckoutSession: ...

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> Sequence[BillingEvent]:
        """İmzayı doğrular ve sağlayıcının olayını bizim tiplerimize çevirir. İmza tutmazsa
        ``WebhookVerificationError``. Bilmediğimiz olaylar boş liste döner."""
        ...

    async def cancel_subscription(self, subscription_ref: str) -> None:
        """Aboneliği dönem sonunda bitecek şekilde iptal eder (yeniden çağrılırsa sorun yok)."""
        ...
