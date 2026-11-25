"""EVA'nın sesli görüşme ajanı (LiveKit Agents; CLAUDE.md §4.3, Faz 2).

Akış: tarayıcı odaya girer → LiveKit, token'daki çağrıyla bu ajanı odaya gönderir → ajan
görüşme kaydını açar → kullanıcıyı dinler (VAD + Türkçe tur sonu modeli) → konuşma bitince
cevabı LLM'den akıtır → TTS ilk kelimelerle başlar → kullanıcı söze girerse anında susar.

Her tur veritabanına yazılır (``CallTurns``): kullanıcının sözü, EVA'nın söyleyebildiği kadarı
(kesildiyse işaretli) ve aşama süreleri. Görüşme bitince anı çıkarma sıraya girer.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    JobProcess,
    TurnHandlingOptions,
    inference,
    llm,
    room_io,
)
from livekit.agents.worker import ServerEnvOption
from livekit.plugins import silero
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.database import create_engine, create_session_factory
from app.persona.compiler import PersonaCompiler
from app.providers.base import AvatarSessionRequest, LLMRequest, MediaRoom, RoomAvatarSession
from app.providers.http import ssl_context
from app.providers.registry import ProviderRegistry, build_registry
from app.services.chat_service import ChatService
from app.services.voice_service import CallTurns, EndReason, TurnTimings
from app.storage.encrypted import EncryptedStore
from app.storage.factory import build_encrypted_store
from eva_realtime.adapters import EvaLLM, EvaSTT, EvaTTS, HedgedLLM
from eva_realtime.avatar import mint_avatar_token, room_avatar_output

# Ajanın odadaki katılımcı özellikleri (tarayıcı okur). İçerik taşımazlar, yalnızca işaret.
CRISIS_ATTRIBUTE = "eva.crisis"
AVATAR_ATTRIBUTE = "eva.avatar"

log = logging.getLogger("eva.realtime")

# Tur sonu ayarları (ölçüm 2026-11-25, `scripts/measure_call.py --speech`): modelin Türkçe eşiği
# 0,255; tamamlanmış cümlelerimiz ("...biraz konuşalım mı?") 0,19-0,24 aldı, model "bitmedi" deyip
# her turda en uzun bekleme olan 2,5 sn'yi bekliyordu. Gerçek konuşmada bitmiş cümleler 0,18-0,65.
# Eşik 0,15; emin olamazsa en fazla 1,5 sn bekler. Lafı erken kesiyorsa eşik ya da süre artırılır.
TURN_END_THRESHOLD_TR = 0.15
TURN_END_MAX_WAIT_S = 1.5
VAD_MIN_SILENCE_S = 0.4
# OpenAI'nin ilk kelimesi bu kadar gecikirse yedek istek gönderilir (bkz. HedgedLLM).
LLM_BACKUP_AFTER_S = 2.5

# EVA'nın sesi 24 kHz üretilir (avatar farklı hız isterse LiveKit çevirir).
OUTPUT_SAMPLE_RATE = 24_000


@dataclass(frozen=True, slots=True)
class Runtime:
    """Süreç başına bir kez kurulan paylaşılan parçalar."""

    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    registry: ProviderRegistry
    turns: CallTurns
    # Kullanıcının rızalı yüz fotoğrafı buradan okunur (fotoğraftan çalışan avatarlar).
    store: EncryptedStore


@lru_cache
def runtime() -> Runtime:
    settings = get_settings()
    registry = build_registry(settings)
    chat = ChatService(registry=registry, compiler=PersonaCompiler(), settings=settings)
    return Runtime(
        settings=settings,
        session_factory=create_session_factory(create_engine(settings.database_url)),
        registry=registry,
        turns=CallTurns(chat),
        store=build_encrypted_store(settings),
    )


class SetupClock:
    """Görüşme kurulumunun aşama süreleri (ms). Yalnızca süre loglanır, içerik değil (§2.6)."""

    def __init__(self) -> None:
        self._start = self._last = time.perf_counter()
        self.steps: list[tuple[str, int]] = []

    def mark(self, step: str) -> None:
        now = time.perf_counter()
        self.steps.append((step, round((now - self._last) * 1000)))
        self._last = now

    def summary(self) -> str:
        total = round((self._last - self._start) * 1000)
        return " ".join(f"{name}={ms}" for name, ms in self.steps) + f" total={total}"


def parse_call_id(metadata: str | None) -> uuid.UUID:
    """Ajan çağrısının içindeki görüşme id'si. Bu bilgi API'nin imzaladığı token'dan gelir;
    tarayıcı değiştiremez."""
    data = json.loads(metadata or "{}")
    return uuid.UUID(str(data["call_id"]))


def timings_from(
    user_metrics: dict[str, Any], reply_metrics: dict[str, Any], *, avatar: bool = False
) -> TurnTimings:
    """LiveKit'in saniye cinsinden ölçümlerini bizim milisaniyelik tur kaydımıza çevirir."""

    def ms(source: dict[str, Any], key: str) -> float | None:
        value = source.get(key)
        return round(float(value) * 1000, 1) if isinstance(value, int | float) else None

    return TurnTimings(
        end_of_turn_ms=ms(user_metrics, "end_of_turn_delay"),
        stt_final_ms=ms(user_metrics, "transcription_delay"),
        llm_ttft_ms=ms(reply_metrics, "llm_node_ttft"),
        tts_ttfb_ms=ms(reply_metrics, "tts_node_ttfb"),
        e2e_ms=ms(reply_metrics, "e2e_latency"),
        # Avatar varken "oynatma başladı" = avatarın ilk konuşan karesi kullanıcıya gitti.
        avatar_first_frame_ms=ms(reply_metrics, "playback_latency") if avatar else None,
    )


# Hazırda bekleyen (ısınmış) görüşme süreci sayısı. LiveKit her görüşmeyi ayrı bir süreçte açar;
# süreç görüşme bitince kapanır, yerine yenisi ısınır (importlar ~4 sn, bilgisayar yeni açıldıysa
# 20-30 sn). `dev`'de LiveKit'in varsayılanı 0'dı: ilk arama süreci sıfırdan açıyordu (~20 sn
# "EVA geliyor…", 2026-11-23). 1 iken de art arda ikinci arama (ör. ilk deneme düşünce hemen
# tekrar) yeni sürecin ısınmasını bekliyordu; bu yüzden 2. Üretimde LiveKit'in varsayılanı kalır.
server = AgentServer(
    num_idle_processes=ServerEnvOption(
        dev_default=2,
        prod_default=AgentServer._default_num_idle_processes.prod_default,
    )
)


def prewarm(proc: JobProcess) -> None:
    # Ses aktivitesi modeli (VAD) her görüşmede yeniden yüklenmesin (ısınma, §4.3).
    # "Sustu" kararı için gereken sessizlik: varsayılan 0,55 sn. Asıl "sözü bitti mi" kararını
    # tur sonu modeli verdiği için kısa tutulur; yazıya çevirme bu an başlar.
    proc.userdata["vad"] = silero.VAD.load(min_silence_duration=VAD_MIN_SILENCE_S)
    # Sertifika deposu (~200 ms, olay döngüsünü bloklar) görüşme gelmeden yüklensin; olay
    # döngüsüne bağlı değildir. Sağlayıcı istemcileri (runtime) ise burada kurulmaz: ısınma,
    # görüşmenin olay döngüsünden farklı bir döngüde çalışır; burada kurulan nesneler görüşmede
    # "bound to a different event loop" hatasıyla EVA'nın cevabını düşürüyordu (2026-11-24).
    ssl_context()


server.setup_fnc = prewarm


@server.rtc_session(agent_name=get_settings().voice_agent_name)
async def entrypoint(ctx: JobContext) -> None:
    """Kurulum sırası hız için ayarlı (ölçüm: ``scripts/measure_call.py``, log "call setup ms"):
    açılış selamı en başta üretilmeye başlar; odaya bağlanma ve avatarın açılması aynı anda
    yürür. Böylece kullanıcı bu adımların toplamını değil, en uzununu bekler."""
    clock = SetupClock()
    rt = runtime()
    call_id = parse_call_id(ctx.job.metadata)
    stt_provider = rt.registry.stt("realtime")
    tts_provider = rt.registry.tts("realtime")
    llm_provider, _ = rt.registry.llm("realtime")
    avatar_provider = rt.registry.avatar("realtime")

    async with rt.session_factory() as db:
        call = await rt.turns.open(db, call_id)
        # Sahte (mock) avatar görüntü üretmez: o durumda görüntülü görüşme sesli devam eder.
        use_avatar = call.mode == "video" and avatar_provider.name != "mock"
        try:
            media = await rt.turns.call_media(
                db,
                call_id,
                media_config=rt.settings.media_config,
                tts_provider=tts_provider.name,
                avatar_provider=avatar_provider.name if use_avatar else None,
                avatar_accepts_image=use_avatar and avatar_provider.accepts_image,
                store=rt.store,
            )
        except Exception:
            log.exception("call media could not be prepared")
            await rt.turns.close(db, call_id, "error")
            await _drop_room(ctx)
            return
    clock.mark("db")

    async def show_crisis_help(categories: frozenset[str]) -> None:
        # Kriz bekçisi bir sinyal gördü (§11.6): ekran 112 bandını açsın. Yalnızca bir işaret
        # gider; kategori ya da metin odaya yazılmaz.
        await ctx.room.local_participant.set_attributes({CRISIS_ATTRIBUTE: "1"})

    async def prepare(item_id: str | None, text: str | None) -> LLMRequest:
        started = time.perf_counter()
        async with rt.session_factory() as db:
            # Kendi klonuyla görüşmede rıza her turda yeniden kontrol edilir (§11.3).
            if not await rt.turns.media_still_allowed(db, call_id):
                finish("consent_revoked")
                raise RuntimeError("consent revoked during call")
            request = await rt.turns.prepare_reply(
                db, call_id, user_item_id=item_id, user_text=text, on_crisis=show_crisis_help
            )
        # LLM'e gitmeden önceki hazırlık (veritabanı, anı arama, kriz kontrolü); yalnızca süre.
        log.info("turn prepare ms: %d", round((time.perf_counter() - started) * 1000))
        return request

    eva_stt = EvaSTT(stt_provider)
    eva_llm = EvaLLM(HedgedLLM(llm_provider, after_s=LLM_BACKUP_AFTER_S), prepare)
    session: AgentSession[None] = AgentSession(
        vad=ctx.proc.userdata["vad"],
        stt=eva_stt,
        llm=eva_llm,
        tts=EvaTTS(tts_provider, voice_id=media.voice_id, sample_rate=OUTPUT_SAMPLE_RATE),
        turn_handling=TurnHandlingOptions(
            # Türkçe destekli ses tabanlı tur sonu modeli, bu makinede (CPU) çalışan küçük sürüm.
            # LiveKit `dev` modunda varsayılan olarak bulut sürümünü seçiyordu: her görüşmede
            # bağlanması 1,5-1,9 sn sürüyor ve EVA'nın selamı onu bekliyordu, her turda da ağ
            # gidiş-dönüşü ekleniyordu (ölçüm 2026-11-25). Üretimde zaten bu sürüm seçiliyor;
            # geliştirme ile üretim artık aynı.
            turn_detection=inference.TurnDetector(
                version="v1-mini", unlikely_threshold={"tr": TURN_END_THRESHOLD_TR}
            ),
            endpointing={"min_delay": 0.3, "max_delay": TURN_END_MAX_WAIT_S},
            interruption={"enabled": True, "mode": "vad"},
            # Kullanıcının sözü yazıya dökülünce cevap, "bitti mi" kararı beklenmeden hazırlanmaya
            # başlar (ölçüm: tur sonu kararı 1,1-2,5 sn sürüyor). Kullanıcı devam ederse deneme
            # atılır; bedeli yalnızca birkaç yüz giriş token'ı. Söz, tur kesinleşince kaydedilir.
            preemptive_generation={"enabled": True},
        ),
        user_away_timeout=float(call.idle_timeout_s),
    )

    end_reason: list[EndReason] = ["disconnected"]
    pending: set[asyncio.Task[None]] = set()
    saves = asyncio.Lock()  # kayıtlar sırayla: önce kullanıcının sözü, sonra EVA'nın cevabı
    last_user_metrics: dict[str, Any] = {}

    def finish(reason: EndReason) -> None:
        end_reason[0] = reason
        session.shutdown(drain=reason != "error")

    def persist(write: Callable[[AsyncSession], Awaitable[None]]) -> None:
        async def run() -> None:
            try:
                async with saves, rt.session_factory() as db:
                    await write(db)
            except Exception:
                log.exception("call turn could not be saved")

        task = asyncio.create_task(run())
        pending.add(task)
        task.add_done_callback(pending.discard)

    # Açılış selamı şimdiden: odaya bağlanırken ve avatar açılırken LLM çalışsın.
    eva_llm.prefetch_opening()
    ctx.add_shutdown_callback(eva_llm.aclose_opening)

    @session.on("user_state_changed")
    def _on_user_state(ev: Any) -> None:
        if ev.old_state == "speaking" and ev.new_state == "listening":
            eva_stt.mark_speech_end()  # VAD: kullanıcı sustu → STT bölümü kesinleştirsin
        elif ev.new_state == "away":
            finish("idle")

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        item = ev.item
        if not isinstance(item, llm.ChatMessage):
            return
        if item.role == "user":
            last_user_metrics.clear()
            last_user_metrics.update(dict(item.metrics))
            text = item.text_content or ""
            persist(lambda db: rt.turns.save_user_turn(db, call_id, item_id=item.id, text=text))
            return
        if item.role != "assistant":
            return
        timings = timings_from(last_user_metrics, dict(item.metrics), avatar=use_avatar)
        persist(
            lambda db: rt.turns.save_reply(
                db,
                call_id,
                item_id=item.id,
                text=item.text_content or "",
                interrupted=item.interrupted,
                timings=timings,
            )
        )

    @session.on("error")
    def _on_error(ev: Any) -> None:
        # Tek bir hatada görüşme KAPATILMAZ: o cevap atlanır, kullanıcı tekrar konuşabilir.
        # Önceden ilk hatada kapatıyorduk; internet bir an kopunca (ElevenLabs "WinError 64")
        # ya da OpenAI bir kez hata verince görüşme "bir anda kapanıyordu" (2026-11-25).
        # LiveKit art arda 3 hatada oturumu kendisi kapatır; sebebi "close" olayında yazılır.
        log.warning(
            "realtime component error",
            extra={
                "source": type(ev.source).__name__,
                "error": _error_kind(ev.error),
                "recoverable": getattr(ev.error, "recoverable", None),
            },
        )

    @session.on("close")
    def _on_close(ev: Any) -> None:
        if ev.error is not None:
            end_reason[0] = "error"

    async def on_shutdown() -> None:
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        async with rt.session_factory() as db:
            await rt.turns.close(db, call_id, end_reason[0])

    ctx.add_shutdown_callback(on_shutdown)

    async def start_avatar() -> RoomAvatarSession | None:
        if not (use_avatar and media.avatar_id):
            return None
        # Avatar bizim odamıza katılır; token'ını biz üretiriz (sağlayıcıya anahtar verilmez).
        # Odaya bağlanmayı beklemeden başlar: oda adı ve kimliği görev bilgisinde zaten var.
        token = mint_avatar_token(
            rt.settings,
            room_name=ctx.job.room.name,
            agent_identity=ctx.local_participant_identity,
        )
        try:
            return await avatar_provider.start_session(
                AvatarSessionRequest(
                    avatar_id=media.avatar_id,
                    room_name=ctx.job.room.name,
                    max_duration_s=call.max_duration_s,
                    idle_timeout_s=call.idle_timeout_s,
                    room=MediaRoom(
                        url=str(rt.settings.livekit_url),
                        token=token,
                        session_id=ctx.job.room.sid or await ctx.room.sid,
                    ),
                    image=media.avatar_image,
                )
            )
        except Exception as exc:
            # Ör. sağlayıcı düştü ya da kota doldu: görüşme kapanmaz, sesli devam eder (§4.2
            # yedek zinciri). Ekran bunu katılımcı özelliğinden öğrenip kullanıcıya söyler.
            log.warning("avatar session could not be started", extra={"error": type(exc).__name__})
            return None

    avatar_task = asyncio.create_task(start_avatar())
    try:
        # Sadece belli bir katılımcıyı dinlemek için önce odaya bağlanmak gerekiyor.
        await ctx.connect()
    except BaseException:
        avatar_task.cancel()
        raise
    clock.mark("connect")
    avatar_session = await avatar_task
    clock.mark("avatar")
    if avatar_session is not None:
        # Ses odanın avatar kanalından gider; oda kapanınca avatar çıkar.
        session.output.replace_audio_tail(room_avatar_output(ctx.room, avatar_session))
        ctx.add_shutdown_callback(avatar_session.close)

    await session.start(
        agent=Agent(instructions=""),
        room=ctx.room,
        room_options=room_io.RoomOptions(
            # Sadece token'ı alan kullanıcının sesi dinlenir; odaya başka biri girse de duyulmaz.
            participant_identity=f"user-{call.user_id}",
            text_input=False,
            close_on_disconnect=True,
            delete_room_on_close=True,
        ),
    )
    clock.mark("session_start")
    log.info("call setup ms: %s", clock.summary())

    async def max_duration_guard() -> None:
        await asyncio.sleep(call.max_duration_s)
        finish("max_duration")

    if use_avatar and avatar_session is None:
        await ctx.room.local_participant.set_attributes({AVATAR_ATTRIBUTE: "unavailable"})

    guard = asyncio.create_task(max_duration_guard())
    ctx.add_shutdown_callback(lambda: _cancel(guard))
    session.generate_reply()  # açılış selamı (önceden üretilmeye başlandı)


def _error_kind(error: Any) -> str:
    """Hatanın türü ve sebep zinciri (ör. "LLMError<APIConnectionError<ProviderError>").
    Yalnızca sınıf adları; mesaj içerik taşıyabileceği için yazılmaz (§2.6)."""
    names = [type(error).__name__]
    inner = getattr(error, "error", None) or error.__cause__
    while inner is not None and len(names) < 5:
        names.append(type(inner).__name__)
        inner = inner.__cause__
    return "<".join(names)


async def _drop_room(ctx: JobContext) -> None:
    """Kurulum başarısız oldu: odayı sil ki tarayıcı bağlantısı kopsun ve boşuna beklemesin."""
    try:
        await ctx.delete_room(ctx.job.room.name)
    except Exception:
        log.warning("room could not be deleted after failed setup")
    ctx.shutdown("setup failed")


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
