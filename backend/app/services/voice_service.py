"""Sesli/görüntülü görüşme (CLAUDE.md §4.3, §5.3; Faz 2).

İki taraf var:

- **API tarafı** (``start_call``, ``end_call``, gecikme özeti): kullanıcı "ara"ya basınca bir
  görüşme kaydı açar ve tarayıcıya LiveKit odası için kısa ömürlü, tek odaya bağlı bir token
  verir. Ajanı (``realtime/``) token'ın içine gömülü "dispatch" çağırır; ajan görüşmenin
  id'sini oradan okur — tarayıcı bunu değiştiremez.
- **Ajan tarafı** (``CallTurns``): her turda kullanıcının sözünü kaydeder, EVA'nın cevabı için
  LLM isteğini metin sohbetiyle aynı yoldan kurar (aynı persona, aynı hafıza, aynı geçmiş;
  kanal değişse de konuşma kaldığı yerden sürer, §5.3), cevabı (yarıda kesildiyse "kesildi"
  işaretiyle) ve tur sürelerini yazar.

Sıcak yol kuralı aynı: bir geçmiş okuma, bir hafıza sorgusu, bir LLM akışı (§2.7).
"""

import asyncio
import json
import secrets
import statistics
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from livekit import api as lk_api
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.database import utcnow, utcnow_after
from app.models.call import CallSession, TurnLatency
from app.models.conversation import Conversation, Message
from app.models.persona import Persona
from app.models.user import User
from app.persona.media import (
    FILE_PREFIX,
    OWN,
    PERSONA_FACE,
    MediaNotConfiguredError,
    load_catalog,
    media_image,
)
from app.providers.base import EnrollmentSample, LLMRequest
from app.providers.registry import ProviderRegistry
from app.services import (
    billing_service,
    biometric_service,
    character_service,
    legacy_service,
    media_service,
    memory_extraction,
    memory_retrieval,
    persona_service,
    relationship_service,
)
from app.services.chat_service import ChatService
from app.services.crisis import NO_CRISIS, CrisisSignal
from app.storage.encrypted import EncryptedStore

CallMode = Literal["voice", "video"]
EndReason = Literal[
    "user", "idle", "max_duration", "disconnected", "replaced", "error", "consent_revoked"
]

# Görüşme açılınca EVA'nın ilk sözü için sahte "kullanıcı turu" (kaydedilmez).
CALL_OPENING_CUE = (
    "(Sesli görüşme şimdi başladı. Kullanıcıyı kısaca, doğal bir şekilde selamla; "
    "konuşmanın geçmişi varsa ona uygun bir giriş yap.)"
)


class VoiceNotConfiguredError(RuntimeError):
    pass


class CallNotFoundError(LookupError):
    pass


class GuestNotAllowedError(RuntimeError):
    """Misafir hesabı görüntülü görüşme açamaz (dakikası pahalı; ADR 0016). Giriş yapmalı."""


class MediaNotReadyError(RuntimeError):
    """Kendi sesinle/yüzünle görüşme istendi ama aktif (onaylı, rızası geçerli) klon yok."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class CallMedia:
    """Bu görüşmede EVA hangi sesle konuşacak, hangi yüzle görünecek (sağlayıcıdaki id'ler)."""

    voice_id: str
    avatar_id: str | None
    # Fotoğraftan çalışan avatar (ör. eva_face) için kullanıcının rızalı yüz fotoğrafı.
    avatar_image: EnrollmentSample | None = None


@dataclass(frozen=True, slots=True)
class StartedCall:
    call: CallSession
    url: str
    token: str


# --- API tarafı -----------------------------------------------------------------


async def start_call(
    db: AsyncSession,
    settings: Settings,
    user: User,
    *,
    persona_id: uuid.UUID | None,
    mode: CallMode,
    registry: ProviderRegistry,
) -> StartedCall:
    if not settings.voice_configured:
        raise VoiceNotConfiguredError
    if mode == "video" and user.is_guest:
        raise GuestNotAllowedError
    if persona_id is None:
        persona = await persona_service.get_default_eva(db)
    else:
        persona = await persona_service.get_persona_for_user(db, user, persona_id)
    await legacy_service.ensure_can_talk(db, persona, user)

    # Kullanıcının seçtiği ses ve yüz (seçmediyse personanın varsayılanı). "Kendi" seçildiyse
    # rızalı kayıt şu an aktif olmalı; görüşme boyunca her turda yeniden kontrol edilir.
    choice = await media_service.chosen(db, settings, registry, user, persona)
    if persona.type == "legacy":
        # Miras'ta ses ve yüz her zaman sahibinin klonu ve fotoğrafıdır (ADR 0010).
        choice = media_service.Choice(voice=OWN, avatar=OWN)
    media_owner = legacy_service.media_owner_id(persona, user)
    if (
        choice.voice == OWN
        and await biometric_service.active_asset(db, media_owner, "voice") is None
    ):
        raise MediaNotReadyError("no_active_voice")
    if (
        mode == "video"
        and choice.avatar == OWN
        and await biometric_service.active_asset(db, media_owner, "face") is None
    ):
        raise MediaNotReadyError("no_active_avatar")
    # Seçilen yüz bu avatar sağlayıcısında tanımlı değilse görüşmeyi hiç açma: yoksa ajan
    # kurulumda düşer ve kullanıcı ekranda boşuna bekler.
    if mode == "video" and not media_service.avatar_ready(settings, registry, choice.avatar):
        raise MediaNotReadyError("persona_media_not_configured")

    # Aynı anda tek görüşme: açık kalmış eskileri kapat (sekme kapanmış olabilir). Bakiyeden
    # önce: kapanan görüşmenin süresi de düşülsün.
    await db.execute(
        update(CallSession)
        .where(CallSession.user_id == user.id, CallSession.status != "ended")
        .values(status="ended", ended_at=utcnow(), end_reason="replaced")
        .execution_options(synchronize_session=False)
    )
    # Planın kalan dakikası ve (görüntülüde) sağlayıcı bütçe kilidi (ADR 0013).
    max_duration = await billing_service.call_limit_s(
        db,
        settings,
        user,
        mode,
        settings.video_max_duration_s if mode == "video" else settings.voice_max_duration_s,
    )
    conversation = await _conversation_for_call(db, user, persona)
    call = CallSession(
        user_id=user.id,
        conversation_id=conversation.id,
        mode=mode,
        voice_key=choice.voice,
        avatar_key=choice.avatar if mode == "video" else None,
        room_name=f"eva-{secrets.token_hex(12)}",
        max_duration_s=max_duration,
        idle_timeout_s=settings.call_idle_timeout_s,
    )
    db.add(call)
    await db.commit()
    return StartedCall(call=call, url=str(settings.livekit_url), token=_mint_token(settings, call))


def _mint_token(settings: Settings, call: CallSession) -> str:
    """Tek odaya, kısa süreliğine giriş izni. Kullanıcı sadece mikrofonunu yayınlayabilir;
    kendi bilgilerini değiştiremez. Ajan çağrısı (dispatch) token'ın içinde, imzalı."""
    if not settings.livekit_api_key or settings.livekit_api_secret is None:
        raise VoiceNotConfiguredError
    dispatch = lk_api.RoomAgentDispatch(
        agent_name=settings.voice_agent_name,
        metadata=json.dumps({"call_id": str(call.id)}),
    )
    return (
        lk_api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret.get_secret_value())
        .with_identity(f"user-{call.user_id}")
        .with_name("user")
        .with_ttl(timedelta(seconds=settings.call_token_ttl_s))
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=call.room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=False,
                can_publish_sources=["microphone"],
                can_update_own_metadata=False,
            )
        )
        .with_room_config(lk_api.RoomConfiguration(agents=[dispatch]))
        .to_jwt()
    )


async def _conversation_for_call(db: AsyncSession, user: User, persona: Persona) -> Conversation:
    """Bu personayla en son konuşmaya devam eder (metinden sese geçince kaldığı yerden, §5.3);
    hiç yoksa yeni bir konuşma açar."""
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user.id, Conversation.persona_id == persona.id)
        .order_by(Conversation.updated_at.desc())
        .limit(1)
    )
    conversation = result.scalar_one_or_none()
    if conversation is None:
        conversation = Conversation(user_id=user.id, persona_id=persona.id, channel="voice")
        db.add(conversation)
        await db.flush()
    return conversation


async def get_call(db: AsyncSession, user: User, call_id: uuid.UUID) -> CallSession:
    result = await db.execute(
        select(CallSession).where(CallSession.id == call_id, CallSession.user_id == user.id)
    )
    call = result.scalar_one_or_none()
    if call is None:
        raise CallNotFoundError(str(call_id))
    return call


async def end_call(db: AsyncSession, call: CallSession, reason: EndReason) -> None:
    """Görüşmeyi kapatır (tekrar çağrılırsa bir şey yapmaz) ve anı çıkarmayı sıraya koyar."""
    if call.status == "ended":
        return
    call.status = "ended"
    call.ended_at = utcnow()
    call.end_reason = reason
    conversation = await db.get(Conversation, call.conversation_id)
    if conversation is not None:
        # Sesli görüşme bitince beklemeden anı çıkarılsın (metinde 10 dk sessizlik bekleniyor).
        await memory_extraction.schedule(db, conversation, idle_s=0)
    await db.commit()


@dataclass(frozen=True, slots=True)
class StageSummary:
    p50: float | None
    p95: float | None
    count: int


LATENCY_STAGES = (
    "e2e_ms",
    "end_of_turn_ms",
    "stt_final_ms",
    "llm_ttft_ms",
    "tts_ttfb_ms",
    "avatar_first_frame_ms",
)


async def recent_turns(db: AsyncSession, user_id: uuid.UUID, limit: int = 100) -> list[TurnLatency]:
    result = await db.execute(
        select(TurnLatency)
        .where(TurnLatency.user_id == user_id)
        .order_by(TurnLatency.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


def summarize(turns: Sequence[TurnLatency]) -> dict[str, StageSummary]:
    out: dict[str, StageSummary] = {}
    for stage in LATENCY_STAGES:
        values = sorted(v for t in turns if (v := getattr(t, stage)) is not None)
        out[stage] = StageSummary(
            p50=_percentile(values, 50), p95=_percentile(values, 95), count=len(values)
        )
    return out


def _percentile(values: Sequence[float], pct: int) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return float(values[0])
    return float(statistics.quantiles(values, n=100, method="inclusive")[pct - 1])


# --- ajan tarafı ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TurnTimings:
    """Bir turun aşama süreleri (milisaniye). Bilinmeyen None kalır."""

    end_of_turn_ms: float | None = None
    stt_final_ms: float | None = None
    llm_ttft_ms: float | None = None
    tts_ttfb_ms: float | None = None
    avatar_first_frame_ms: float | None = None
    e2e_ms: float | None = None


CrisisSink = Callable[[frozenset[str]], Awaitable[None]]


class CallTurns:
    """Gerçek zamanlı ajanın bir görüşme boyunca kullandığı veritabanı işlemleri."""

    def __init__(self, chat: ChatService) -> None:
        self._chat = chat
        self._late: set[asyncio.Task[None]] = set()

    def _watch_late_crisis(self, signal: CrisisSignal, sink: CrisisSink) -> None:
        async def watch() -> None:
            late = await self._chat.crisis.late_categories(signal)
            if late:
                await sink(late)

        task = asyncio.create_task(watch())
        self._late.add(task)  # görev çöpe gitmesin diye referansı tut
        task.add_done_callback(self._late.discard)

    async def open(self, db: AsyncSession, call_id: uuid.UUID) -> CallSession:
        """Ajan bağlanınca: görüşme geçerli mi, bitmemiş mi; öyleyse "active" yap."""
        call = await db.get(CallSession, call_id)
        if call is None or call.status == "ended":
            raise CallNotFoundError(str(call_id))
        if call.status == "created":
            call.status = "active"
            call.started_at = utcnow()
            await db.commit()
        return call

    async def persona_slug(self, db: AsyncSession, call_id: uuid.UUID) -> str:
        """Görüşmedeki personanın kısa adı (ses/yüz seçimi için; şimdilik sadece "eva")."""
        _call, _conversation, persona, _user = await self._load(db, call_id)
        return persona.slug or "eva"

    async def backup_voice_id(
        self, db: AsyncSession, call_id: uuid.UUID, *, media_config: Path, provider: str
    ) -> str | None:
        """Yedek ses sağlayıcısındaki ses (asıl ses sunucusu, ör. GPU, düşerse görüşme bu sesle
        sürer). Sırayla: görüşmenin seçili katalog sesi → personanın varsayılan sesi → EVA'nın
        sesi. Kullanıcının kendi klonu yedek sağlayıcıda yoktur; o zaman varsayılana düşülür.
        Hiçbiri o sağlayıcıda tanımlı değilse ``None`` (yedek kullanılmaz)."""
        call, _conversation, persona, _user = await self._load(db, call_id)
        catalog = load_catalog(media_config)
        keys = [call.voice_key]
        for slug in (persona.slug, "eva"):
            try:
                keys.append(catalog.default(slug or "eva", "voice"))
            except MediaNotConfiguredError:
                pass
        keys.append("eva")
        for key in keys:
            if not key or key == OWN:
                continue
            try:
                return catalog.provider_id("voice", key, provider)
            except MediaNotConfiguredError:
                continue
        return None

    async def call_media(
        self,
        db: AsyncSession,
        call_id: uuid.UUID,
        *,
        media_config: Path,
        tts_provider: str,
        avatar_provider: str | None,
        avatar_accepts_image: bool = False,
        store: EncryptedStore | None = None,
    ) -> CallMedia:
        """Görüşmenin sesi ve (görüntülüde) yüzü: görüşme başlarken seçilen katalog sesi/yüzü
        ya da kullanıcının kendi klonu/fotoğrafı. Kendi klonuysa rıza o an kontrol edilir; klon
        başka bir sağlayıcıda oluşturulmuşsa kullanılamaz.

        Avatar sağlayıcısı fotoğraftan çalışıyorsa (``avatar_accepts_image``) kullanıcının rızalı
        fotoğrafı şifreli depodan ya da katalog görseli (``file:``) diskten okunur ve yalnızca bu
        görüşme için sağlayıcıya verilir."""
        call, _conversation, persona, user = await self._load(db, call_id)
        catalog = load_catalog(media_config)
        media_owner = legacy_service.media_owner_id(persona, user)

        if call.voice_key == OWN:
            voice_asset = await biometric_service.active_asset(db, media_owner, "voice")
            if voice_asset is None:
                raise MediaNotReadyError("no_active_voice")
            if voice_asset.provider != tts_provider:
                raise MediaNotReadyError("voice_provider_mismatch")
            voice_id = voice_asset.asset_id
        elif call.voice_key == PERSONA_FACE:
            # Karaktere yüklenen ses (sahibinin hak + 18+ beyanıyla; ADR 0009 demo istisnası).
            persona_voice = media_service.persona_voice_id(persona, tts_provider)
            if persona_voice is None:
                raise MediaNotReadyError("no_persona_voice")
            voice_id = persona_voice
        else:
            try:
                voice_id = catalog.provider_id("voice", call.voice_key, tts_provider)
            except MediaNotConfiguredError as exc:
                raise MediaNotReadyError("persona_media_not_configured") from exc

        if not avatar_provider:
            return CallMedia(voice_id=voice_id, avatar_id=None)

        avatar_key = call.avatar_key or catalog.default(persona.slug or "eva", "avatar")
        if avatar_key == OWN:
            avatar_asset = await biometric_service.active_asset(db, media_owner, "face")
            if avatar_asset is None:
                raise MediaNotReadyError("no_active_avatar")
            if avatar_asset.provider != avatar_provider:
                raise MediaNotReadyError("avatar_provider_mismatch")
            if not avatar_accepts_image:
                return CallMedia(voice_id=voice_id, avatar_id=avatar_asset.asset_id)
            if store is None:
                raise ValueError("store is required for image avatars")
            photo = await biometric_service.face_photo(
                db, store, media_owner, avatar_asset.enrollment_id
            )
            if photo is None:
                raise MediaNotReadyError("no_avatar_photo")
            return CallMedia(
                voice_id=voice_id,
                avatar_id=avatar_asset.asset_id,
                avatar_image=EnrollmentSample(photo.data, photo.media_type),
            )

        if avatar_key == PERSONA_FACE:
            # Karakterin kendi yüz görseli (ADR 0009): yalnızca görselden çalışan sağlayıcıda.
            if not avatar_accepts_image:
                raise MediaNotReadyError("persona_media_not_configured")
            if store is None:
                raise ValueError("store is required for image avatars")
            face = await character_service.face(db, store, persona)
            if face is None:
                raise MediaNotReadyError("no_persona_face")
            return CallMedia(
                voice_id=voice_id,
                avatar_id=f"persona:{persona.id}",
                avatar_image=EnrollmentSample(face.data, face.media_type),
            )

        try:
            avatar_id = catalog.provider_id("avatar", avatar_key, avatar_provider)
            image = None
            # Yerel görsel (``file:``) yalnızca fotoğraftan çalışan sağlayıcıda anlamlı.
            if avatar_id.startswith(FILE_PREFIX):
                if not avatar_accepts_image:
                    raise MediaNotConfiguredError(f"{avatar_provider} cannot use an image")
                image = media_image(media_config, avatar_id)
        except MediaNotConfiguredError as exc:
            raise MediaNotReadyError("persona_media_not_configured") from exc
        return CallMedia(voice_id=voice_id, avatar_id=avatar_id, avatar_image=image)

    async def media_still_allowed(self, db: AsyncSession, call_id: uuid.UUID) -> bool:
        """Kendi klonu/fotoğrafıyla yapılan görüşmede rıza hâlâ geçerli mi? Her turda sorulur:
        rıza geri alınırsa görüşme o an biter (§11.3 "kullanım anında durur"). Miras'ta ses ve
        yüz sahibinindir; alıcının erişimi de her turda yeniden kontrol edilir."""
        try:
            call, _conversation, persona, user = await self._load(db, call_id)
            await legacy_service.ensure_can_talk(db, persona, user)
        except (CallNotFoundError, legacy_service.LegacyNotReadyError):
            return False
        media_owner = legacy_service.media_owner_id(persona, user)
        if (
            call.voice_key == OWN
            and await biometric_service.active_asset(db, media_owner, "voice") is None
        ):
            return False
        return not (
            call.mode == "video"
            and call.avatar_key == OWN
            and await biometric_service.active_asset(db, media_owner, "face") is None
        )

    async def is_ended(self, db: AsyncSession, call_id: uuid.UUID) -> bool:
        status = await db.scalar(select(CallSession.status).where(CallSession.id == call_id))
        return status in (None, "ended")

    async def prepare_reply(
        self,
        db: AsyncSession,
        call_id: uuid.UUID,
        *,
        user_item_id: str | None,
        user_text: str | None,
        on_crisis: CrisisSink | None = None,
    ) -> LLMRequest:
        """EVA'nın cevabı için LLM isteğini kurar. ``user_text`` yoksa görüşmenin açılış
        selamıdır. Veritabanına yazmaz: LiveKit kullanıcı daha konuşurken cevabı erkenden
        hazırlamaya başlar (``preemptive_generation``) ve kullanıcı devam ederse o denemeyi
        atar; söz, tur kesinleşince ``save_user_turn`` ile kaydedilir.

        ``on_crisis``: kriz bekçisi bir sinyal görürse çağrılır (ajan ekrana yardım bandı
        açtırır). Sınıflandırıcı geç kalırsa sonucu arkada beklenir, gelince yine çağrılır."""
        _call, conversation, persona, user = await self._load(db, call_id)
        history = await self._chat.load_history(db, conversation)
        content = CALL_OPENING_CUE
        if user_text:
            # Bu söz kaydedildiyse (aynı tur yeniden üretiliyorsa) geçmişte iki kez görünmesin.
            if user_item_id:
                key = _item_key(user_item_id)
                history = [m for m in history if m.idempotency_key != key]
            content = user_text
        recalled = memory_retrieval.Recall(life=[], memories=[])
        crisis = NO_CRISIS
        if user_text:
            # Metin sohbetindeki gibi: anı araması ve kriz kontrolü (§11.6) aynı anda.
            recent = [m.content for m in history if m.role == "user"]
            recalled, crisis = await asyncio.gather(
                memory_retrieval.recall(
                    db, user_id=user.id, persona_id=persona.id, query_text=user_text
                ),
                self._chat.crisis.check(
                    user_text, key=str(conversation.id), recent=recent, channel="voice"
                ),
            )
        if on_crisis is not None:
            if crisis.active:
                await on_crisis(crisis.categories)
            elif crisis.pending is not None:
                self._watch_late_crisis(crisis, on_crisis)
        definition = await legacy_service.prompt_definition(db, persona, user)
        return self._chat.build_request(
            persona,
            user,
            history,
            content,
            recalled.memories,
            life=recalled.life,
            feature="realtime",
            channel="voice",
            definition=definition,
            crisis=crisis,
            stage=await relationship_service.stage_of(db, user.id, persona.id),
        )

    async def save_user_turn(
        self, db: AsyncSession, call_id: uuid.UUID, *, item_id: str, text: str
    ) -> None:
        """Kullanıcının kesinleşmiş sözünü yazar. Aynı tur iki kez gelirse bir kez kaydedilir."""
        if not text.strip():
            return
        call = await db.get(CallSession, call_id)
        if call is None:
            return
        key = _item_key(item_id)
        exists = await db.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == call.conversation_id, Message.idempotency_key == key)
        )
        if exists:
            return
        last = await db.scalar(
            select(func.max(Message.created_at)).where(
                Message.conversation_id == call.conversation_id
            )
        )
        db.add(
            Message(
                conversation_id=call.conversation_id,
                role="user",
                content=text,
                channel="voice",
                idempotency_key=key,
                created_at=utcnow_after(last),
            )
        )
        conversation = await db.get(Conversation, call.conversation_id)
        if conversation is not None:
            conversation.updated_at = utcnow()
        await db.commit()

    async def save_reply(
        self,
        db: AsyncSession,
        call_id: uuid.UUID,
        *,
        item_id: str,
        text: str,
        interrupted: bool,
        timings: TurnTimings,
    ) -> None:
        """EVA'nın söylediğini (söz kesildiyse sadece söyleyebildiği kadarını) ve tur
        sürelerini yazar. Aynı cevap iki kez gelirse bir kez kaydedilir."""
        call = await db.get(CallSession, call_id)
        if call is None:
            return
        key = _item_key(item_id)
        exists = await db.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == call.conversation_id, Message.idempotency_key == key)
        )
        if exists:
            return
        last = await db.scalar(
            select(func.max(Message.created_at)).where(
                Message.conversation_id == call.conversation_id
            )
        )
        if text.strip():
            db.add(
                Message(
                    conversation_id=call.conversation_id,
                    role="assistant",
                    content=text,
                    channel="voice",
                    interrupted=interrupted,
                    idempotency_key=key,
                    created_at=utcnow_after(last),
                )
            )
        db.add(
            TurnLatency(
                call_id=call.id,
                user_id=call.user_id,
                interrupted=interrupted,
                end_of_turn_ms=timings.end_of_turn_ms,
                stt_final_ms=timings.stt_final_ms,
                llm_ttft_ms=timings.llm_ttft_ms,
                tts_ttfb_ms=timings.tts_ttfb_ms,
                avatar_first_frame_ms=timings.avatar_first_frame_ms,
                e2e_ms=timings.e2e_ms,
            )
        )
        await db.commit()

    async def close(self, db: AsyncSession, call_id: uuid.UUID, reason: EndReason) -> None:
        call = await db.get(CallSession, call_id)
        if call is not None:
            await end_call(db, call, reason)

    async def _load(
        self, db: AsyncSession, call_id: uuid.UUID
    ) -> tuple[CallSession, Conversation, Persona, User]:
        call = await db.get(CallSession, call_id)
        if call is None:
            raise CallNotFoundError(str(call_id))
        conversation = await db.get(Conversation, call.conversation_id)
        user = await db.get(User, call.user_id)
        persona = (
            await db.get(Persona, conversation.persona_id) if conversation is not None else None
        )
        if conversation is None or user is None or persona is None:
            raise CallNotFoundError(str(call_id))
        return call, conversation, persona, user


def _item_key(item_id: str) -> str:
    """LiveKit'in tur id'si -> mesajın tekrar-koruma anahtarı (en fazla 64 karakter)."""
    return f"lk:{item_id}"[:64]
