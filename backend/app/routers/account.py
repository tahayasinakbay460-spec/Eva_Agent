"""Hesap: silme ve veri dışa aktarma (§6.4). İkisi de adım-yukarı doğrulama ister (§11.2)."""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import rate_limited
from app.core.security import SteppedUpUser
from app.database import get_db
from app.schemas.account import AccountDeleteRequest
from app.services import account_service

router = APIRouter(prefix="/account", tags=["account"])

DB = Annotated[AsyncSession, Depends(get_db)]
account_limit = Depends(rate_limited("account", "rate_limit_account_per_minute"))


@router.post("/delete", status_code=status.HTTP_202_ACCEPTED, dependencies=[account_limit])
async def delete_account(body: AccountDeleteRequest, user: SteppedUpUser, db: DB) -> None:
    """Hesabı hemen kilitler ve dosyaları okunamaz yapar; kalan silme arka planda biter."""
    await account_service.request_deletion(db, user)


@router.get(
    "/export",
    dependencies=[account_limit],
    responses={200: {"content": {"application/json": {}}}},
)
async def export_account(user: SteppedUpUser, db: DB) -> Response:
    """Kullanıcının kendi verisi, indirilecek bir JSON dosyası olarak."""
    data: dict[str, Any] = await account_service.export(db, user)
    return Response(
        content=json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="eva-verilerim.json"',
            "Cache-Control": "no-store",
        },
    )
