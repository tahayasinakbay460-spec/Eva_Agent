"""Karakter Stüdyosu (Faz 4, ADR 0009): kullanıcının oluşturduğu karakterler.

Karakter, ``type="character"`` olan bir personadır; sohbet, görüşme ve hafıza onu EVA gibi
``persona_id`` ile kullanır. Kullanıcının oluşturduğu karakter yalnızca kendisine görünür
("Karakterlerim"); "Herkes" sekmesine yalnızca hazır karakterler ve adminin herkese açtığı
karakterler girer (sahibin kararı, 2026-11-28). Yalnızca sahibi düzenler ve siler. Yüz
görseli sahibinin veri anahtarıyla şifreli saklanır ve fotoğraftan
çalışan avatar sağlayıcısına yalnızca görüşme sırasında verilir.
"""

import asyncio
import contextlib
import uuid
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.persona import Persona
from app.models.user import User
from app.persona.blocklist import blocklist_for
from app.persona.media import FILE_PREFIX, MediaNotConfiguredError
from app.persona.types import PersonaDefinition
from app.providers.base import EnrollmentSample, ProviderError
from app.providers.registry import ProviderRegistry
from app.schemas.character import CharacterIn, CharacterOut, Visibility
from app.services import audit, media_service
from app.services.biometric_service import (
    IMAGE_SIZE_LIMIT,
    IMAGE_TYPES,
    BiometricError,
    normalize_face_image,
    sniff_container,
)
from app.storage.encrypted import EncryptedStore

MAX_CHARACTERS_PER_USER = 50
FACE_SIZE_LIMIT = IMAGE_SIZE_LIMIT
VOICE_SIZE_LIMIT = 15 * 1024 * 1024
# Ses dosyasının gerçek türü (sihirli baytlar) → ses sunucusuna verilen tür. Telefonlar
# m4a/mp3/wav için farklı Content-Type yazıyor; başlığa değil içeriğe bakılır.
_AUDIO_BY_CONTAINER = {
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
    "mp4": "audio/mp4",
    "mpeg": "audio/mpeg",
}


class CharacterNotFoundError(LookupError):
    pass


class CharacterError(Exception):
    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class CharacterFace:
    data: bytes
    media_type: str


def _definition(data: CharacterIn) -> PersonaDefinition:
    return PersonaDefinition(
        name=data.name,
        kind="character",
        source="user",
        identity=data.identity,
        personality=data.personality,
        speaking_style=data.speaking_style,
        example_dialogs=data.example_dialogs,
        time_awareness=data.time_awareness,
    )


def _catalog_avatar(settings: Settings | None, persona: Persona) -> str | None:
    if settings is None or persona.slug is None:
        return None
    catalog = media_service.catalog(settings)
    try:
        key = catalog.default(persona.slug, "avatar")
    except MediaNotConfiguredError:
        return None
    option = catalog.avatars.get(key)
    if option is None or not any(v.startswith(FILE_PREFIX) for v in option.ids.values()):
        return None
    return key


def to_out(persona: Persona, user: User, settings: Settings | None = None) -> CharacterOut:
    d = PersonaDefinition.model_validate(persona.definition)
    visibility: Visibility = "public" if persona.visibility == "public" else "private"
    return CharacterOut(
        id=persona.id,
        name=persona.name,
        identity=d.identity,
        personality=d.personality,
        speaking_style=d.speaking_style,
        example_dialogs=d.example_dialogs,
        time_awareness=d.time_awareness,
        visibility=visibility,
        voice_key=persona.voice_key,
        has_face=persona.face_blob_key is not None,
        has_voice=voice_asset(persona) is not None,
        is_mine=persona.owner_id == user.id,
        can_edit=can_edit(user, persona),
        is_eva=persona.type == "eva",
        builtin=persona.owner_id is None,
        catalog_avatar=_catalog_avatar(settings, persona),
    )


def _check_name(settings: Settings, name: str) -> None:
    """Telifli karakter ve hassas figür adları engelli (§9.1)."""
    match = blocklist_for(
        settings.blocked_franchises_config, settings.sensitive_figures_config
    ).check(name)
    if match is not None:
        raise CharacterError(f"blocked_{match.category}", status=422)


def _visibility_for(user: User, requested: Visibility) -> Visibility:
    """Herkese açık karakteri yalnızca admin yapabilir; diğer herkesinki gizli kaydedilir."""
    return requested if user.role == "admin" else "private"


def _check_voice(settings: Settings, registry: ProviderRegistry, key: str | None) -> None:
    if key is not None and not media_service.voice_key_valid(settings, registry, key):
        raise CharacterError("unknown_voice", status=422)


async def create(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    data: CharacterIn,
) -> Persona:
    _check_name(settings, data.name)
    _check_voice(settings, registry, data.voice_key)
    count = await db.scalar(
        select(func.count())
        .select_from(Persona)
        .where(Persona.owner_id == user.id, Persona.type == "character")
    )
    if (count or 0) >= MAX_CHARACTERS_PER_USER:
        raise CharacterError("too_many_characters")
    persona = Persona(
        type="character",
        owner_id=user.id,
        name=data.name,
        definition=_definition(data).model_dump(),
        policy={},
        visibility=_visibility_for(user, data.visibility),
        voice_key=data.voice_key,
    )
    db.add(persona)
    await db.commit()
    return persona


async def update(
    db: AsyncSession,
    settings: Settings,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
    data: CharacterIn,
) -> Persona:
    if data.name != persona.name:
        _check_name(settings, data.name)
    _check_voice(settings, registry, data.voice_key)
    definition = _definition(data)
    if persona.owner_id is None:
        # Hazır karakter: kanon anıları ve kaynağı korunur; işaret, uygulama açılırken koddaki
        # metnin adminin yazdığının üstüne yazılmasını önler.
        old = PersonaDefinition.model_validate(persona.definition)
        definition = definition.model_copy(
            update={"source": old.source, "canon_memories": old.canon_memories}
        )
        persona.policy = {**(persona.policy or {}), "admin_edited": True}
    if persona.owner_id != user.id:
        _audit_admin(db, "character.updated_by_admin", user, persona)
    persona.name = data.name
    persona.definition = definition.model_dump()
    persona.visibility = _visibility_for(user, data.visibility)
    persona.voice_key = data.voice_key
    await db.commit()
    return persona


async def list_mine(db: AsyncSession, user: User) -> list[Persona]:
    result = await db.execute(
        select(Persona)
        .where(Persona.owner_id == user.id, Persona.type == "character")
        .order_by(Persona.created_at.desc())
    )
    return list(result.scalars().all())


async def list_public(db: AsyncSession, *, limit: int, offset: int) -> list[Persona]:
    result = await db.execute(
        select(Persona)
        .where(Persona.type == "character", Persona.visibility == "public")
        # Hazır karakterler önce, sonra en yeni kullanıcı karakterleri.
        .order_by(Persona.owner_id.is_(None).desc(), Persona.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all())


async def get_visible(db: AsyncSession, user: User, character_id: uuid.UUID) -> Persona:
    """Sahibi ya da herkese açıksa herkes. Başkasının gizli karakteri "yok" sayılır (IDOR)."""
    persona = await db.get(Persona, character_id)
    if (
        persona is None
        or persona.type != "character"
        or (persona.owner_id != user.id and persona.visibility != "public")
    ):
        raise CharacterNotFoundError(str(character_id))
    return persona


def can_edit(user: User, persona: Persona) -> bool:
    """Sahibi; admin ayrıca hazır ve herkese açık karakterleri düzenler (yönetim paneli).
    Başkasının gizli karakterine admin de dokunamaz."""
    if persona.owner_id == user.id:
        return True
    return user.role == "admin" and (persona.owner_id is None or persona.visibility == "public")


async def get_editable(
    db: AsyncSession, user: User, character_id: uuid.UUID, *, media: bool = False
) -> Persona:
    """``media``: yalnızca ses/yüz değişecek; admin bunu EVA için de yapabilir."""
    persona = await db.get(Persona, character_id)
    types = ("character", "eva") if media else ("character",)
    if persona is None or persona.type not in types or not can_edit(user, persona):
        raise CharacterNotFoundError(str(character_id))
    return persona


def _audit_admin(db: AsyncSession, action: str, admin: User, persona: Persona) -> None:
    audit.record(
        db,
        action=action,
        target_type="persona",
        target_id=persona.id,
        user_id=persona.owner_id,
        actor_id=admin.id,
    )


async def list_managed(db: AsyncSession) -> list[Persona]:
    """Yönetim paneli: EVA, hazır karakterler (gizlenenler dahil) ve herkese açık karakterler."""
    result = await db.scalars(
        select(Persona)
        .where(
            Persona.type.in_(("eva", "character")),
            or_(Persona.owner_id.is_(None), Persona.visibility == "public"),
        )
        .order_by((Persona.type == "eva").desc(), Persona.owner_id.is_(None).desc(), Persona.name)
    )
    return list(result.all())


def _blob_owner(blob_key: str) -> uuid.UUID:
    """Dosyayı yükleyen kullanıcı (dosya onun anahtarıyla şifreli). Hazır karakterin sahibi yok;
    dosyasını admin yükler, anahtar yolun başındaki kullanıcı id'sinden bulunur."""
    return uuid.UUID(blob_key.split("/", 1)[0])


async def delete(
    db: AsyncSession,
    store: EncryptedStore,
    persona: Persona,
    registry: ProviderRegistry | None = None,
    *,
    actor: User | None = None,
) -> None:
    """Karakteri, yüz görselini, yüklenen sesini ve (veritabanında zincirleme) ona ait
    sohbetleri siler. Hazır karakter silinmez, gizlenir: silinse açılışta yeniden yazılırdı;
    panelden tekrar açılabilir."""
    if persona.owner_id is None:
        persona.visibility = "private"
        persona.policy = {**(persona.policy or {}), "admin_edited": True}
        if actor is not None:
            _audit_admin(db, "character.hidden_by_admin", actor, persona)
        await db.commit()
        return
    if persona.face_blob_key:
        await store.delete("media", persona.face_blob_key)
    old_voice = voice_asset(persona)
    voice_blob = _voice_blob(persona)
    if voice_blob:
        await store.delete("media", voice_blob)
    audit.record(
        db,
        action="character.deleted",
        target_type="persona",
        target_id=persona.id,
        user_id=persona.owner_id,
        actor_id=actor.id if actor is not None else persona.owner_id,
    )
    await db.delete(persona)
    await db.commit()
    if old_voice and registry is not None:
        await _drop_voice(registry, old_voice)


async def set_face(
    db: AsyncSession,
    store: EncryptedStore,
    user: User,
    persona: Persona,
    *,
    media_type: str,
    data: bytes,
) -> None:
    """Yüz görselini doğrular, temizler (EXIF/konum silinir, PNG'ye çevrilir) ve şifreli kaydeder.
    Yenisi eskisinin yerine geçer."""
    if not data:
        raise CharacterError("file_empty", status=422)
    if len(data) > FACE_SIZE_LIMIT:
        raise CharacterError("file_too_large", status=413)
    if media_type not in IMAGE_TYPES:
        raise CharacterError("unsupported_media_type", status=415)
    if sniff_container(data) != media_type.split("/", 1)[1]:
        raise CharacterError("media_type_mismatch", status=415)
    try:
        png = await asyncio.to_thread(normalize_face_image, data)
    except BiometricError as exc:
        raise CharacterError(exc.code, status=exc.status) from exc

    old_key = persona.face_blob_key
    new_key = f"{user.id}/characters/{persona.id}/{uuid.uuid4()}"
    await store.put(db, user.id, "media", new_key, png)
    persona.face_blob_key = new_key
    persona.face_media_type = "image/png"
    audit.record(
        db,
        action="character.face_set",
        target_type="persona",
        target_id=persona.id,
        user_id=user.id,
        actor_id=user.id,
        meta={"rights_confirmed": True},
    )
    await db.commit()
    if old_key:
        await store.delete("media", old_key)


async def remove_face(db: AsyncSession, store: EncryptedStore, persona: Persona) -> None:
    old_key = persona.face_blob_key
    persona.face_blob_key = None
    persona.face_media_type = None
    audit.record(
        db,
        action="character.face_removed",
        target_type="persona",
        target_id=persona.id,
        user_id=persona.owner_id,
        actor_id=persona.owner_id,
    )
    await db.commit()
    if old_key:
        await store.delete("media", old_key)


async def face(db: AsyncSession, store: EncryptedStore, persona: Persona) -> CharacterFace | None:
    """Karakterin yüz görseli (sahibinin anahtarıyla çözülür)."""
    if persona.face_blob_key is None:
        return None
    data = await store.get(db, _blob_owner(persona.face_blob_key), "media", persona.face_blob_key)
    return CharacterFace(data, persona.face_media_type or "image/png")


def voice_asset(persona: Persona) -> tuple[str, str] | None:
    """Karaktere yüklenen sesin ses sunucusundaki kaydı: (sağlayıcı, kayıt id'si)."""
    value = (persona.policy or {}).get("voice_asset")
    if not isinstance(value, dict):
        return None
    provider, asset_id = value.get("provider"), value.get("asset_id")
    if isinstance(provider, str) and isinstance(asset_id, str) and provider and asset_id:
        return provider, asset_id
    return None


async def _drop_voice(registry: ProviderRegistry, asset: tuple[str, str]) -> None:
    """Eski ses kaydını ses sunucusundan siler; sunucu kapalıysa sessizce geçer."""
    provider = registry.voice_enrollment()
    if provider.name != asset[0]:
        return
    with contextlib.suppress(ProviderError):
        await provider.delete_voice(asset[1])


async def set_voice(
    db: AsyncSession,
    store: EncryptedStore,
    registry: ProviderRegistry,
    user: User,
    persona: Persona,
    *,
    data: bytes,
) -> None:
    """Karakterin sesini yüklenen kayıttan oluşturur (kullanıcının hak + 18+ beyanıyla, yüz
    görseliyle aynı kural; ADR 0009 demo istisnası). Kayıt ses sunucusuna gider; sunucu onu
    her cümlede örnek olarak kullanır. Yenisi eskisinin yerine geçer."""
    if not data:
        raise CharacterError("file_empty", status=422)
    if len(data) > VOICE_SIZE_LIMIT:
        raise CharacterError("file_too_large", status=413)
    container = sniff_container(data)
    media_type = _AUDIO_BY_CONTAINER.get(container or "")
    if media_type is None:
        raise CharacterError("unsupported_media_type", status=415)
    provider = registry.voice_enrollment()
    try:
        ref = await provider.create_voice(
            [EnrollmentSample(data, media_type)], label=f"character:{persona.id}"
        )
    except ProviderError as exc:
        if "sample_too_short" in str(exc):
            raise CharacterError("sample_too_short", status=422) from exc
        if exc.retryable:
            raise CharacterError("voice_server_unavailable", status=503) from exc
        raise CharacterError("voice_rejected", status=422) from exc

    # Ses sunucusu yeni sesi ilk kullanışta hazırlıyor (~40 sn); görüşmede değil şimdi olsun.
    warm = getattr(provider, "warm_voice", None)
    if warm is not None:
        with contextlib.suppress(ProviderError):
            await warm(ref.asset_id)

    old = voice_asset(persona)
    old_blob = _voice_blob(persona)
    # Kaydın asıl kopyası bizde, sahibinin anahtarıyla şifreli: ses sunucusundaki kopya
    # kaybolursa (disk değişti, sunucu yenilendi) buradan yeniden oluşturulur.
    blob_key = f"{user.id}/characters/{persona.id}/voice-{uuid.uuid4()}"
    await store.put(db, user.id, "media", blob_key, data)
    persona.policy = {
        **(persona.policy or {}),
        "voice_asset": {
            "provider": ref.provider,
            "asset_id": ref.asset_id,
            "blob_key": blob_key,
            "media_type": media_type,
        },
    }
    audit.record(
        db,
        action="character.voice_set",
        target_type="persona",
        target_id=persona.id,
        user_id=user.id,
        actor_id=user.id,
        meta={"rights_confirmed": True},
    )
    await db.commit()
    if old:
        await _drop_voice(registry, old)
    if old_blob:
        await store.delete("media", old_blob)


def _voice_blob(persona: Persona) -> str | None:
    value = (persona.policy or {}).get("voice_asset")
    key = value.get("blob_key") if isinstance(value, dict) else None
    return key if isinstance(key, str) and key else None


async def restore_voice(
    db: AsyncSession, store: EncryptedStore, registry: ProviderRegistry, persona: Persona
) -> str | None:
    """Ses sunucusu karakterin sesini kaybettiyse bizdeki şifreli kopyadan yeniden oluşturur.
    Yeni id'yi döner; kopya yoksa ya da sunucu kapalıysa ``None``."""
    value = (persona.policy or {}).get("voice_asset")
    blob_key = _voice_blob(persona)
    if not isinstance(value, dict) or blob_key is None:
        return None
    data = await store.get(db, _blob_owner(blob_key), "media", blob_key)
    provider = registry.voice_enrollment()
    try:
        ref = await provider.create_voice(
            [EnrollmentSample(data, str(value.get("media_type") or "audio/wav"))],
            label=f"character:{persona.id}",
        )
    except ProviderError:
        return None
    persona.policy = {
        **(persona.policy or {}),
        "voice_asset": {**value, "provider": ref.provider, "asset_id": ref.asset_id},
    }
    audit.record(
        db,
        action="character.voice_restored",
        target_type="persona",
        target_id=persona.id,
        user_id=persona.owner_id,
        actor_id=None,
    )
    await db.commit()
    return ref.asset_id


async def remove_voice(
    db: AsyncSession, store: EncryptedStore, registry: ProviderRegistry, persona: Persona
) -> None:
    old = voice_asset(persona)
    old_blob = _voice_blob(persona)
    policy = dict(persona.policy or {})
    policy.pop("voice_asset", None)
    persona.policy = policy
    audit.record(
        db,
        action="character.voice_removed",
        target_type="persona",
        target_id=persona.id,
        user_id=persona.owner_id,
        actor_id=persona.owner_id,
    )
    await db.commit()
    if old:
        await _drop_voice(registry, old)
    if old_blob:
        await store.delete("media", old_blob)
