"""Yönetim paneli: yetki, özet, kullanıcılar, mesajlar, duyurular ve karakter yönetimi."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.main import production_problems, seed_defaults
from app.models.biometric import AuditLog
from app.models.conversation import Conversation, Message
from app.models.persona import Persona
from app.models.user import User
from tests.conftest import build_app, login, make_settings
from tests.test_biometrics import _make_admin
from tests.test_characters import CHARACTER, _jpeg_with_exif, _wav

PANEL = "/admin/panel"


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[FastAPI]:
    application = await build_app(make_settings(tmp_path, admin_read_messages=True))
    yield application
    await application.state.engine.dispose()


async def _admin(client: httpx.AsyncClient, app: FastAPI) -> dict[str, str]:
    headers = await login(client, "patron")
    await _make_admin(app, "patron")
    return headers


async def _chat(app: FastAPI, name: str, text: str) -> str:
    async with app.state.session_factory() as db:
        user = (await db.scalars(select(User).where(User.display_name == name))).one()
        eva = (await db.scalars(select(Persona).where(Persona.type == "eva"))).one()
        conversation = Conversation(user_id=user.id, persona_id=eva.id)
        db.add(conversation)
        await db.flush()
        db.add(Message(conversation_id=conversation.id, role="user", content=text))
        await db.commit()
        return str(conversation.id)


async def _builtin(client: httpx.AsyncClient, admin: dict[str, str]) -> dict[str, Any]:
    items = (await client.get(f"{PANEL}/characters", headers=admin)).json()
    return next(c for c in items if c["builtin"] and c["name"] == "Keloğlan")


async def test_panel_is_invisible_to_normal_users(app: FastAPI, client: httpx.AsyncClient) -> None:
    ayse = await login(client, "ayse")
    cid = await _chat(app, "Ayse", "gizli")
    aid = uuid.uuid4()
    body = {"title": "a", "body": "b"}
    calls: list[tuple[str, str, dict[str, str] | None]] = [
        ("GET", "/overview", None),
        ("GET", "/users", None),
        ("GET", "/calls", None),
        ("GET", "/characters", None),
        ("GET", "/conversations", None),
        ("GET", f"/conversations/{cid}/messages", None),
        ("GET", "/announcements", None),
        ("POST", "/announcements", body),
        ("PUT", f"/announcements/{aid}", body),
        ("DELETE", f"/announcements/{aid}", None),
    ]
    for method, path, payload in calls:
        r = await client.request(method, PANEL + path, headers=ayse, json=payload)
        assert r.status_code == 404, path
    client.cookies.clear()  # oturum çerezi de yok: hiç giriş yapılmamış
    for method, path, payload in calls:
        r = await client.request(method, PANEL + path, json=payload)
        assert r.status_code == 401, path


async def test_overview_and_users(app: FastAPI, client: httpx.AsyncClient) -> None:
    admin = await _admin(client, app)
    await login(client, "ayse")
    await _chat(app, "Ayse", "selam")
    o = (await client.get(f"{PANEL}/overview", headers=admin)).json()
    assert o["users"] == 2 and o["messages"] == 1 and o["messages_24h"] == 1
    found = (await client.get(f"{PANEL}/users?q=ays", headers=admin)).json()
    assert [(u["display_name"], u["messages"]) for u in found] == [("Ayse", 1)]
    assert (await client.get(f"{PANEL}/users?q=%25", headers=admin)).json() == []
    assert (await client.get(f"{PANEL}/calls", headers=admin)).json() == []


async def test_reading_messages_is_audited(app: FastAPI, client: httpx.AsyncClient) -> None:
    admin = await _admin(client, app)
    await login(client, "ayse")
    cid = await _chat(app, "Ayse", "merhaba EVA")
    items = (await client.get(f"{PANEL}/conversations", headers=admin)).json()
    assert items[0]["id"] == cid and items[0]["user_name"] == "Ayse"
    r = await client.get(f"{PANEL}/conversations/{cid}/messages", headers=admin)
    assert [m["content"] for m in r.json()] == ["merhaba EVA"]
    async with app.state.session_factory() as db:
        log = (
            await db.scalars(select(AuditLog).where(AuditLog.action == "admin.conversation_read"))
        ).one()
        assert str(log.target_id) == cid and "merhaba" not in str(log.meta)
    r = await client.get(f"{PANEL}/conversations/{uuid.uuid4()}/messages", headers=admin)
    assert r.status_code == 404


async def test_messages_are_closed_unless_enabled(tmp_path: Path) -> None:
    app = await build_app(make_settings(tmp_path))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        admin = await _admin(client, app)
        cid = await _chat(app, "Patron", "x")
        for path in ("/conversations", f"/conversations/{cid}/messages"):
            assert (await client.get(PANEL + path, headers=admin)).status_code == 403
        r = (await client.get("/announcements", headers=admin)).json()
        assert r == {"items": [], "messages_visible_to_team": False}
    await app.state.engine.dispose()


def test_production_refuses_message_reading(tmp_path: Path) -> None:
    from app.main import create_app

    app = create_app(make_settings(tmp_path, admin_read_messages=True))
    problems = production_problems(app.state.settings, app.state.registry)
    assert "EVA_ADMIN_READ_MESSAGES must be off" in problems


async def test_announcements(app: FastAPI, client: httpx.AsyncClient) -> None:
    admin = await _admin(client, app)
    ayse = await login(client, "ayse")
    body = {"title": "Bakım", "body": "Bu gece kapalıyız."}
    r = await client.post(f"{PANEL}/announcements", headers=admin, json=body)
    assert r.status_code == 201
    aid = r.json()["id"]
    seen = (await client.get("/announcements", headers=ayse)).json()
    assert [a["title"] for a in seen["items"]] == ["Bakım"]
    assert seen["messages_visible_to_team"] is True
    r = await client.put(
        f"{PANEL}/announcements/{aid}", headers=admin, json={**body, "active": False}
    )
    assert r.json()["active"] is False
    assert (await client.get("/announcements", headers=ayse)).json()["items"] == []
    r = await client.delete(f"{PANEL}/announcements/{aid}", headers=admin)
    assert r.status_code == 204
    client.cookies.clear()
    assert (await client.get("/announcements")).status_code == 401


async def test_admin_edits_builtin_and_the_edit_survives_restart(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    admin = await _admin(client, app)
    ayse = await login(client, "ayse")
    c = await _builtin(client, admin)
    body = {**CHARACTER, "name": "Keloğlan", "visibility": "public"}
    url = f"/characters/{c['id']}"
    assert (await client.put(url, headers=ayse, json=body)).status_code == 404
    r = await client.put(url, headers=admin, json=body)
    assert r.status_code == 200, r.text
    await seed_defaults(app)
    after = (await client.get(url, headers=ayse)).json()
    assert after["personality"] == CHARACTER["personality"] and after["builtin"] is True
    async with app.state.session_factory() as db:
        persona = await db.get(Persona, uuid.UUID(c["id"]))
        assert persona is not None
        assert persona.definition["canon_memories"], "canon is kept"
        assert persona.definition["source"] == "system"


async def test_deleting_a_builtin_hides_it_and_it_can_come_back(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    admin = await _admin(client, app)
    ayse = await login(client, "ayse")
    url = f"/characters/{(await _builtin(client, admin))['id']}"
    assert (await client.delete(url, headers=ayse)).status_code == 404
    assert (await client.delete(url, headers=admin)).status_code == 204
    await seed_defaults(app)
    assert (await client.get(url, headers=ayse)).status_code == 404
    names = [p["name"] for p in (await client.get("/personas", headers=ayse)).json()]
    assert "Keloğlan" not in names and "EVA" in names
    body = {**CHARACTER, "name": "Keloğlan", "visibility": "public"}
    assert (await client.put(url, headers=admin, json=body)).status_code == 200
    assert (await client.get(url, headers=ayse)).status_code == 200


async def test_admin_sets_face_and_voice_of_builtin_and_eva(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    admin = await _admin(client, app)
    ayse = await login(client, "ayse")
    eva = (await client.get(f"{PANEL}/characters", headers=admin)).json()[0]
    assert eva["name"] == "EVA"
    builtin = await _builtin(client, admin)
    assert (await client.get("/media/avatars/persona/image", headers=ayse)).status_code == 404
    for cid in (eva["id"], builtin["id"]):
        for kind, media_type, data in (
            ("voice", "audio/wav", _wav()),
            ("face", "image/jpeg", _jpeg_with_exif()),
        ):
            url = f"/characters/{cid}/{kind}?rights_confirmed=true"
            r = await client.put(url, headers={**ayse, "Content-Type": media_type}, content=data)
            assert r.status_code == 404
            r = await client.put(url, headers={**admin, "Content-Type": media_type}, content=data)
            assert r.status_code == 200 and r.json()[f"has_{kind}"] is True, r.text
    # Hazır karakterin yüzünü herkes görebilir (yükleyen adminin anahtarıyla çözülür).
    face = await client.get(f"/characters/{builtin['id']}/face", headers=ayse)
    assert face.status_code == 200 and face.content[:4] == b"\x89PNG"
    home = await client.get("/media/avatars/persona/image", headers=ayse)
    assert home.status_code == 200 and home.content[:4] == b"\x89PNG"
    # EVA'nın tanımı panelden değişmez, yalnızca sesi ve yüzü.
    r = await client.put(f"/characters/{eva['id']}", headers=admin, json=CHARACTER)
    assert r.status_code == 404


async def test_admin_cannot_touch_private_characters(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    admin = await _admin(client, app)
    ayse = await login(client, "ayse")
    body = {**CHARACTER, "visibility": "private"}
    cid = (await client.post("/characters", headers=ayse, json=body)).json()["id"]
    assert (await client.put(f"/characters/{cid}", headers=admin, json=body)).status_code == 404
    assert (await client.delete(f"/characters/{cid}", headers=admin)).status_code == 404
    listed = (await client.get(f"{PANEL}/characters", headers=admin)).json()
    assert cid not in [c["id"] for c in listed]
