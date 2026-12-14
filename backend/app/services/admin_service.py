"""Yönetim paneli sorguları: özet sayılar, kullanıcılar, sohbetler, görüşmeler.

Mesaj içeriği yalnızca ``admin_read_messages`` açıkken okunur (test aşaması) ve her açılan sohbet
denetim kaydına yazılır: kim, kimin sohbetini, ne zaman açtı (içerik yazılmaz)."""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import utcnow
from app.models.call import CallSession
from app.models.conversation import Conversation, Message
from app.models.persona import Persona
from app.models.user import User
from app.schemas.admin_panel import (
    OverviewOut,
    PanelCallOut,
    PanelConversationOut,
    PanelUserOut,
)
from app.services import audit

MESSAGES_LIMIT = 500


async def _count(db: AsyncSession, model: Any, *where: Any) -> int:
    query: Select[Any] = select(func.count()).select_from(model).where(*where)
    return int(await db.scalar(query) or 0)


def _duration_s(call: CallSession) -> int:
    if call.started_at is None:
        return 0
    return max(0, int(((call.ended_at or utcnow()) - call.started_at).total_seconds()))


async def overview(db: AsyncSession) -> OverviewOut:
    day = utcnow() - timedelta(hours=24)
    # Süre Python'da toplanır: SQLite ile Postgres'in tarih farkı fonksiyonları farklı.
    finished = (
        await db.scalars(
            select(CallSession).where(
                CallSession.started_at.is_not(None), CallSession.ended_at.is_not(None)
            )
        )
    ).all()
    is_char = Persona.type == "character"
    is_public = Persona.visibility == "public"
    return OverviewOut(
        users=await _count(db, User, User.is_guest.is_(False)),
        guests=await _count(db, User, User.is_guest.is_(True)),
        active_24h=await _count(db, User, User.last_active_at >= day),
        characters_public=await _count(db, Persona, is_char, is_public),
        characters_private=await _count(
            db, Persona, is_char, ~is_public, Persona.owner_id.is_not(None)
        ),
        conversations=await _count(db, Conversation),
        messages=await _count(db, Message),
        messages_24h=await _count(db, Message, Message.created_at >= day),
        calls=await _count(db, CallSession),
        calls_24h=await _count(db, CallSession, CallSession.created_at >= day),
        call_minutes=sum(map(_duration_s, finished)) // 60,
        call_minutes_24h=sum(_duration_s(c) for c in finished if c.created_at >= day) // 60,
    )


async def users(db: AsyncSession, *, q: str, limit: int, offset: int) -> list[PanelUserOut]:
    message_count = (
        select(func.count())
        .select_from(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == User.id, Message.role == "user")
        .correlate(User)
        .scalar_subquery()
    )
    character_count = (
        select(func.count())
        .select_from(Persona)
        .where(Persona.owner_id == User.id, Persona.type == "character")
        .correlate(User)
        .scalar_subquery()
    )
    query = select(User, message_count, character_count)
    if q:
        # autoescape: kullanıcının yazdığı % ve _ joker sayılmasın.
        query = query.where(
            or_(
                User.display_name.icontains(q, autoescape=True),
                User.email.icontains(q, autoescape=True),
            )
        )
    rows = await db.execute(query.order_by(User.created_at.desc()).limit(limit).offset(offset))
    return [
        PanelUserOut(
            id=u.id,
            display_name=u.display_name,
            email=u.email,
            role=u.role,
            is_guest=u.is_guest,
            created_at=u.created_at,
            last_active_at=u.last_active_at,
            messages=m,
            characters=c,
        )
        for u, m, c in rows.all()
    ]


async def conversations(
    db: AsyncSession, *, user_id: uuid.UUID | None, limit: int, offset: int
) -> list[PanelConversationOut]:
    last = func.max(Message.created_at).label("last")
    query = (
        select(Conversation.id, User.id, User.display_name, Persona.name, Persona.type)
        .add_columns(func.count(Message.id), last)
        .join(User, User.id == Conversation.user_id)
        .join(Persona, Persona.id == Conversation.persona_id)
        .join(Message, Message.conversation_id == Conversation.id)
        .group_by(Conversation.id, User.id, User.display_name, Persona.name, Persona.type)
        .order_by(last.desc())
        .limit(limit)
        .offset(offset)
    )
    if user_id is not None:
        query = query.where(Conversation.user_id == user_id)
    return [
        PanelConversationOut(
            id=row[0],
            user_id=row[1],
            user_name=row[2],
            persona_name=row[3],
            persona_type=row[4],
            messages=row[5],
            last_message_at=row[6],
        )
        for row in (await db.execute(query)).all()
    ]


async def messages(
    db: AsyncSession, admin: User, conversation_id: uuid.UUID
) -> list[Message] | None:
    """Sohbetin son mesajları, eskiden yeniye; sohbet yoksa ``None``."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None:
        return None
    rows = (
        await db.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc())
            .limit(MESSAGES_LIMIT)
        )
    ).all()
    audit.record(
        db,
        action="admin.conversation_read",
        target_type="conversation",
        target_id=conversation_id,
        user_id=conversation.user_id,
        actor_id=admin.id,
    )
    await db.commit()
    return list(reversed(rows))


async def calls(db: AsyncSession, *, limit: int, offset: int) -> list[PanelCallOut]:
    rows = await db.execute(
        select(CallSession, User.display_name, Persona.name)
        .join(User, User.id == CallSession.user_id)
        .join(Conversation, Conversation.id == CallSession.conversation_id)
        .join(Persona, Persona.id == Conversation.persona_id)
        .order_by(CallSession.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return [
        PanelCallOut(
            id=c.id,
            user_name=user_name,
            persona_name=persona_name,
            mode=c.mode,
            status=c.status,
            end_reason=c.end_reason,
            created_at=c.created_at,
            duration_s=_duration_s(c),
        )
        for c, user_name, persona_name in rows.all()
    ]
