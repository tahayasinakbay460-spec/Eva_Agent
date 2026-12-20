"""EVA'nın sesi ve yüzü: /media uçları ve seçimin görüşmeye yansıması."""

import io
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from app.services.voice_service import CallMedia, CallTurns, MediaNotReadyError
from tests.conftest import build_app, login, make_settings
from tests.test_voice import LK


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 12)).save(out, format="PNG")
    return out.getvalue()


CATALOG = """
personas:
  eva: { voice: eva, avatar: eva }
voices:
  eva: { name: EVA, mock: eva-mock }
  sarah: { name: Sarah, mock: sarah-mock }
  hidden: { name: Hidden, other_voice: "x" }
avatars:
  eva: { name: EVA, mock: eva-mock, voice: eva }
  ada: { name: Ada, mock: "file:media/ada.png" }
"""


@pytest.fixture
async def app(tmp_path: Path) -> Any:
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "ada.png").write_bytes(_png())
    config = tmp_path / "media.yaml"
    config.write_text(CATALOG, encoding="utf-8")
    application = await build_app(make_settings(tmp_path, media_config=config, **LK))
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def client(app: FastAPI) -> Any:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _media(app: FastAPI, call_id: str, *, accepts_image: bool = False) -> CallMedia:
    async with app.state.session_factory() as db:
        return await CallTurns(app.state.chat_service).call_media(
            db,
            uuid.UUID(call_id),
            media_config=app.state.settings.media_config,
            tts_provider="mock",
            avatar_provider="mock",
            avatar_accepts_image=accepts_image,
            store=app.state.store,
        )


async def test_media_endpoints_require_login(client: httpx.AsyncClient) -> None:
    assert (await client.get("/media/options")).status_code == 401
    assert (await client.put("/media/preferences", json={})).status_code == 401
    assert (await client.post("/media/voices/eva/preview")).status_code == 401
    assert (await client.get("/media/avatars/ada/image")).status_code == 401


async def test_options_list_what_the_configured_providers_can_use(
    client: httpx.AsyncClient,
) -> None:
    headers = await login(client, "ayse")
    body = (await client.get("/media/options", headers=headers)).json()
    assert [v["key"] for v in body["voices"]] == ["eva", "sarah"], "no mock id -> hidden"
    # Sahte avatar fotoğraftan çalışmaz: yerel görselli yüz listelenmez.
    assert [a["key"] for a in body["avatars"]] == ["eva"]
    # Eşli sesi olan yüz bir "EVA karakteri"dir (ana sayfadaki seçim listesi).
    assert body["avatars"][0]["voice"] == "eva"
    assert body["selected"] == body["defaults"] == {"voice": "eva", "avatar": "eva"}
    assert body["own_voice"] is False and body["own_avatar"] is False


async def test_choice_is_per_user_and_reaches_the_call(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    ayse = await login(client, "ayse")
    r = await client.put("/media/preferences", headers=ayse, json={"voice": "sarah"})
    assert r.status_code == 200 and r.json()["selected"] == {"voice": "sarah", "avatar": "eva"}

    mehmet = await login(client, "mehmet")
    other = (await client.get("/media/options", headers=mehmet)).json()
    assert other["selected"]["voice"] == "eva", "one user's choice never leaks to another"

    r = await client.post("/voice/calls", headers=ayse, json={"mode": "video"})
    assert (r.json()["voice_key"], r.json()["avatar_key"]) == ("sarah", "eva")
    media = await _media(app, r.json()["call_id"])
    assert (media.voice_id, media.avatar_id) == ("sarah-mock", "eva-mock")

    # Görüşme başlarken seçilen ses görüşme boyunca değişmez.
    await client.put("/media/preferences", headers=ayse, json={})
    assert (await _media(app, r.json()["call_id"])).voice_id == "sarah-mock"
    r = await client.post("/voice/calls", headers=ayse, json={})
    assert r.json()["voice_key"] == "eva" and r.json()["avatar_key"] is None, "reset to default"


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        ({"voice": "hidden"}, 422, "unknown_voice"),  # bu sağlayıcıda yok
        ({"avatar": "ada"}, 422, "unknown_avatar"),  # fotoğraf sağlayıcısı değil
        ({"voice": "own"}, 409, "no_active_voice"),
        ({"avatar": "own"}, 409, "no_active_avatar"),
    ],
)
async def test_invalid_choices_are_refused(
    client: httpx.AsyncClient, body: dict[str, str], status: int, detail: str
) -> None:
    headers = await login(client, "ayse")
    r = await client.put("/media/preferences", headers=headers, json=body)
    assert r.status_code == status and r.json() == {"detail": detail}


async def test_bad_keys_and_unknown_personas(client: httpx.AsyncClient) -> None:
    headers = await login(client, "ayse")
    r = await client.put("/media/preferences", headers=headers, json={"voice": "../x"})
    assert r.status_code == 422
    r = await client.get(
        "/media/options", headers=headers, params={"persona_id": str(uuid.uuid4())}
    )
    assert r.status_code == 404
    r = await client.put(
        "/media/preferences", headers=headers, json={"persona_id": str(uuid.uuid4())}
    )
    assert r.status_code == 404


async def test_voice_preview_only_for_catalog_voices(client: httpx.AsyncClient) -> None:
    headers = await login(client, "ayse")
    r = await client.post("/media/voices/sarah/preview", headers=headers)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"
    for key in ("hidden", "own", "nope"):
        r = await client.post(f"/media/voices/{key}/preview", headers=headers)
        assert r.status_code == 404, key


async def test_voice_preview_says_when_the_voice_server_is_off(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.providers.base import ProviderError
    from app.services import media_service

    async def off(*_: Any) -> bytes:
        raise ProviderError("eva_voice connection error", retryable=True)

    headers = await login(client, "ayse")
    monkeypatch.setattr(media_service, "voice_preview", off)
    r = await client.post("/media/voices/sarah/preview", headers=headers)
    assert r.status_code == 503 and r.json() == {"detail": "voice_unavailable"}


async def test_avatar_thumbnail_only_for_local_images(client: httpx.AsyncClient) -> None:
    headers = await login(client, "ayse")
    r = await client.get("/media/avatars/ada/image", headers=headers)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content == _png()
    for key in ("eva", "nope"):
        assert (await client.get(f"/media/avatars/{key}/image", headers=headers)).status_code == 404


async def test_catalog_image_avatar_is_sent_to_photo_providers(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    from app.models.call import CallSession

    headers = await login(client, "ayse")
    r = await client.post("/voice/calls", headers=headers, json={"mode": "video"})
    call_id = r.json()["call_id"]
    async with app.state.session_factory() as db:
        call = await db.get(CallSession, uuid.UUID(call_id))
        assert call is not None
        call.avatar_key = "ada"
        await db.commit()
    media = await _media(app, call_id, accepts_image=True)
    assert media.avatar_image is not None and media.avatar_image.data == _png()
    with pytest.raises(MediaNotReadyError):
        await _media(app, call_id, accepts_image=False)


async def test_browser_may_save_the_choice(client: httpx.AsyncClient) -> None:
    """Web uygulaması seçimi PUT ile kaydeder; CORS ön kontrolü buna izin vermeli."""
    r = await client.options(
        "/media/preferences",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert r.status_code == 200
    assert "PUT" in r.headers["access-control-allow-methods"]


async def test_video_call_is_refused_when_the_face_is_missing_for_the_avatar_provider(
    tmp_path: Path,
) -> None:
    """Seçili yüzün avatar sağlayıcısında karşılığı yoksa görüşme hiç açılmaz; yoksa ajan
    kurulumda düşer ve kullanıcı ekranda boşuna bekler."""
    providers = (Path(__file__).parents[2] / "config" / "providers.yaml").read_text(
        encoding="utf-8"
    )
    old = "avatar:\n  realtime: { provider: mock }"
    assert old in providers
    (tmp_path / "providers.yaml").write_text(
        providers.replace(old, "avatar:\n  realtime: { provider: eva_face }"), encoding="utf-8"
    )
    (tmp_path / "media.yaml").write_text(CATALOG, encoding="utf-8")  # eva'nın eva_face yüzü yok
    application = await build_app(
        make_settings(
            tmp_path,
            providers_config=tmp_path / "providers.yaml",
            media_config=tmp_path / "media.yaml",
            **LK,
        )
    )
    try:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            headers = await login(c, "ayse")
            r = await c.post("/voice/calls", headers=headers, json={"mode": "video"})
            assert r.status_code == 409
            assert r.json() == {"detail": "persona_media_not_configured"}
            # Sesli görüşme yüz istemez.
            r = await c.post("/voice/calls", headers=headers, json={"mode": "voice"})
            assert r.status_code == 201
    finally:
        await application.state.engine.dispose()


async def test_backup_voice_follows_the_choice_and_falls_back(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    """GPU sesi düşerse kullanılacak yedek ses: seçilen ses yedek sağlayıcıda varsa o, yoksa
    personanın varsayılanı; hiçbiri yoksa yedek yok (``None``)."""
    ayse = await login(client, "ayse")
    await client.put("/media/preferences", headers=ayse, json={"voice": "sarah"})
    call_id = uuid.UUID(
        (await client.post("/voice/calls", headers=ayse, json={})).json()["call_id"]
    )
    config = app.state.settings.media_config
    async with app.state.session_factory() as db:
        turns = CallTurns(app.state.chat_service)
        assert await turns.backup_voice_id(db, call_id, media_config=config, provider="mock") == (
            "sarah-mock"
        )
        assert (
            await turns.backup_voice_id(db, call_id, media_config=config, provider="other_voice")
            is None
        )


def test_registry_reports_optional_features(app: FastAPI) -> None:
    assert app.state.registry.has("tts", "realtime")
    assert not app.state.registry.has("tts", "no-such-feature")


def test_paired_voice_is_only_for_avatars(tmp_path: Path) -> None:
    from app.persona.media import load_catalog

    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "personas: {eva: {voice: eva, avatar: eva}}\n"
        "voices: {eva: {name: EVA, mock: m, voice: eva}}\n"
        "avatars: {eva: {name: EVA, mock: m}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="only for avatars"):
        load_catalog(bad)


async def test_character_voice_and_face_are_not_choosable_for_eva(tmp_path: Path) -> None:
    """Bir karakterin kendi sesi ve yüzü yalnızca ona aittir: EVA'nın listesinde görünmez,
    EVA için seçilemez; karakterin görüşmesinde ise varsayılan olarak kullanılır."""
    from app.persona.media import load_catalog

    path = tmp_path / "m.yaml"
    path.write_text(
        "personas: {eva: {voice: eva, avatar: eva}, fatih: {voice: fatih, avatar: fatih}}\n"
        "voices: {eva: {name: EVA, mock: a}, fatih: {name: Fatih, mock: b}}\n"
        "avatars: {eva: {name: EVA, mock: a}, fatih: {name: Fatih, mock: b}}\n",
        encoding="utf-8",
    )
    cat = load_catalog(path)
    assert cat.reserved("voice") == {"fatih"} and cat.reserved("avatar") == {"fatih"}
    application = await build_app(make_settings(tmp_path, media_config=path, **LK))
    try:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            headers = await login(c, "ayse")
            body = (await c.get("/media/options", headers=headers)).json()
            assert [v["key"] for v in body["voices"]] == ["eva"]
            assert [a["key"] for a in body["avatars"]] == ["eva"]
            r = await c.put("/media/preferences", headers=headers, json={"voice": "fatih"})
            assert r.status_code == 422 and r.json() == {"detail": "unknown_voice"}
    finally:
        await application.state.engine.dispose()
