"""Hesap silme ve veri dışa aktarma; docs/threat-model.md §8'deki her tehdit burada denenir."""

import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import select, update

from app.database import utcnow
from app.models.biometric import AuditLog, ProviderAsset
from app.models.job import Job
from app.models.memory import Memory
from app.models.persona import Persona
from app.models.storage import UserDataKey
from app.models.user import User
from app.providers.base import ProviderError
from app.worker.jobs import ACCOUNT_DELETE
from app.worker.runner import drain
from tests.conftest import login
from tests.test_biometrics import (
    _admin,
    _approve,
    _make_admin,
    _ready,
    _stored_files,
    _user,
    _voices,
)
from tests.test_characters import _create, _upload_face

DELETE = {"confirm": True}


async def _user_id(client: httpx.AsyncClient, headers: dict[str, str]) -> uuid.UUID:
    return uuid.UUID((await client.get("/auth/me", headers=headers)).json()["id"])


async def _with_voice_clone(client: httpx.AsyncClient, app: FastAPI, handle: str) -> dict[str, str]:
    """Onaylanmış, sağlayıcıda klonu oluşturulmuş bir ses kaydı olan kullanıcı."""
    headers = await _user(client, app, handle)
    enrollment = await _ready(client, headers)
    await _approve(client, await _admin(client, app), enrollment["id"])
    await drain(app.state.worker_context)
    assert len(_voices(app).assets) == 1
    return headers


async def test_delete_and_export_need_step_up(client: httpx.AsyncClient) -> None:
    assert (await client.post("/account/delete", json=DELETE)).status_code == 401
    assert (await client.get("/account/export")).status_code == 401
    headers = await login(client, "taha")  # girişli ama adım-yukarı yok
    r = await client.post("/account/delete", headers=headers, json=DELETE)
    assert r.status_code == 403, r.text
    assert (await client.get("/account/export", headers=headers)).status_code == 403
    assert (await client.get("/auth/me", headers=headers)).status_code == 200


async def test_delete_requires_explicit_confirmation(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    headers = await _user(client, app, "taha")
    for body in ({}, {"confirm": False}, {"confirm": "yes"}):
        assert (await client.post("/account/delete", headers=headers, json=body)).status_code == 422
    assert (await client.get("/auth/me", headers=headers)).status_code == 200


async def test_delete_locks_the_account_at_once(client: httpx.AsyncClient, app: FastAPI) -> None:
    headers = await _user(client, app, "taha")
    old_id = await _user_id(client, headers)
    r = await client.post("/account/delete", headers=headers, json=DELETE)
    assert r.status_code == 202, r.text
    # İş henüz çalışmadı ama oturum ölü ve kullanıcı adıyla da eski hesaba girilemez.
    assert (await client.get("/auth/me", headers=headers)).status_code == 401
    again = await login(client, "taha")
    assert await _user_id(client, again) != old_id
    async with app.state.session_factory() as db:
        user = await db.get(User, old_id)
        assert user is not None
        assert user.email is None and user.password_hash is None


async def test_delete_crypto_shreds_files_immediately(
    client: httpx.AsyncClient, app: FastAPI, tmp_path: Path
) -> None:
    headers = await _user(client, app, "taha")
    user_id = await _user_id(client, headers)
    await _ready(client, headers)
    assert _stored_files(tmp_path)
    await client.post("/account/delete", headers=headers, json=DELETE)
    async with app.state.session_factory() as db:
        assert await db.get(UserDataKey, user_id) is None, "data key destroyed in the request"
    await drain(app.state.worker_context)
    assert _stored_files(tmp_path) == [], "and the files themselves are gone after the job"


async def test_delete_job_removes_provider_clones_then_user(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    headers = await _with_voice_clone(client, app, "taha")
    user_id = await _user_id(client, headers)
    async with app.state.session_factory() as db:
        db.add(
            Memory(
                user_id=user_id,
                persona_id=await _eva_id(app),
                kind="fact",
                content="x",
                source="user_added",
            )
        )
        await db.commit()

    await client.post("/account/delete", headers=headers, json=DELETE)
    await drain(app.state.worker_context)

    assert _voices(app).assets == {}, "clone deleted at the provider"
    async with app.state.session_factory() as db:
        assert await db.get(User, user_id) is None
        memories = (await db.execute(select(Memory).where(Memory.user_id == user_id))).all()
        assert memories == []


async def test_delete_job_retries_when_provider_fails(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    headers = await _with_voice_clone(client, app, "taha")
    user_id = await _user_id(client, headers)
    voices = _voices(app)
    real_delete = voices.delete_voice

    async def down(asset_id: str) -> None:
        raise ProviderError("provider down", retryable=True)

    voices.delete_voice = down  # type: ignore[method-assign]
    await client.post("/account/delete", headers=headers, json=DELETE)
    await drain(app.state.worker_context)
    async with app.state.session_factory() as db:
        assert await db.get(User, user_id) is not None, "user kept until the clone is gone"
        asset = (await db.execute(select(ProviderAsset))).scalar_one()
        assert asset.status != "deleted"
        # Bekleme süresini atla: iş tekrar denensin.
        await db.execute(update(Job).where(Job.kind == ACCOUNT_DELETE).values(run_at=utcnow()))
        await db.commit()

    voices.delete_voice = real_delete  # type: ignore[method-assign]
    await drain(app.state.worker_context)
    assert voices.assets == {}
    async with app.state.session_factory() as db:
        assert await db.get(User, user_id) is None


async def test_delete_removes_legacy_and_characters_at_once(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    owner = await _user(client, app, "taha")
    await _make_admin(app, "taha")  # herkese açık karakteri yalnızca admin yapabilir
    character_id = await _create(client, owner, visibility="public")
    assert (await _upload_face(client, owner, character_id)).status_code == 200
    other = await login(client, "ayse")
    assert (await client.get(f"/characters/{character_id}", headers=other)).status_code == 200

    await client.post("/account/delete", headers=owner, json=DELETE)
    # İş çalışmadan: başkaları karakteri artık göremez.
    assert (await client.get(f"/characters/{character_id}", headers=other)).status_code == 404
    async with app.state.session_factory() as db:
        assert await db.get(Persona, uuid.UUID(character_id)) is None


async def test_export_contains_only_my_data(client: httpx.AsyncClient, app: FastAPI) -> None:
    me = await _user(client, app, "taha")
    other = await _user(client, app, "ayse")
    for headers, text in ((me, "Kahveyi sütsüz içerim."), (other, "Ayşe'nin sırrı")):
        r = await client.post("/memories", headers=headers, json={"kind": "fact", "content": text})
        assert r.status_code == 201, r.text
    await drain(app.state.worker_context)  # yıl özetleri üretilsin
    await _create(client, me, name="Benim Karakterim")
    await _ready(client, me)

    r = await client.get("/account/export", headers=me)
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["profile"]["display_name"]
    assert [m["content"] for m in data["memories"]] == ["Kahveyi sütsüz içerim."]
    assert len(data["life_summaries"]) == 1, "yalnızca benim yıl özetim"
    assert [c["name"] for c in data["characters"]] == ["Benim Karakterim"]
    assert data["voice_and_face"][0]["kind"] == "voice"
    text = r.text
    assert "Ayşe'nin sırrı" not in text
    assert "Core rules" not in text, "no system prompt"
    assert "blob_key" not in text and "asset_id" not in text, "no raw biometric references"


async def test_delete_is_audited(client: httpx.AsyncClient, app: FastAPI) -> None:
    headers = await _user(client, app, "taha")
    user_id = await _user_id(client, headers)
    await client.post("/account/delete", headers=headers, json=DELETE)
    await drain(app.state.worker_context)
    async with app.state.session_factory() as db:
        actions = (
            await db.execute(select(AuditLog.action).where(AuditLog.target_id == user_id))
        ).scalars()
        assert set(actions) == {"account.delete_requested", "account.deleted"}


async def _eva_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as db:
        eva_id: uuid.UUID = (
            await db.execute(select(Persona.id).where(Persona.slug == "eva"))
        ).scalar_one()
        return eva_id
