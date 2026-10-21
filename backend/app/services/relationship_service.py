"""İlişki evresi (CLAUDE.md §5.2): tanışma → tanıdık → yakın → en yakın arkadaş.

Arka plan işçisi, anı çıkarma işinden hemen sonra hesaplar (sıcak yolda değil, §2.7). Ölçütler
kullanıcının o personayla:

- yazdığı mesaj sayısı (sohbetin süresi),
- konuştuğu farklı gün sayısı (ilişkinin zamana yayılması; bir gecede "en yakın" olunmaz),
- paylaştığı anı sayısı (derinlik: kendini ne kadar açtı).

Bir evreye geçmek için üçünün de eşiği aşılmalı. Evre yalnızca ileri gider. Sohbet her turda
tek satırlık birincil anahtar okumasıyla evreyi alır.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, Message
from app.models.memory import Memory
from app.models.relationship import Relationship
from app.persona.types import RelationshipStage

STAGES: tuple[RelationshipStage, ...] = ("introduction", "acquaintance", "close", "best_friend")


@dataclass(frozen=True, slots=True)
class Threshold:
    messages: int
    days: int
    memories: int


# Başlangıç değerleri; gerçek kullanımla ayarlanacak.
THRESHOLDS: dict[RelationshipStage, Threshold] = {
    "acquaintance": Threshold(messages=30, days=2, memories=3),
    "close": Threshold(messages=200, days=10, memories=15),
    "best_friend": Threshold(messages=600, days=30, memories=40),
}


@dataclass(frozen=True, slots=True)
class Stats:
    messages: int
    days: int
    memories: int


def next_stage(stage: RelationshipStage) -> RelationshipStage | None:
    i = STAGES.index(stage)
    return STAGES[i + 1] if i + 1 < len(STAGES) else None


def stage_for(stats: Stats) -> RelationshipStage:
    reached: RelationshipStage = "introduction"
    for stage in STAGES[1:]:
        t = THRESHOLDS[stage]
        if stats.messages >= t.messages and stats.days >= t.days and stats.memories >= t.memories:
            reached = stage
    return reached


async def stage_of(
    db: AsyncSession, user_id: uuid.UUID, persona_id: uuid.UUID
) -> RelationshipStage:
    row = await db.get(Relationship, (user_id, persona_id))
    stage = row.stage if row is not None else "introduction"
    return stage if stage in STAGES else "introduction"


async def stats(db: AsyncSession, user_id: uuid.UUID, persona_id: uuid.UUID) -> Stats:
    mine = (
        Conversation.user_id == user_id,
        Conversation.persona_id == persona_id,
        Message.role == "user",
    )
    joined = select(Message).join(Conversation, Conversation.id == Message.conversation_id)
    messages = await db.scalar(joined.with_only_columns(func.count(Message.id)).where(*mine))
    days = await db.scalar(
        joined.with_only_columns(func.count(func.distinct(func.date(Message.created_at)))).where(
            *mine
        )
    )
    memories = await db.scalar(
        select(func.count(Memory.id)).where(
            Memory.user_id == user_id, Memory.persona_id == persona_id
        )
    )
    return Stats(messages=messages or 0, days=days or 0, memories=memories or 0)


async def recompute(
    db: AsyncSession, user_id: uuid.UUID, persona_id: uuid.UUID
) -> RelationshipStage:
    """Evreyi yeniden hesaplar; yalnızca ileri gider. Tekrar çalıştırılabilir."""
    computed = stage_for(await stats(db, user_id, persona_id))
    row = await db.get(Relationship, (user_id, persona_id))
    if row is None:
        row = Relationship(user_id=user_id, persona_id=persona_id, stage="introduction")
        db.add(row)
    current = row.stage if row.stage in STAGES else "introduction"
    if STAGES.index(computed) > STAGES.index(current):
        row.stage = computed
    await db.commit()
    return row.stage  # type: ignore[return-value]
