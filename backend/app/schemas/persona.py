import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict


class PersonaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    name: str
    slug: str | None


Stage = Literal["introduction", "acquaintance", "close", "best_friend"]


class RelationshipCounts(BaseModel):
    messages: int
    days: int
    memories: int


class RelationshipOut(BaseModel):
    """Kullanıcı ile personanın ilişki evresi (§5.2) ve bir sonraki evreye ne kaldığı."""

    stage: Stage
    counts: RelationshipCounts
    next_stage: Stage | None
    # Bir sonraki evrenin eşikleri; en son evredeyse yok.
    next_needs: RelationshipCounts | None
