"""Rızalı ses/yüz kaydı (Faz 3); docs/threat-model.md §5'teki her tehdit burada denenir.

Faz 3 çıkış şartı: "rıza doğrulaması, iptal ve sağlayıcıdan silme test edildi".
"""

import hashlib
import io
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select

from app.core.security import hash_token
from app.database import utcnow
from app.models.biometric import (
    AppendOnlyError,
    AuditLog,
    BiometricEnrollment,
    ConsentRecord,
    EnrollmentSample,
    ProviderAsset,
)
from app.models.session import AuthSession
from app.models.user import User
from app.providers.base import ProviderError
from app.providers.mock import MockVoiceEnrollmentProvider
from app.services import biometric_service, consent_texts
from app.worker.runner import drain
from tests.conftest import login, make_settings

WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 2048
OGG = b"OggS" + b"\x00" * 2048
VERSION = consent_texts.VERSION


# --- yardımcılar ------------------------------------------------------------------


async def _step_up(app: FastAPI, headers: dict[str, str]) -> None:
    """Testlerde adım-yukarı doğrulamanın kendisi değil sonucu lazım (akışlar
    test_step_up.py'de ayrıca deneniyor): oturuma damgayı doğrudan basarız."""
    token = headers["Authorization"].split(" ", 1)[1]
    async with app.state.session_factory() as db:
        session = (
            await db.execute(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
        ).scalar_one()
        session.step_up_at = utcnow()
        await db.commit()


async def _user(client: httpx.AsyncClient, app: FastAPI, handle: str) -> dict[str, str]:
    headers = await login(client, handle)
    await _step_up(app, headers)
    return headers


async def _make_admin(app: FastAPI, handle: str) -> None:
    async with app.state.session_factory() as db:
        user = (await db.execute(select(User).where(User.handle == handle))).scalar_one()
        user.role = "admin"
        await db.commit()


async def _start(
    client: httpx.AsyncClient, headers: dict[str, str], kind: str = "voice"
) -> dict[str, Any]:
    r = await client.post(
        "/biometrics/enrollments",
        headers=headers,
        json={"kind": kind, "consent_text_version": VERSION, "consent_accepted": True},
    )
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def _upload(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    enrollment_id: str,
    data: bytes,
    content_type: str,
    role: str = "sample",
) -> httpx.Response:
    return await client.post(
        f"/biometrics/enrollments/{enrollment_id}/files",
        params={"role": role, "duration_s": 60},
        headers={**headers, "Content-Type": content_type},
        content=data,
    )


async def _ready(
    client: httpx.AsyncClient, headers: dict[str, str], kind: str = "voice"
) -> dict[str, Any]:
    """Örneği ve rıza videosu yüklenmiş, gönderilmiş bir kayıt."""
    enrollment = await _start(client, headers, kind)
    sample_type = "audio/webm" if kind == "voice" else "video/webm"
    assert (await _upload(client, headers, enrollment["id"], WEBM, sample_type)).status_code == 201
    r = await _upload(
        client, headers, enrollment["id"], WEBM + b"consent", "video/webm", "consent_recording"
    )
    assert r.status_code == 201, r.text
    r = await client.post(f"/biometrics/enrollments/{enrollment['id']}/submit", headers=headers)
    assert r.status_code == 200, r.text
    return enrollment


async def _admin(client: httpx.AsyncClient, app: FastAPI) -> dict[str, str]:
    headers = await _user(client, app, "reviewer")
    await _make_admin(app, "reviewer")
    return headers


APPROVE = {"adult": True, "same_person": True, "code_matches": True, "consent_is_clear": True}


async def _approve(client: httpx.AsyncClient, admin: dict[str, str], enrollment_id: str) -> None:
    r = await client.post(
        f"/admin/biometrics/enrollments/{enrollment_id}/approve", headers=admin, json=APPROVE
    )
    assert r.status_code == 200, r.text


def _voices(app: FastAPI) -> MockVoiceEnrollmentProvider:
    provider = app.state.registry.voice_enrollment()
    assert isinstance(provider, MockVoiceEnrollmentProvider)
    return provider


async def _status(client: httpx.AsyncClient, headers: dict[str, str], enrollment_id: str) -> str:
    r = await client.get(f"/biometrics/enrollments/{enrollment_id}", headers=headers)
    status: str = r.json()["status"]
    return status


async def _preview(client: httpx.AsyncClient, headers: dict[str, str]) -> httpx.Response:
    return await client.post("/biometrics/voice/preview", headers=headers, json={"sentence": 0})


def _stored_files(tmp_path: Path) -> list[Path]:
    root = tmp_path / "storage"
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


# --- rıza metni ve başlatma ---------------------------------------------------------


async def test_consent_text(client: httpx.AsyncClient, auth_headers: dict[str, str]) -> None:
    r = await client.get("/biometrics/consent-text?kind=voice", headers=auth_headers)
    body = r.json()
    assert body["version"] == VERSION
    assert "geri" in body["summary"], "withdrawal right is stated"
    assert body["reading_passage"]
    face = (await client.get("/biometrics/consent-text?kind=face", headers=auth_headers)).json()
    assert face["reading_passage"] is None


async def test_sensitive_steps_require_step_up(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await login(client)
    body = {"kind": "voice", "consent_text_version": VERSION, "consent_accepted": True}
    r = await client.post("/biometrics/enrollments", headers=headers, json=body)
    assert r.status_code == 403 and r.json() == {"detail": "step_up_required"}

    await _step_up(app, headers)
    enrollment = await _start(client, headers)
    async with app.state.session_factory() as db:
        session = (await db.execute(select(AuthSession))).scalar_one()
        session.step_up_at = None
        await db.commit()
    for action in ("submit", "revoke"):
        r = await client.post(
            f"/biometrics/enrollments/{enrollment['id']}/{action}", headers=headers
        )
        assert r.status_code == 403, action


async def test_consent_must_be_accepted_and_current(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await _user(client, app, "ayse")
    r = await client.post(
        "/biometrics/enrollments",
        headers=headers,
        json={"kind": "voice", "consent_text_version": VERSION, "consent_accepted": False},
    )
    assert r.status_code == 422
    r = await client.post(
        "/biometrics/enrollments",
        headers=headers,
        json={"kind": "voice", "consent_text_version": "2020-01-01", "consent_accepted": True},
    )
    assert r.status_code == 409 and r.json() == {"detail": "consent_text_outdated"}


async def test_each_enrollment_gets_a_fresh_code(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    codes = set()
    for _ in range(3):
        enrollment = await _start(client, headers)
        code = enrollment["challenge_code"]
        assert len(code) == 6 and code.isdigit()
        assert " ".join(code) in enrollment["consent_sentence"], "code is read digit by digit"
        assert "Ayse" in enrollment["consent_sentence"]
        codes.add(code)
        await client.post(f"/biometrics/enrollments/{enrollment['id']}/revoke", headers=headers)
    assert len(codes) == 3


async def test_one_open_enrollment_per_kind(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    await _start(client, headers, "voice")
    r = await client.post(
        "/biometrics/enrollments",
        headers=headers,
        json={"kind": "voice", "consent_text_version": VERSION, "consent_accepted": True},
    )
    assert r.status_code == 409 and r.json() == {"detail": "enrollment_exists"}
    await _start(client, headers, "face")  # yüz ayrı bir amaç: ayrıca başlatılabilir


# --- yükleme -------------------------------------------------------------------------


async def test_upload_rejects_wrong_magic_bytes_and_types(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers))["id"]
    r = await _upload(client, headers, eid, b"<html>evil</html>" * 10, "audio/webm")
    assert r.status_code == 415 and r.json() == {"detail": "media_type_mismatch"}
    r = await _upload(client, headers, eid, OGG, "audio/webm")
    assert r.status_code == 415, "declared webm, actually ogg"
    r = await _upload(client, headers, eid, WEBM, "image/png")
    assert r.status_code == 415 and r.json() == {"detail": "unsupported_media_type"}
    r = await _upload(client, headers, eid, WEBM, "audio/webm", role="consent_recording")
    assert r.status_code == 415, "consent must be a video (face + voice)"
    r = await _upload(client, headers, eid, OGG, "audio/ogg;codecs=opus")
    assert r.status_code == 201, "codec parameters are ignored"


async def test_upload_size_limit(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers))["id"]
    monkeypatch.setitem(biometric_service.SIZE_LIMITS, ("voice", "sample"), 1024)
    r = await _upload(client, headers, eid, WEBM, "audio/webm")
    assert r.status_code == 413


async def test_sample_count_limit(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers))["id"]
    for _ in range(biometric_service.MAX_SAMPLES):
        assert (await _upload(client, headers, eid, WEBM, "audio/webm")).status_code == 201
    r = await _upload(client, headers, eid, WEBM, "audio/webm")
    assert r.status_code == 409 and r.json() == {"detail": "too_many_samples"}


async def test_consent_recording_can_be_retaken(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers))["id"]
    for _ in range(2):
        r = await _upload(client, headers, eid, WEBM, "video/webm", "consent_recording")
        assert r.status_code == 201
    files = (await client.get(f"/biometrics/enrollments/{eid}", headers=headers)).json()["files"]
    assert [f["role"] for f in files] == ["consent_recording"]


async def test_files_are_stored_encrypted(
    app: FastAPI, client: httpx.AsyncClient, tmp_path: Path
) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers))["id"]
    marker = WEBM + b"BENIM-SESIM" * 20
    await _upload(client, headers, eid, marker, "audio/webm")
    (stored,) = _stored_files(tmp_path)
    assert b"BENIM-SESIM" not in stored.read_bytes()
    assert "biometric" in stored.parts


async def test_submit_requires_samples_and_consent_recording(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers))["id"]
    r = await client.post(f"/biometrics/enrollments/{eid}/submit", headers=headers)
    assert r.status_code == 422 and r.json() == {"detail": "samples_missing"}
    await _upload(client, headers, eid, WEBM, "audio/webm")
    r = await client.post(f"/biometrics/enrollments/{eid}/submit", headers=headers)
    assert r.status_code == 422 and r.json() == {"detail": "consent_recording_missing"}


async def test_submit_writes_consent_record(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    enrollment = await _ready(client, headers)
    assert await _status(client, headers, enrollment["id"]) == "pending_review"
    r = await _upload(client, headers, enrollment["id"], WEBM, "audio/webm")
    assert r.status_code == 409, "no more uploads after submitting"

    async with app.state.session_factory() as db:
        (record,) = (await db.execute(select(ConsentRecord))).scalars().all()
        assert record.event == "granted"
        assert record.text_version == VERSION
        assert record.evidence_sha256 == hashlib.sha256(WEBM + b"consent").hexdigest()
        user = (await db.execute(select(User).where(User.handle == "ayse"))).scalar_one()
        assert record.text_sha256 == consent_texts.text_digest(
            "voice", user.locale, name=user.display_name, code=enrollment["challenge_code"]
        )
        actions = {a.action for a in (await db.execute(select(AuditLog))).scalars()}
        assert {"biometric.enrollment_started", "biometric.submitted"} <= actions


async def test_consent_records_are_append_only(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    await _ready(client, headers)
    async with app.state.session_factory() as db:
        record = (await db.execute(select(ConsentRecord))).scalar_one()
        record.event = "approved"
        with pytest.raises(AppendOnlyError):
            await db.commit()
    async with app.state.session_factory() as db:
        record = (await db.execute(select(ConsentRecord))).scalar_one()
        await db.delete(record)
        with pytest.raises(AppendOnlyError):
            await db.commit()
    async with app.state.session_factory() as db:
        log = (await db.execute(select(AuditLog))).scalars().first()
        assert log is not None
        log.action = "nothing"
        with pytest.raises(AppendOnlyError):
            await db.commit()


async def test_users_cannot_touch_each_others_enrollments(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    alice = await _user(client, app, "alice")
    bob = await _user(client, app, "bob")
    enrollment = await _start(client, alice)
    eid = enrollment["id"]
    file_id = (await _upload(client, alice, eid, WEBM, "audio/webm")).json()["id"]

    assert (await client.get(f"/biometrics/enrollments/{eid}", headers=bob)).status_code == 404
    assert (await _upload(client, bob, eid, WEBM, "audio/webm")).status_code == 404
    r = await client.delete(f"/biometrics/enrollments/{eid}/files/{file_id}", headers=bob)
    assert r.status_code == 404
    for action in ("submit", "revoke"):
        r = await client.post(f"/biometrics/enrollments/{eid}/{action}", headers=bob)
        assert r.status_code == 404
    assert (await client.get("/biometrics/enrollments", headers=bob)).json() == []
    assert await _status(client, alice, eid) == "collecting"


# --- inceleme ve klon -----------------------------------------------------------------


async def test_no_clone_without_approval(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    await _ready(client, headers)
    await drain(app.state.worker_context)
    assert _voices(app).assets == {}
    r = await _preview(client, headers)
    assert r.status_code == 409 and r.json() == {"detail": "no_active_voice"}


async def test_admin_endpoints_are_hidden_from_users(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await _user(client, app, "ayse")
    enrollment = await _ready(client, headers)
    assert (await client.get("/admin/biometrics/pending", headers=headers)).status_code == 404
    r = await client.post(
        f"/admin/biometrics/enrollments/{enrollment['id']}/approve", headers=headers, json=APPROVE
    )
    assert r.status_code == 404, "users cannot approve their own clone"


async def test_admin_needs_step_up_for_files_and_decisions(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    admin = await login(client, "reviewer")
    await _make_admin(app, "reviewer")
    pending = (await client.get("/admin/biometrics/pending", headers=admin)).json()
    assert [p["id"] for p in pending] == [enrollment["id"]]
    file_id = pending[0]["files"][0]["id"]
    r = await client.get(
        f"/admin/biometrics/enrollments/{enrollment['id']}/files/{file_id}", headers=admin
    )
    assert r.status_code == 403
    r = await client.post(
        f"/admin/biometrics/enrollments/{enrollment['id']}/approve", headers=admin, json=APPROVE
    )
    assert r.status_code == 403


async def test_admin_sample_access_is_audited(app: FastAPI, client: httpx.AsyncClient) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    admin = await _admin(client, app)
    detail = (
        await client.get(f"/admin/biometrics/enrollments/{enrollment['id']}", headers=admin)
    ).json()
    consent_file = next(f for f in detail["files"] if f["role"] == "consent_recording")
    assert detail["consent_sentence"] == enrollment["consent_sentence"], "reviewer compares it"
    r = await client.get(
        f"/admin/biometrics/enrollments/{enrollment['id']}/files/{consent_file['id']}",
        headers=admin,
    )
    assert r.status_code == 200
    assert r.content == WEBM + b"consent"
    assert r.headers["cache-control"] == "no-store"
    async with app.state.session_factory() as db:
        viewed = (
            await db.execute(select(AuditLog).where(AuditLog.action == "biometric.file_viewed"))
        ).scalar_one()
        assert viewed.meta == {"role": "consent_recording"}


async def test_approval_requires_all_checks(app: FastAPI, client: httpx.AsyncClient) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    admin = await _admin(client, app)
    for missing in APPROVE:
        body = {k: v for k, v in APPROVE.items() if k != missing}
        r = await client.post(
            f"/admin/biometrics/enrollments/{enrollment['id']}/approve", headers=admin, json=body
        )
        assert r.status_code == 422, missing


async def test_approved_enrollment_becomes_active_and_previews(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    admin = await _admin(client, app)
    await _approve(client, admin, enrollment["id"])
    assert await _status(client, user, enrollment["id"]) == "processing"
    await drain(app.state.worker_context)
    assert await _status(client, user, enrollment["id"]) == "active"
    assert list(_voices(app).assets.values()) == [f"eva-{enrollment['id']}"], "no personal data"

    r = await _preview(client, user)
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"
    assert r.headers["cache-control"] == "no-store"
    async with app.state.session_factory() as db:
        events = [r.event for r in (await db.execute(select(ConsentRecord))).scalars()]
        assert events == ["granted", "approved"]


async def test_preview_only_fixed_sentences(app: FastAPI, client: httpx.AsyncClient) -> None:
    """Klon sesle keyfi metin üretilemez (sahte arama dolandırıcılığına karşı)."""
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    await _approve(client, await _admin(client, app), enrollment["id"])
    await drain(app.state.worker_context)
    r = await client.post(
        "/biometrics/voice/preview", headers=user, json={"text": "Annene para gönder"}
    )
    assert r.status_code == 422
    r = await client.post("/biometrics/voice/preview", headers=user, json={"sentence": 9})
    assert r.status_code == 422 and r.json() == {"detail": "unknown_sentence"}
    sentences = (await client.get("/biometrics/voice/preview-sentences", headers=user)).json()
    assert sentences == list(consent_texts.PREVIEW_SENTENCES["tr"])


async def _lost_voice(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, str], str, str, list[str]]:
    """Aktif klonu ses sunucusunda kaybolmuş bir kullanıcı (GPU diski değişti)."""
    from app.providers.base import ProviderError

    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    await _approve(client, await _admin(client, app), enrollment["id"])
    await drain(app.state.worker_context)
    voices = _voices(app)
    old_id = next(iter(voices.assets))
    await voices.delete_voice(old_id)
    spoken: list[str] = []
    tts = app.state.registry.tts("preview")
    original = tts.synthesize

    def check(voice_id: str) -> None:
        if voice_id not in voices.assets:
            raise ProviderError("eva_voice tts failed: 404 (voice_not_found)", retryable=False)
        spoken.append(voice_id)

    async def synthesize(text: Any, request: Any) -> Any:
        check(request.voice_id)
        async for chunk in original(text, request):
            yield chunk

    async def warm_voice(asset_id: str) -> None:
        check(asset_id)

    monkeypatch.setattr(tts, "synthesize", synthesize)
    monkeypatch.setattr(voices, "warm_voice", warm_voice, raising=False)
    return user, enrollment["id"], old_id, spoken


async def test_preview_restores_a_lost_voice_from_our_samples(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, _, old_id, spoken = await _lost_voice(app, client, monkeypatch)
    assert (await _preview(client, user)).status_code == 200
    assert len(spoken) == 1 and spoken[0] != old_id
    # İkinci dinlemede yeniden klonlanmaz.
    assert (await _preview(client, user)).status_code == 200
    assert spoken == [spoken[0]] * 2 and list(_voices(app).assets) == [spoken[0]]


async def test_call_screen_restores_my_own_lost_voice_for_my_character(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.media import MediaPreference
    from app.models.persona import Persona
    from app.routers import voice as voice_router

    _, enrollment_id, old_id, spoken = await _lost_voice(app, client, monkeypatch)
    async with app.state.session_factory() as db:
        row = await db.get(BiometricEnrollment, uuid.UUID(enrollment_id))
        assert row is not None
        user_id = row.user_id
        persona = Persona(type="character", owner_id=user_id, name="Ben", definition={})
        db.add(persona)
        await db.flush()
        db.add(MediaPreference(user_id=user_id, persona_id=persona.id, voice_key="own"))
        await db.commit()
        persona_id = persona.id
    voice_router._warm_voices.clear()
    await voice_router._warm_clone_voice(app, user_id, persona_id)
    assert len(spoken) == 1 and spoken[0] != old_id
    assert spoken[0] in voice_router._warm_done


async def test_lost_voice_is_not_restored_if_consent_is_revoked_meanwhile(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import biometric_service

    user, enrollment_id, old_id, _ = await _lost_voice(app, client, monkeypatch)
    voices = _voices(app)
    original = voices.create_voice

    async def create_then_revoke(samples: Any, *, label: str) -> Any:
        ref = await original(samples, label=label)
        r = await client.post(f"/biometrics/enrollments/{enrollment_id}/revoke", headers=user)
        assert r.status_code == 200
        return ref

    monkeypatch.setattr(voices, "create_voice", create_then_revoke)
    async with app.state.session_factory() as db:
        row = await db.get(BiometricEnrollment, uuid.UUID(enrollment_id))
        assert row is not None
        restored = await biometric_service.restore_voice(
            db, app.state.store, app.state.registry, row.user_id, old_id
        )
    assert restored is None
    assert not voices.assets, "the fresh clone is deleted"


async def test_revoke_stops_use_immediately(app: FastAPI, client: httpx.AsyncClient) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    await _approve(client, await _admin(client, app), enrollment["id"])
    await drain(app.state.worker_context)
    assert (await _preview(client, user)).status_code == 200

    r = await client.post(f"/biometrics/enrollments/{enrollment['id']}/revoke", headers=user)
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    # İşçi henüz çalışmadı; klon sağlayıcıda duruyor ama artık kullanılamaz.
    assert _voices(app).assets
    assert (await _preview(client, user)).status_code == 409


async def test_revoke_deletes_provider_asset_and_files(
    app: FastAPI, client: httpx.AsyncClient, tmp_path: Path
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    await _approve(client, await _admin(client, app), enrollment["id"])
    await drain(app.state.worker_context)
    assert _voices(app).assets and _stored_files(tmp_path)

    await client.post(f"/biometrics/enrollments/{enrollment['id']}/revoke", headers=user)
    await client.post(f"/biometrics/enrollments/{enrollment['id']}/revoke", headers=user)
    await drain(app.state.worker_context)

    assert _voices(app).assets == {}, "clone deleted at the provider"
    assert _stored_files(tmp_path) == [], "raw samples destroyed"
    async with app.state.session_factory() as db:
        (asset,) = (await db.execute(select(ProviderAsset))).scalars().all()
        assert asset.status == "deleted" and asset.deleted_at is not None
        assert (await db.execute(select(EnrollmentSample))).scalars().all() == []
        events = [r.event for r in (await db.execute(select(ConsentRecord))).scalars()]
        assert events == ["granted", "approved", "revoked"], "evidence stays, files go"
        actions = [a.action for a in (await db.execute(select(AuditLog))).scalars()]
        assert actions.count("biometric.revoked") == 1, "second revoke is a no-op"
        assert "biometric.purged" in actions


async def test_rejection_purges_everything(
    app: FastAPI, client: httpx.AsyncClient, tmp_path: Path
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    admin = await _admin(client, app)
    r = await client.post(
        f"/admin/biometrics/enrollments/{enrollment['id']}/reject",
        headers=admin,
        json={"reason": "not_adult"},
    )
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    await drain(app.state.worker_context)
    assert _stored_files(tmp_path) == []
    assert _voices(app).assets == {}
    body = (await client.get(f"/biometrics/enrollments/{enrollment['id']}", headers=user)).json()
    assert body["reject_reason"] == "not_adult"
    # Reddedilen kişi baştan tekrar başvurabilir.
    await _start(client, user)


async def test_revoked_during_clone_creation_is_cleaned_up(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    await _approve(client, await _admin(client, app), enrollment["id"])
    provider = _voices(app)
    original = provider.create_voice

    async def create_then_user_revokes(*args: Any, **kwargs: Any) -> Any:
        ref = await original(*args, **kwargs)
        r = await client.post(f"/biometrics/enrollments/{enrollment['id']}/revoke", headers=user)
        assert r.status_code == 200
        return ref

    monkeypatch.setattr(provider, "create_voice", create_then_user_revokes)
    await drain(app.state.worker_context)
    assert provider.assets == {}, "clone created during revoke was deleted right away"
    assert await _status(client, user, enrollment["id"]) == "revoked"


async def test_permanent_provider_failure_marks_failed_and_purges(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user)
    await _approve(client, await _admin(client, app), enrollment["id"])

    async def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ProviderError("sample rejected", retryable=False)

    monkeypatch.setattr(_voices(app), "create_voice", refuse)
    await drain(app.state.worker_context)
    assert await _status(client, user, enrollment["id"]) == "failed"
    assert _stored_files(tmp_path) == []


async def test_face_enrollment_flow_uses_the_avatar_provider(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    user = await _user(client, app, "ayse")
    enrollment = await _ready(client, user, "face")
    await _approve(client, await _admin(client, app), enrollment["id"])
    await drain(app.state.worker_context)
    assert await _status(client, user, enrollment["id"]) == "active"
    async with app.state.session_factory() as db:
        asset = (await db.execute(select(ProviderAsset))).scalar_one()
        assert asset.kind == "avatar"


# --- ayar kuralları ----------------------------------------------------------------


def _enrollment_of(user_id: uuid.UUID) -> BiometricEnrollment:
    return BiometricEnrollment(
        user_id=user_id, kind="voice", challenge_code="123456", consent_text_version=VERSION
    )


def test_self_approval_forbidden_outside_dev(tmp_path: Path) -> None:
    reviewer = User(id=uuid.uuid4(), handle="admin", display_name="Admin", role="admin")
    prod = make_settings(tmp_path, env="prod")
    with pytest.raises(biometric_service.BiometricError) as info:
        biometric_service._check_reviewer(prod, reviewer, _enrollment_of(reviewer.id))
    assert info.value.code == "self_review_forbidden"
    dev = make_settings(tmp_path, env="dev")
    assert biometric_service._check_reviewer(dev, reviewer, _enrollment_of(reviewer.id)) is True
    assert biometric_service._check_reviewer(prod, reviewer, _enrollment_of(uuid.uuid4())) is False


def test_mock_enrollment_providers_are_unavailable_outside_dev(
    app: FastAPI, tmp_path: Path
) -> None:
    prod = make_settings(tmp_path, env="prod")
    registry = app.state.registry
    assert not biometric_service.provider_available(prod, registry, "voice")
    assert not biometric_service.provider_available(prod, registry, "face")
    assert biometric_service.provider_available(app.state.settings, registry, "voice")


@pytest.mark.parametrize(
    ("data", "container"),
    [
        (WEBM, "webm"),
        (OGG, "ogg"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"),
        (b"\x00\x00\x00\x20ftypisom", "mp4"),
        (b"ID3\x03", "mpeg"),
        (b"\x89PNG\r\n\x1a\n\x00", "png"),
        (b"\xff\xd8\xff\xe0", "jpeg"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "webp"),
        (b"\x89PNG\r\n", None),
    ],
)
def test_sniff_container(data: bytes, container: str | None) -> None:
    assert biometric_service.sniff_container(data) == container


# --- kendi sesinle / yüzünle görüşme (önizleme) ------------------------------------


@pytest.fixture
async def lk_app(tmp_path: Path) -> Any:
    from tests.conftest import build_app
    from tests.test_voice import LK

    application = await build_app(make_settings(tmp_path, **LK))
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def lk_client(lk_app: FastAPI) -> Any:
    transport = httpx.ASGITransport(app=lk_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _media(app: FastAPI, call_id: str, avatar: str | None = None) -> Any:
    from app.services.voice_service import CallTurns

    async with app.state.session_factory() as db:
        return await CallTurns(app.state.chat_service).call_media(
            db,
            uuid.UUID(call_id),
            media_config=app.state.settings.media_config,
            tts_provider="mock",
            avatar_provider=avatar,
        )


async def test_persona_call_uses_the_personas_own_media(
    lk_app: FastAPI, lk_client: httpx.AsyncClient
) -> None:
    headers = await login(lk_client, "ayse")
    r = await lk_client.post("/voice/calls", headers=headers, json={"mode": "video"})
    assert (r.json()["voice_key"], r.json()["avatar_key"]) == ("eva", "eva")
    media = await _media(lk_app, r.json()["call_id"], avatar="mock")
    assert (media.voice_id, media.avatar_id) == ("eva-mock", "eva-mock")


async def test_call_with_my_media_needs_an_active_consented_clone(
    lk_app: FastAPI, lk_client: httpx.AsyncClient
) -> None:
    from app.services.voice_service import CallTurns, MediaNotReadyError

    user = await _user(lk_client, lk_app, "ayse")
    r = await lk_client.put("/media/preferences", headers=user, json={"voice": "own"})
    assert r.status_code == 409 and r.json() == {"detail": "no_active_voice"}

    enrollment = await _ready(lk_client, user)
    await _approve(lk_client, await _admin(lk_client, lk_app), enrollment["id"])
    await drain(lk_app.state.worker_context)

    r = await lk_client.put("/media/preferences", headers=user, json={"voice": "own"})
    assert r.status_code == 200 and r.json()["selected"] == {"voice": "own", "avatar": "eva"}
    r = await lk_client.post("/voice/calls", headers=user, json={})
    assert r.status_code == 201 and r.json()["voice_key"] == "own"
    call_id = r.json()["call_id"]
    media = await _media(lk_app, call_id)
    assert media.voice_id in _voices(lk_app).assets, "EVA speaks with the user's own clone"

    # Kendi sesi + EVA'nın yüzü birlikte kullanılabilir; kendi yüzü kayıt olmadan seçilemez.
    r = await lk_client.post("/voice/calls", headers=user, json={"mode": "video"})
    assert (r.json()["voice_key"], r.json()["avatar_key"]) == ("own", "eva")
    r = await lk_client.put(
        "/media/preferences", headers=user, json={"voice": "own", "avatar": "own"}
    )
    assert r.status_code == 409 and r.json() == {"detail": "no_active_avatar"}

    # Görüşme sürerken rıza geri alınırsa bir sonraki turda görüşme biter.
    await lk_client.post(f"/biometrics/enrollments/{enrollment['id']}/revoke", headers=user)
    turns = CallTurns(lk_app.state.chat_service)
    async with lk_app.state.session_factory() as db:
        assert not await turns.media_still_allowed(db, uuid.UUID(call_id))
    with pytest.raises(MediaNotReadyError):
        await _media(lk_app, call_id)


# --- yüz fotoğrafı (fotoğraftan çalışan avatarlar, ör. eva_face) --------------------


def _photo(fmt: str = "JPEG", size: tuple[int, int] = (300, 400), *, gps: bool = False) -> bytes:
    image = Image.new("RGB", size, (200, 150, 120))
    exif = Image.Exif()
    if gps:
        exif[0x8825] = {2: (41.0, 0.0, 0.0), 4: (29.0, 0.0, 0.0)}  # GPS konum bilgisi
        exif[0x0112] = 6  # telefon: "90 derece döndür"
    out = io.BytesIO()
    image.save(out, format=fmt, exif=exif)
    return out.getvalue()


async def _stored_sample(app: FastAPI, sample_id: str) -> tuple[bytes, EnrollmentSample]:
    async with app.state.session_factory() as db:
        row = await db.get(EnrollmentSample, uuid.UUID(sample_id))
        assert row is not None
        data = await app.state.store.get(db, row.user_id, "biometric", row.blob_key)
        return data, row


async def test_face_photo_is_reencoded_without_metadata(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers, "face"))["id"]
    r = await _upload(client, headers, eid, _photo(gps=True), "image/jpeg")
    assert r.status_code == 201, r.text
    assert r.json()["media_type"] == "image/png"
    data, row = await _stored_sample(app, r.json()["id"])
    assert row.duration_s is None and row.sha256 == hashlib.sha256(data).hexdigest()
    with Image.open(io.BytesIO(data)) as stored:
        assert stored.format == "PNG"
        assert not stored.getexif(), "EXIF / location must be stripped"
        assert stored.size == (400, 300), "phone rotation is applied"


async def test_face_photo_is_downscaled(app: FastAPI, client: httpx.AsyncClient) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers, "face"))["id"]
    r = await _upload(client, headers, eid, _photo("PNG", (3000, 2000)), "image/png")
    assert r.status_code == 201, r.text
    data, _ = await _stored_sample(app, r.json()["id"])
    with Image.open(io.BytesIO(data)) as stored:
        assert max(stored.size) == biometric_service.IMAGE_MAX_SIDE


async def test_face_photo_rejects_fakes_and_oversize(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await _user(client, app, "ayse")
    eid = (await _start(client, headers, "face"))["id"]
    r = await _upload(client, headers, eid, b"\xff\xd8\xff" + b"<script>" * 50, "image/jpeg")
    assert r.status_code == 422 and r.json() == {"detail": "image_unreadable"}
    r = await _upload(client, headers, eid, _photo("PNG"), "image/jpeg")
    assert r.status_code == 415 and r.json() == {"detail": "media_type_mismatch"}
    r = await _upload(client, headers, eid, _photo(), "image/jpeg", role="consent_recording")
    assert r.status_code == 415, "consent must stay a video (live reading of the code)"
    monkeypatch.setattr(biometric_service, "IMAGE_MAX_PIXELS", 100 * 100)
    r = await _upload(client, headers, eid, _photo(), "image/jpeg")
    assert r.status_code == 413 and r.json() == {"detail": "image_too_large"}
    monkeypatch.setattr(biometric_service, "IMAGE_SIZE_LIMIT", 100)
    r = await _upload(client, headers, eid, _photo(), "image/jpeg")
    assert r.status_code == 413 and r.json() == {"detail": "file_too_large"}
    voice = (await _start(client, headers, "voice"))["id"]
    r = await _upload(client, headers, voice, _photo(), "image/jpeg")
    assert r.status_code == 415, "photos are face samples only"


def _photo_face_config(tmp_path: Path) -> Path:
    from app.core.config import Settings

    text = Settings(_env_file=None).providers_config.read_text(encoding="utf-8")
    old = "avatar_enrollment:\n  default: { provider: mock }"
    assert old in text
    path = tmp_path / "providers.yaml"
    text = text.replace(old, "avatar_enrollment:\n  default: { provider: eva_face }")
    old = "avatar:\n  realtime: { provider: mock }"
    assert old in text
    path.write_text(text.replace(old, "avatar:\n  realtime: { provider: eva_face }"), "utf-8")
    return path


@pytest.fixture
async def ls_app(tmp_path: Path) -> Any:
    from tests.conftest import build_app
    from tests.test_voice import LK

    settings = make_settings(tmp_path, providers_config=_photo_face_config(tmp_path), **LK)
    application = await build_app(settings)
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def ls_client(ls_app: FastAPI) -> Any:
    transport = httpx.ASGITransport(app=ls_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _ready_face_photo(
    client: httpx.AsyncClient, headers: dict[str, str], photo: bytes | None
) -> dict[str, Any]:
    enrollment = await _start(client, headers, "face")
    eid = enrollment["id"]
    if photo is None:
        assert (await _upload(client, headers, eid, WEBM, "video/webm")).status_code == 201
    else:
        assert (await _upload(client, headers, eid, photo, "image/jpeg")).status_code == 201
    r = await _upload(client, headers, eid, WEBM + b"consent", "video/webm", "consent_recording")
    assert r.status_code == 201, r.text
    assert (await client.post(f"/biometrics/enrollments/{eid}/submit", headers=headers)).is_success
    return enrollment


async def test_photo_face_enrollment_keeps_the_photo_with_us(
    ls_app: FastAPI, ls_client: httpx.AsyncClient
) -> None:
    from app.services.voice_service import CallTurns, MediaNotReadyError

    user = await _user(ls_client, ls_app, "ayse")
    voice = await _ready(ls_client, user)
    face = await _ready_face_photo(ls_client, user, _photo())
    admin = await _admin(ls_client, ls_app)
    await _approve(ls_client, admin, voice["id"])
    await _approve(ls_client, admin, face["id"])
    await drain(ls_app.state.worker_context)
    assert await _status(ls_client, user, face["id"]) == "active"
    async with ls_app.state.session_factory() as db:
        asset = (
            await db.execute(select(ProviderAsset).where(ProviderAsset.kind == "avatar"))
        ).scalar_one()
    assert asset.provider == "eva_face"

    # Kendi fotoğrafı + katalogdan başka bir ses (sahibin istediği eşleştirme).
    r = await ls_client.put(
        "/media/preferences", headers=user, json={"voice": "sarah", "avatar": "own"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["own_avatar"] and r.json()["own_voice"], "both own options are open"
    r = await ls_client.post("/voice/calls", headers=user, json={"mode": "video"})
    assert r.status_code == 201, r.text
    assert (r.json()["voice_key"], r.json()["avatar_key"]) == ("sarah", "own")
    call_id = uuid.UUID(r.json()["call_id"])

    async def media() -> Any:
        async with ls_app.state.session_factory() as db:
            return await CallTurns(ls_app.state.chat_service).call_media(
                db,
                call_id,
                media_config=ls_app.state.settings.media_config,
                tts_provider="mock",
                avatar_provider="eva_face",
                avatar_accepts_image=True,
                store=ls_app.state.store,
            )

    result = await media()
    assert result.voice_id == "sarah-mock"
    assert result.avatar_image is not None and result.avatar_image.media_type == "image/png"
    with Image.open(io.BytesIO(result.avatar_image.data)) as sent:
        assert sent.size == (300, 400)
    async with ls_app.state.session_factory() as db:
        actions = (await db.execute(select(AuditLog.action))).scalars().all()
    assert "biometric.used" in actions, "each use of the face photo is audited"

    # Rıza geri alınınca fotoğraf bir daha gönderilmez; işçi ham dosyaları imha eder.
    r = await ls_client.post(f"/biometrics/enrollments/{face['id']}/revoke", headers=user)
    assert r.is_success
    async with ls_app.state.session_factory() as db:
        assert not await CallTurns(ls_app.state.chat_service).media_still_allowed(db, call_id)
    with pytest.raises(MediaNotReadyError):
        await media()
    await drain(ls_app.state.worker_context)
    async with ls_app.state.session_factory() as db:
        left = await db.execute(
            select(EnrollmentSample).where(EnrollmentSample.enrollment_id == uuid.UUID(face["id"]))
        )
        assert list(left.scalars()) == []


async def test_photo_face_enrollment_needs_a_photo(
    ls_app: FastAPI, ls_client: httpx.AsyncClient
) -> None:
    user = await _user(ls_client, ls_app, "ayse")
    face = await _ready_face_photo(ls_client, user, None)  # yalnızca video örnek
    await _approve(ls_client, await _admin(ls_client, ls_app), face["id"])
    await drain(ls_app.state.worker_context)
    assert await _status(ls_client, user, face["id"]) == "failed"


# --- geçici: inceleme olmadan onay (test sunucusu, sahibin kararı 2026-11-28) ---------------


async def _app_with(tmp_path: Path, **overrides: Any) -> FastAPI:
    from tests.conftest import build_app

    return await build_app(make_settings(tmp_path, **overrides))


async def test_skip_review_activates_the_enrollment_on_submit(tmp_path: Path) -> None:
    app = await _app_with(tmp_path, skip_biometric_review=True)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            user = await _user(client, app, "ayse")
            enrollment = await _ready(client, user)
            assert await _status(client, user, enrollment["id"]) == "processing"
            await drain(app.state.worker_context)
            assert await _status(client, user, enrollment["id"]) == "active"
            assert len(_voices(app).assets) == 1
            async with app.state.session_factory() as db:
                actions = (await db.execute(select(AuditLog.action))).scalars().all()
            # Rıza kaydı yine yazılır; onay denetim kaydında görünür.
            assert {"biometric.submitted", "biometric.approved"} <= set(actions)
    finally:
        await app.state.engine.dispose()
