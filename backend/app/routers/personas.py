import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ratelimit import rate_limited
from app.core.security import CurrentUser
from app.database import get_db
from app.schemas.persona import PersonaOut, RelationshipCounts, RelationshipOut
from app.services import persona_service, relationship_service

router = APIRouter(
    prefix="/personas",
    tags=["personas"],
    dependencies=[Depends(rate_limited("default", "rate_limit_default_per_minute"))],
)

DB = Annotated[AsyncSession, Depends(get_db)]


@router.get("", response_model=list[PersonaOut])
async def list_personas(user: CurrentUser, db: DB) -> list[PersonaOut]:
    personas = await persona_service.list_personas_for_user(db, user)
    return [PersonaOut.model_validate(p) for p in personas]


@router.get("/{persona_id}/relationship", response_model=RelationshipOut)
async def relationship(persona_id: uuid.UUID, user: CurrentUser, db: DB) -> RelationshipOut:
    """Bu personayla arkadaşlığın nerede olduğu. Yalnızca görebildiği personalar için."""
    try:
        persona = await persona_service.get_persona_for_user(db, user, persona_id)
    except persona_service.PersonaNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found") from exc
    stage = await relationship_service.stage_of(db, user.id, persona.id)
    counts = await relationship_service.stats(db, user.id, persona.id)
    following = relationship_service.next_stage(stage)
    needs = relationship_service.THRESHOLDS[following] if following else None
    return RelationshipOut(
        stage=stage,
        counts=RelationshipCounts(
            messages=counts.messages, days=counts.days, memories=counts.memories
        ),
        next_stage=following,
        next_needs=(
            RelationshipCounts(messages=needs.messages, days=needs.days, memories=needs.memories)
            if needs
            else None
        ),
    )
