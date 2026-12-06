"""Anılar: ekleme, listeleme, düzenleme, silme (CLAUDE.md §6).

Güvenlik kuralı (§6.5): her sorgu hem ``user_id`` hem ``persona_id`` ile yapılır.
Başkasının anısının ID'sini bilsen bile ona ulaşamazsın; sistem "böyle bir anı yok" der.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import utcnow_after
from app.models.memory import Memory, MemoryEmbedding
from app.models.persona import Persona
from app.models.user import User
from app.services import memory_summary, persona_service
from app.worker import queue
from app.worker.jobs import EMBED_MEMORY

# Bir kullanıcının bir persona için tutabileceği en fazla anı sayısı (kötüye kullanıma karşı).
# Ömür boyu yetmeli: 40 yıl x günde ~13 anı (ADR 0015). Eski sınır (5000) 4-5 yılda doluyordu.
MAX_MEMORIES_PER_PERSONA = 200_000
# Kullanıcının kendi eklediği anı, otomatik çıkarılandan biraz daha önemli sayılır:
# madem uğraşıp eklemiş, onun için değerli.
USER_ADDED_IMPORTANCE = 0.7


class MemoryNotFoundError(LookupError):
    pass


class MemoryLimitError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class MemoryInput:
    kind: str
    content: str
    occurred_on: date | None
    people: list[str]
    emotion: str | None
    sensitivity: str


@dataclass(frozen=True, slots=True)
class MemoryPatch:
    """Sadece doldurulan alanlar değişir; ``None`` olan alanlara dokunulmaz."""

    kind: str | None = None
    content: str | None = None
    occurred_on: date | None = None
    clear_occurred_on: bool = False
    people: list[str] | None = None
    emotion: str | None = None
    clear_emotion: bool = False
    sensitivity: str | None = None
    legacy_scope: str | None = None


def _as_utc(value: datetime | None) -> datetime | None:
    """En yeni anının tarihi saat dilimi bilgisi olmadan gelirse (SQLite) UTC kabul et."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def source_for(persona: Persona, user: User) -> str:
    """Elle eklenen anının kaynağı: Miras'ta alıcı "recipient_added" (sahibin anılarından ayrı
    tutulur, §8.4), sahip "owner_legacy"; diğer her yerde "user_added"."""
    if persona.type == "legacy":
        return "owner_legacy" if persona.owner_id == user.id else "recipient_added"
    return "user_added"


def legacy_scope_for(sensitivity: str) -> str:
    # Sahibin kararı (2026-12-06): hassas olanlar dahil bütün anılar Miras'a girer; sahibi isterse
    # tek tek çıkarabilir (PATCH legacy_scope). Hassaslık etiketi yalnızca bilgi olarak kalır.
    del sensitivity
    return "included"


async def resolve_persona(db: AsyncSession, user: User, persona_id: uuid.UUID | None) -> Persona:
    """Persona verilmediyse EVA. Verildiyse kullanıcının görebileceği bir persona olmalı."""
    if persona_id is None:
        return await persona_service.get_default_eva(db)
    return await persona_service.get_persona_for_user(db, user, persona_id)


async def list_memories(
    db: AsyncSession,
    user: User,
    persona: Persona,
    *,
    kind: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Memory]:
    query = select(Memory).where(Memory.user_id == user.id, Memory.persona_id == persona.id)
    if kind is not None:
        query = query.where(Memory.kind == kind)
    query = query.order_by(Memory.created_at.desc(), Memory.id).limit(limit).offset(offset)
    return list((await db.execute(query)).scalars().all())


async def add_memory(
    db: AsyncSession, user: User, persona: Persona, data: MemoryInput, *, source: str
) -> Memory:
    # Tek sorguda: kaç anı var (sınır için) ve en yenisi ne zaman (sıra için).
    count, newest = (
        await db.execute(
            select(func.count(), func.max(Memory.created_at)).where(
                Memory.user_id == user.id, Memory.persona_id == persona.id
            )
        )
    ).one()
    if (count or 0) >= MAX_MEMORIES_PER_PERSONA:
        raise MemoryLimitError()
    memory = Memory(
        # "En yeni üstte" sırası arka arkaya eklenen anılarda da doğru kalsın.
        created_at=utcnow_after(_as_utc(newest)),
        user_id=user.id,
        persona_id=persona.id,
        kind=data.kind,
        content=data.content,
        occurred_on=data.occurred_on,
        people=data.people,
        emotion=data.emotion,
        importance=0.5 if source == "auto" else USER_ADDED_IMPORTANCE,
        source=source,
        sensitivity=data.sensitivity,
        legacy_scope=legacy_scope_for(data.sensitivity),
    )
    db.add(memory)
    await db.flush()
    # Vektöre çevirme işi anıyla AYNI commit'te sıraya girer: biri olup diğeri kaybolamaz.
    await queue.enqueue(db, EMBED_MEMORY, {"memory_id": str(memory.id)})
    await memory_summary.schedule(
        db, user.id, persona.id, [memory_summary.year_of(memory.occurred_on, memory.created_at)]
    )
    await db.commit()
    return memory


async def get_memory(db: AsyncSession, user: User, memory_id: uuid.UUID) -> Memory:
    """Sahiplik kontrolü sorgunun içinde: başkasının anısı "yok" sayılır (IDOR koruması)."""
    result = await db.execute(
        select(Memory).where(Memory.id == memory_id, Memory.user_id == user.id)
    )
    memory = result.scalar_one_or_none()
    if memory is None:
        raise MemoryNotFoundError(str(memory_id))
    return memory


async def update_memory(
    db: AsyncSession, user: User, memory_id: uuid.UUID, patch: MemoryPatch
) -> Memory:
    memory = await get_memory(db, user, memory_id)
    old_year = memory_summary.year_of(memory.occurred_on, memory.created_at)
    if patch.kind is not None:
        memory.kind = patch.kind
    if patch.content is not None:
        memory.content = patch.content
    if patch.clear_occurred_on:
        memory.occurred_on = None
    elif patch.occurred_on is not None:
        memory.occurred_on = patch.occurred_on
    if patch.people is not None:
        memory.people = patch.people
    if patch.clear_emotion:
        memory.emotion = None
    elif patch.emotion is not None:
        memory.emotion = patch.emotion
    if patch.sensitivity is not None:
        memory.sensitivity = patch.sensitivity
        memory.legacy_scope = legacy_scope_for(patch.sensitivity)
    if patch.legacy_scope is not None:
        # Sahibin açık seçimi varsayılanı ezer (hassas bir anıyı bilerek dahil edebilir).
        memory.legacy_scope = patch.legacy_scope
    if patch.content is not None or patch.people is not None:
        # Metin değişti: eski vektör artık yanlış; yenisini üret.
        await queue.enqueue(db, EMBED_MEMORY, {"memory_id": str(memory.id)})
    # Eski metin o yılın özetinde kalmasın: özet hemen silinir, yeniden üretilir. Tarih
    # değiştiyse anı başka bir yıla geçmiştir; o yılın özeti de yenilenir.
    await memory_summary.forget_year(db, memory.user_id, memory.persona_id, old_year)
    new_year = memory_summary.year_of(memory.occurred_on, memory.created_at)
    if new_year != old_year:
        await memory_summary.schedule(db, memory.user_id, memory.persona_id, [new_year])
    await db.commit()
    return memory


async def forget_memory(db: AsyncSession, user: User, memory_id: uuid.UUID) -> None:
    """ "Bunu unut": anıyı gerçekten siler, çöp kutusu yok (§6.4).

    Vektörü de silinir (§6.5: vektörler geri çevrilebilir, metin kadar hassastır).
    Yabancı anahtar zaten siler; burada açıkça da siliyoruz ki kural bir veritabanında
    kapalı kalsa bile vektör geride kalmasın.
    """
    memory = await get_memory(db, user, memory_id)
    year = memory_summary.year_of(memory.occurred_on, memory.created_at)
    persona_id = memory.persona_id
    await db.execute(delete(MemoryEmbedding).where(MemoryEmbedding.memory_id == memory.id))
    await db.execute(delete(Memory).where(Memory.id == memory.id, Memory.user_id == user.id))
    # Türetilmiş özet de unutur: o yılın özeti hemen silinir, kalan anılardan yeniden üretilir.
    await memory_summary.forget_year(db, user.id, persona_id, year)
    await db.commit()
