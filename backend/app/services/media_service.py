"""EVA'nın sesi ve yüzü: katalogdan seçim ve kullanıcının kendi klonu/fotoğrafı.

Ses ve yüz birbirinden bağımsız seçilir: kullanıcı hazır bir yüzü hazır bir sesle, kendi
fotoğrafını hazır bir sesle ya da kendi klon sesiyle eşleştirebilir. Seçim kullanıcı + persona
başına saklanır; seçilmemişse personanın varsayılanı (EVA'nın kendi sesi ve yüzü) kullanılır.
"Kendi" seçenekleri yalnızca rızası onaylanmış ve aktif bir kayıt varsa açılır; görüşmede rıza
her turda yeniden kontrol edilir (voice_service).
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.media import MediaPreference
from app.models.persona import Persona
from app.models.user import User
from app.persona.media import (
    FILE_PREFIX,
    OWN,
    PERSONA_FACE,
    MediaCatalog,
    MediaKind,
    MediaNotConfiguredError,
    MediaOption,
    load_catalog,
    media_image,
)
from app.providers.base import AudioFormat, EnrollmentSample, TTSRequest
from app.providers.registry import ProviderRegistry
from app.services import biometric_service, persona_service

# Hazır seslerin önizlemesi yalnızca bu sabit cümleyle (maliyet ve kötüye kullanım sınırı).
VOICE_PREVIEW_SENTENCE = {
    "tr": "Merhaba! Seninle bu sesle konuşmaya ne dersin?",
    "en": "Hi! How would you like me to talk to you with this voice?",
}


class MediaChoiceError(Exception):
    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class Choice:
    voice: str
    avatar: str


@dataclass(frozen=True, slots=True)
class OptionView:
    key: str
    name: str
    # Yüzün küçük resmi gösterilebilir mi (``GET /media/avatars/{key}/image``)?
    has_image: bool = False
    # EVA karakteri: bu yüzle birlikte seçilen ses (kullanılabilir değilse None).
    voice: str | None = None


@dataclass(frozen=True, slots=True)
class MediaOptions:
    voices: list[OptionView]
    avatars: list[OptionView]
    own_voice: bool
    own_avatar: bool
    # Karakterin kendi yüzü var ve avatar sağlayıcısı görselden çalışıyor (ADR 0009).
    persona_avatar: bool
    selected: Choice
    defaults: Choice


@dataclass(frozen=True, slots=True)
class _Providers:
    tts: str
    avatar: str
    avatar_accepts_image: bool


def catalog(settings: Settings) -> MediaCatalog:
    return load_catalog(settings.media_config)


def _providers(registry: ProviderRegistry) -> _Providers:
    avatar = registry.avatar("realtime")
    return _Providers(
        tts=registry.provider_name("tts", "realtime"),
        avatar=avatar.name,
        avatar_accepts_image=avatar.accepts_image,
    )


def _usable_avatar(option: MediaOption, providers: _Providers) -> bool:
    value = option.ids.get(providers.avatar)
    if value is None:
        return False
    return providers.avatar_accepts_image or not value.startswith(FILE_PREFIX)


def _available_keys(cat: MediaCatalog, providers: _Providers, kind: MediaKind) -> list[str]:
    if kind == "voice":
        return [o.key for o in cat.available("voice", providers.tts)]
    return [o.key for o in cat.avatars.values() if _usable_avatar(o, providers)]


def _choosable(cat: MediaCatalog, providers: _Providers, kind: MediaKind) -> list[str]:
    """Kullanıcının seçim listesinde görünenler: karakterlere ait ses/yüzler hariç."""
    reserved = cat.reserved(kind)
    return [k for k in _available_keys(cat, providers, kind) if k not in reserved]


async def _own(db: AsyncSession, user: User, providers: _Providers, kind: MediaKind) -> bool:
    """Kullanıcının bu türde, şu anki sağlayıcıyla kullanılabilir rızalı kaydı var mı?"""
    asset = await biometric_service.active_asset(
        db, user.id, "voice" if kind == "voice" else "face"
    )
    provider = providers.tts if kind == "voice" else providers.avatar
    return asset is not None and asset.provider == provider


async def _preference(db: AsyncSession, user: User, persona: Persona) -> MediaPreference | None:
    return await db.scalar(
        select(MediaPreference).where(
            MediaPreference.user_id == user.id, MediaPreference.persona_id == persona.id
        )
    )


def _persona_face_usable(persona: Persona, providers: _Providers) -> bool:
    return persona.face_blob_key is not None and providers.avatar_accepts_image


def persona_voice_id(persona: Persona, tts_provider: str) -> str | None:
    """Karaktere yüklenen sesin ses sunucusundaki id'si (şu anki TTS sağlayıcısındaysa)."""
    value = (persona.policy or {}).get("voice_asset")
    if not isinstance(value, dict) or value.get("provider") != tts_provider:
        return None
    asset_id = value.get("asset_id")
    return asset_id if isinstance(asset_id, str) and asset_id else None


def _persona_voice_usable(persona: Persona, providers: _Providers) -> bool:
    return persona_voice_id(persona, providers.tts) is not None


def voice_key_valid(settings: Settings, registry: ProviderRegistry, key: str) -> bool:
    """Karakterin varsayılan sesi olarak seçilebilir bir hazır ses mi?"""
    return key in _available_keys(catalog(settings), _providers(registry), "voice")


def avatar_ready(settings: Settings, registry: ProviderRegistry, key: str) -> bool:
    """Görüntülü görüşmede bu katalog yüzü şu anki avatar sağlayıcısıyla gösterilebilir mi?
    Kendi fotoğrafı ve karakterin yüzü ayrıca kontrol edilir; sahte (mock) avatar yüz istemez."""
    providers = _providers(registry)
    if key in (OWN, PERSONA_FACE) or providers.avatar == "mock":
        return True
    return key in _available_keys(catalog(settings), providers, "avatar")


def _defaults(cat: MediaCatalog, persona: Persona, providers: _Providers) -> Choice:
    slug = persona.slug or "eva"
    try:
        base = Choice(voice=cat.default(slug, "voice"), avatar=cat.default(slug, "avatar"))
    except MediaNotConfiguredError:
        base = Choice(voice=cat.default("eva", "voice"), avatar=cat.default("eva", "avatar"))
    # Karakter: kendi sesi ve yüzü varsa varsayılan onlardır.
    voice = base.voice
    if _persona_voice_usable(persona, providers):
        voice = PERSONA_FACE
    elif persona.voice_key and persona.voice_key in _available_keys(cat, providers, "voice"):
        voice = persona.voice_key
    avatar = PERSONA_FACE if _persona_face_usable(persona, providers) else base.avatar
    return Choice(voice=voice, avatar=avatar)


async def chosen(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
) -> Choice:
    """Bu persona için geçerli seçim. Kayıtlı seçim artık katalogda yoksa (ayar değişti)
    varsayılana döner; "own" olduğu gibi kalır (kullanılamıyorsa görüşme açıkça hata verir)."""
    cat = catalog(settings)
    providers = _providers(registry)
    defaults = _defaults(cat, persona, providers)
    pref = await _preference(db, user, persona)

    def pick(value: str | None, kind: MediaKind, default: str) -> str:
        if value == OWN or (value and value in _choosable(cat, providers, kind)):
            return value
        if kind == "avatar" and value == PERSONA_FACE and _persona_face_usable(persona, providers):
            return value
        return default

    # Karaktere ses kaydı yüklendiyse o karakter hep kendi sesiyle konuşur. EVA'da yüklenen ses
    # yalnızca varsayılandır; kullanıcı başka ses seçebilir.
    voice = (
        PERSONA_FACE
        if persona.type == "character" and _persona_voice_usable(persona, providers)
        else pick(pref.voice_key if pref else None, "voice", defaults.voice)
    )
    return Choice(
        voice=voice,
        avatar=pick(pref.avatar_key if pref else None, "avatar", defaults.avatar),
    )


async def options(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
) -> MediaOptions:
    cat = catalog(settings)
    providers = _providers(registry)
    voice_keys = set(_choosable(cat, providers, "voice"))
    avatar_keys = set(_choosable(cat, providers, "avatar"))
    voices = [o for o in cat.available("voice", providers.tts) if o.key in voice_keys]
    return MediaOptions(
        voices=[OptionView(o.key, o.name) for o in voices],
        avatars=[
            OptionView(
                o.key,
                o.name,
                has_image=any(v.startswith(FILE_PREFIX) for v in o.ids.values()),
                voice=o.voice if o.voice in voice_keys else None,
            )
            for o in cat.avatars.values()
            if o.key in avatar_keys
        ],
        own_voice=await _own(db, user, providers, "voice"),
        own_avatar=await _own(db, user, providers, "avatar"),
        persona_avatar=_persona_face_usable(persona, providers),
        selected=await chosen(db, settings, registry, user, persona),
        defaults=_defaults(cat, persona, providers),
    )


async def set_preference(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
    *,
    voice: str | None,
    avatar: str | None,
) -> None:
    """``None`` = personanın varsayılanı. "own" yalnızca aktif, rızalı bir kayıt varsa."""
    cat = catalog(settings)
    providers = _providers(registry)
    wanted: list[tuple[MediaKind, str | None]] = [("voice", voice), ("avatar", avatar)]
    for kind, value in wanted:
        if value is None:
            continue
        if value == OWN:
            if not await _own(db, user, providers, kind):
                raise MediaChoiceError("no_active_voice" if kind == "voice" else "no_active_avatar")
        elif kind == "avatar" and value == PERSONA_FACE:
            if not _persona_face_usable(persona, providers):
                raise MediaChoiceError("no_persona_face")
        elif kind == "voice" and value == PERSONA_FACE:
            if not _persona_voice_usable(persona, providers):
                raise MediaChoiceError("no_persona_voice")
        elif value not in _choosable(cat, providers, kind):
            raise MediaChoiceError(f"unknown_{kind}", status=422)

    pref = await _preference(db, user, persona)
    if pref is None:
        pref = MediaPreference(user_id=user.id, persona_id=persona.id)
        db.add(pref)
    pref.voice_key = voice
    pref.avatar_key = avatar
    await db.commit()


async def voice_preview(
    settings: Settings, registry: ProviderRegistry, user: User, key: str
) -> bytes:
    """Hazır bir sesi sabit bir cümleyle dinletir. Kendi klon sesin önizlemesi ayrı
    (``/biometrics/voice/preview``; rıza ve denetim kaydı orada)."""
    tts = registry.tts("preview")
    try:
        voice_id = catalog(settings).provider_id("voice", key, tts.name)
    except MediaNotConfiguredError as exc:
        raise MediaChoiceError("unknown_voice", status=404) from exc
    fmt = AudioFormat(sample_rate=24_000)
    sentence = VOICE_PREVIEW_SENTENCE["en" if user.locale == "en" else "tr"]

    async def text() -> AsyncIterator[str]:
        yield sentence

    request = TTSRequest(voice_id=voice_id, language=user.locale, output=fmt)
    pcm = b"".join([chunk.data async for chunk in tts.synthesize(text(), request)])
    return biometric_service.pcm_to_wav(pcm, fmt.sample_rate)


def avatar_image(settings: Settings, key: str) -> EnrollmentSample:
    """Katalogdaki bir yüzün yerel görseli (seçim ekranındaki küçük resim için)."""
    cat = catalog(settings)
    option = cat.avatars.get(key)
    value = next(
        (v for v in (option.ids.values() if option else ()) if v.startswith(FILE_PREFIX)), None
    )
    if value is None:
        raise MediaChoiceError("no_image", status=404)
    try:
        return media_image(cat.path, value)
    except MediaNotConfiguredError as exc:
        raise MediaChoiceError("no_image", status=404) from exc


async def persona_for(db: AsyncSession, user: User, persona_id: uuid.UUID | None) -> Persona:
    if persona_id is None:
        return await persona_service.get_default_eva(db)
    return await persona_service.get_persona_for_user(db, user, persona_id)


async def clone_owner(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
) -> uuid.UUID | None:
    """Görüşmenin sesi rızalı bir ses kaydından geliyorsa o kaydın sahibi: Miras'ta personanın
    sahibi, "own" seçiminde kullanıcının kendisi. Diğer seslerde ``None``."""
    if persona.type == "legacy":
        return persona.owner_id or user.id
    choice = await chosen(db, settings, registry, user, persona)
    return user.id if choice.voice == OWN else None


async def voice_to_warm(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
) -> str | None:
    """Görüşmede kullanılacak ses klon bir sesse (kullanıcının kendi sesi, Miras sahibinin sesi
    ya da karaktere yüklenen ses) ses sunucusundaki id'si. Hazır sesler GPU açılırken zaten
    ısınır; onlar için ``None``."""
    providers = _providers(registry)
    owner = await clone_owner(db, settings, registry, user, persona)
    if owner is not None:
        asset = await biometric_service.active_asset(db, owner, "voice")
        return asset.asset_id if asset is not None and asset.provider == providers.tts else None
    choice = await chosen(db, settings, registry, user, persona)
    if choice.voice == PERSONA_FACE:
        return persona_voice_id(persona, providers.tts)
    return None
