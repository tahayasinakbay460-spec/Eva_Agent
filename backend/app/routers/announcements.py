"""Kullanıcıya gösterilen duyurular (yazma uçları yönetim panelinde)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import rate_limited
from app.core.security import CurrentUser
from app.database import get_db
from app.models.announcement import Announcement
from app.schemas.admin_panel import AnnouncementOut, AnnouncementsOut

router = APIRouter(prefix="/announcements", tags=["announcements"])


@router.get(
    "",
    response_model=AnnouncementsOut,
    dependencies=[Depends(rate_limited("default", "rate_limit_default_per_minute"))],
)
async def active_announcements(
    request: Request, user: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]
) -> AnnouncementsOut:
    rows = await db.scalars(
        select(Announcement)
        .where(Announcement.active.is_(True))
        .order_by(Announcement.created_at.desc())
        .limit(5)
    )
    return AnnouncementsOut(
        items=[AnnouncementOut.model_validate(a) for a in rows.all()],
        messages_visible_to_team=request.app.state.settings.admin_read_messages,
    )
