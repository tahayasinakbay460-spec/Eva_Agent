"""Yönetim paneli uçları (``admin.<alan adı>``). Admin olmayan için hepsi "yok"tur (404).

Karakter düzenleme burada değil: admin, ``/characters`` uçlarını hazır ve herkese açık
karakterler için de kullanabilir (``character_service.can_edit``)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import rate_limited
from app.core.security import AdminUser
from app.database import get_db
from app.models.announcement import Announcement
from app.models.user import User
from app.schemas.admin_panel import (
    AnnouncementIn,
    AnnouncementOut,
    OverviewOut,
    PanelCallOut,
    PanelConversationOut,
    PanelMessageOut,
    PanelUserOut,
)
from app.schemas.character import CharacterOut
from app.services import admin_service, audit, character_service

router = APIRouter(
    prefix="/admin/panel",
    tags=["admin-panel"],
    dependencies=[Depends(rate_limited("default", "rate_limit_default_per_minute"))],
)

DB = Annotated[AsyncSession, Depends(get_db)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Not found")


@router.get("/overview", response_model=OverviewOut)
async def overview(admin: AdminUser, db: DB) -> OverviewOut:
    return await admin_service.overview(db)


@router.get("/users", response_model=list[PanelUserOut])
async def users(
    admin: AdminUser,
    db: DB,
    q: Annotated[str, Query(max_length=80)] = "",
    limit: Limit = 50,
    offset: Offset = 0,
) -> list[PanelUserOut]:
    return await admin_service.users(db, q=q.strip(), limit=limit, offset=offset)


@router.get("/calls", response_model=list[PanelCallOut])
async def calls(
    admin: AdminUser, db: DB, limit: Limit = 50, offset: Offset = 0
) -> list[PanelCallOut]:
    return await admin_service.calls(db, limit=limit, offset=offset)


@router.get("/characters", response_model=list[CharacterOut])
async def characters(request: Request, admin: AdminUser, db: DB) -> list[CharacterOut]:
    personas = await character_service.list_managed(db)
    return [character_service.to_out(p, admin, request.app.state.settings) for p in personas]


def _message_reader(request: Request, admin: AdminUser) -> User:
    if not request.app.state.settings.admin_read_messages:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "messages_disabled")
    return admin


MessageReader = Annotated[User, Depends(_message_reader)]


@router.get("/conversations", response_model=list[PanelConversationOut])
async def conversations(
    admin: MessageReader,
    db: DB,
    user_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> list[PanelConversationOut]:
    return await admin_service.conversations(db, user_id=user_id, limit=limit, offset=offset)


@router.get("/conversations/{conversation_id}/messages", response_model=list[PanelMessageOut])
async def messages(
    conversation_id: uuid.UUID, admin: MessageReader, db: DB
) -> list[PanelMessageOut]:
    items = await admin_service.messages(db, admin, conversation_id)
    if items is None:
        raise _not_found()
    return [PanelMessageOut.model_validate(m) for m in items]


# --- duyurular --------------------------------------------------------------------


def _audit(db: AsyncSession, action: str, admin: User, item: Announcement) -> None:
    audit.record(
        db,
        action=action,
        target_type="announcement",
        target_id=item.id,
        user_id=None,
        actor_id=admin.id,
    )


async def _announcement(db: AsyncSession, announcement_id: uuid.UUID) -> Announcement:
    item = await db.get(Announcement, announcement_id)
    if item is None:
        raise _not_found()
    return item


@router.get("/announcements", response_model=list[AnnouncementOut])
async def list_announcements(admin: AdminUser, db: DB) -> list[AnnouncementOut]:
    rows = await db.scalars(select(Announcement).order_by(Announcement.created_at.desc()))
    return [AnnouncementOut.model_validate(a) for a in rows.all()]


@router.post("/announcements", response_model=AnnouncementOut, status_code=status.HTTP_201_CREATED)
async def create_announcement(body: AnnouncementIn, admin: AdminUser, db: DB) -> AnnouncementOut:
    item = Announcement(**body.model_dump(), created_by=admin.id)
    db.add(item)
    await db.flush()
    _audit(db, "announcement.created", admin, item)
    await db.commit()
    return AnnouncementOut.model_validate(item)


@router.put("/announcements/{announcement_id}", response_model=AnnouncementOut)
async def update_announcement(
    announcement_id: uuid.UUID, body: AnnouncementIn, admin: AdminUser, db: DB
) -> AnnouncementOut:
    item = await _announcement(db, announcement_id)
    item.title, item.body, item.active = body.title, body.body, body.active
    _audit(db, "announcement.updated", admin, item)
    await db.commit()
    return AnnouncementOut.model_validate(item)


@router.delete("/announcements/{announcement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_announcement(announcement_id: uuid.UUID, admin: AdminUser, db: DB) -> Response:
    item = await _announcement(db, announcement_id)
    _audit(db, "announcement.deleted", admin, item)
    await db.delete(item)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
