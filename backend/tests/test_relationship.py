"""İlişki evresi (§5.2): eşikler, yalnızca ileri gitme, işçinin hesaplaması ve prompt'a etkisi."""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
from fastapi import FastAPI
from sqlalchemy import delete, select

from app.database import utcnow
from app.models.conversation import Conversation, Message
from app.models.memory import Memory
from app.models.persona import Persona
from app.models.relationship import Relationship
from app.models.user import User
from app.providers.base import LLMEvent, LLMRequest, StreamEnd, TextDelta
from app.services import relationship_service
from app.services.relationship_service import Stats, stage_for
from app.worker import queue
from app.worker.jobs import EXTRACT_MEMORIES
from app.worker.runner import drain
from tests.conftest import login


def test_every_threshold_must_be_met() -> None:
    assert stage_for(Stats(messages=0, days=0, memories=0)) == "introduction"
    assert stage_for(Stats(messages=30, days=2, memories=3)) == "acquaintance"
    # Bir gecede çok mesaj yazmak yakın arkadaş yapmaz: gün sayısı da gerekir.
    assert stage_for(Stats(messages=5000, days=1, memories=100)) == "introduction"
    assert stage_for(Stats(messages=250, days=12, memories=20)) == "close"
    assert stage_for(Stats(messages=700, days=40, memories=50)) == "best_friend"


async def _ids(app: FastAPI, handle: str) -> tuple[uuid.UUID, uuid.UUID]:
    async with app.state.session_factory() as db:
        user = (await db.execute(select(User).where(User.handle == handle))).scalar_one()
        eva = (await db.execute(select(Persona.id).where(Persona.slug == "eva"))).scalar_one()
        return user.id, eva


async def _history(
    app: FastAPI,
    user_id: uuid.UUID,
    persona_id: uuid.UUID,
    *,
    days: int,
    per_day: int,
    memories: int,
) -> uuid.UUID:
    """Belirli sayıda güne yayılmış sohbet ve anılar."""
    async with app.state.session_factory() as db:
        conversation = Conversation(user_id=user_id, persona_id=persona_id)
        db.add(conversation)
        await db.flush()
        start = utcnow() - timedelta(days=days + 1)
        for day in range(days):
            for i in range(per_day):
                db.add(
                    Message(
                        conversation_id=conversation.id,
                        role="user",
                        content=f"mesaj {day}-{i}",
                        created_at=start + timedelta(days=day, minutes=i),
                    )
                )
        for i in range(memories):
            db.add(
                Memory(
                    user_id=user_id,
                    persona_id=persona_id,
                    kind="fact",
                    content=f"anı {i}",
                    source="user_added",
                )
            )
        await db.commit()
        return conversation.id


async def test_worker_moves_the_stage_forward_only(app: FastAPI, client: httpx.AsyncClient) -> None:
    await login(client, "taha")
    user_id, eva = await _ids(app, "taha")
    conversation_id = await _history(app, user_id, eva, days=3, per_day=12, memories=4)

    async with app.state.session_factory() as db:
        await queue.enqueue(db, EXTRACT_MEMORIES, {"conversation_id": str(conversation_id)})
        await db.commit()
    await drain(app.state.worker_context)
    async with app.state.session_factory() as db:
        assert await relationship_service.stage_of(db, user_id, eva) == "acquaintance"
        # Veriler azalsa bile (ör. anılar silindi) evre geri gitmez.
        row = await db.get(Relationship, (user_id, eva))
        assert row is not None
        await db.execute(delete(Memory))
        await db.commit()
        assert await relationship_service.recompute(db, user_id, eva) == "acquaintance"


class _Recording:
    name = "recording"

    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.requests.append(request)
        yield TextDelta("ok")
        yield StreamEnd(stop_reason="end_turn")


async def test_chat_prompt_uses_the_stage(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await login(client, "taha")
    user_id, eva = await _ids(app, "taha")
    provider = _Recording()
    app.state.registry.register_llm("mock", provider)
    cid = (await client.post("/chat/conversations", json={}, headers=headers)).json()["id"]

    async def send(text: str, key: str) -> str:
        r = await client.post(
            f"/chat/conversations/{cid}/messages",
            json={"content": text, "idempotency_key": key},
            headers=headers,
        )
        assert r.status_code == 200
        return "\n".join(b.text for b in provider.requests[-1].system)

    assert "Stage: just met" in await send("selam", "stage-0001")
    async with app.state.session_factory() as db:
        db.add(Relationship(user_id=user_id, persona_id=eva, stage="close"))
        await db.commit()
    assert "Stage: close friend" in await send("yine ben", "stage-0002")


async def test_stage_is_per_user(app: FastAPI, client: httpx.AsyncClient) -> None:
    await login(client, "taha")
    await login(client, "ayse")
    taha, eva = await _ids(app, "taha")
    ayse, _ = await _ids(app, "ayse")
    async with app.state.session_factory() as db:
        db.add(Relationship(user_id=taha, persona_id=eva, stage="best_friend"))
        await db.commit()
        assert await relationship_service.stage_of(db, ayse, eva) == "introduction"


async def test_relationship_endpoint_shows_progress(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await login(client, "taha")
    user_id, eva = await _ids(app, "taha")
    await _history(app, user_id, eva, days=1, per_day=5, memories=1)
    r = await client.get(f"/personas/{eva}/relationship", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["stage"] == "introduction"
    assert body["counts"] == {"messages": 5, "days": 1, "memories": 1}
    assert body["next_stage"] == "acquaintance"
    assert body["next_needs"] == {"messages": 30, "days": 2, "memories": 3}


async def test_relationship_of_a_hidden_persona_is_404(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await login(client, "taha")
    assert (
        await client.get(f"/personas/{uuid.uuid4()}/relationship", headers=headers)
    ).status_code == 404
