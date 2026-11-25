"""Hesap silme ve veri dışa aktarma (CLAUDE.md §6.4, §11.4; tehdit modeli §8).

Silme iki aşamalıdır:

1. ``request_deletion`` (istek anında, tek commit): hesaba giriş yolları kapanır (oturumlar,
   passkey'ler, şifre, e-posta), veri anahtarı imha edilir (kripto-silme: şifreli dosyalar o
   an okunamaz), biyometrik rızalar geri alınır, kullanıcının karakterleri ve Miras'ı ile vefat
   sonrası kurulumu silinir. Sonra ``ACCOUNT_DELETE`` işi sıraya girer.
2. ``finish_deletion`` (arka plan işi, tekrar çalıştırılabilir): sağlayıcıdaki ses/yüz
   klonları silinir, dosyalar diskten kalkar, kullanıcı satırı silinir; anılar, sohbetler ve
   kalan her şey veritabanında kullanıcıya bağlı olduğu için onunla birlikte gider (CASCADE).
   Sağlayıcı silmesi başarısız olursa iş hata verir ve tekrar denenir; kullanıcı satırı klonlar
   silinmeden silinmez.
"""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import utcnow
from app.models.auth import AuthChallenge, AuthCode, Passkey
from app.models.biometric import (
    OPEN_STATUSES,
    BiometricEnrollment,
    Consent,
    ConsentRecord,
    ProviderAsset,
)
from app.models.conversation import Conversation, Message
from app.models.job import Job
from app.models.legacy import LegacyPosthumous
from app.models.memory import Memory, MemorySummary
from app.models.persona import Persona
from app.models.session import AuthSession
from app.models.user import User
from app.services import audit
from app.storage.encrypted import EncryptedStore
from app.worker import queue
from app.worker.jobs import ACCOUNT_DELETE, BIOMETRIC_CREATE_ASSET

# Sağlayıcı geçici olarak düşse bile silme sonunda yapılsın: bol deneme hakkı.
DELETE_JOB_ATTEMPTS = 20


class DeletionNotReadyError(RuntimeError):
    """Kullanıcı satırı henüz silinemez (ör. bir klon hâlâ oluşturuluyor); iş tekrar denenir."""


async def request_deletion(db: AsyncSession, user: User) -> None:
    """Hesabı hemen kilitler ve verisini erişilmez yapar; gerisini işe bırakır. Tekrar
    çağrılırsa zararsızdır."""
    user_id = user.id
    now = utcnow()

    # 1. Giriş yolları: bu andan sonra hesaba hiçbir yoldan girilemez.
    await db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    await db.execute(delete(Passkey).where(Passkey.user_id == user_id))
    await db.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user_id))
    await db.execute(delete(AuthCode).where(AuthCode.user_id == user_id))
    user.email = None
    user.email_verified_at = None
    user.password_hash = None
    user.webauthn_user_id = None
    # dev-login kullanıcı adıyla eski hesaba girmesin (yalnızca dev/test'te var).
    user.handle = f"deleted-{user_id.hex}"
    user.display_name = "—"

    # 2. Ses/yüz: rızalar geri alınır, kullanım bu istekte durur.
    enrollments = (
        await db.execute(
            select(BiometricEnrollment).where(
                BiometricEnrollment.user_id == user_id,
                BiometricEnrollment.status.in_(OPEN_STATUSES),
            )
        )
    ).scalars()
    for enrollment in list(enrollments):
        enrollment.status = "revoked"
        enrollment.revoked_at = now
    consents = (
        await db.execute(
            select(Consent).where(Consent.user_id == user_id, Consent.status == "granted")
        )
    ).scalars()
    for consent in list(consents):
        consent.status = "revoked"
        consent.revoked_at = now

    # 3. Başkalarının erişebildiği her şey: karakterler, Miras (paylaşımlar ve alıcı erişimleri
    #    personayla birlikte silinir) ve vefat sonrası kurulum (anahtarlar artık gönderilmez).
    await db.execute(delete(Persona).where(Persona.owner_id == user_id))
    await db.execute(delete(LegacyPosthumous).where(LegacyPosthumous.owner_id == user_id))

    # 4. Kripto-silme: şifreli dosyaların hepsi (yedekler dahil) bu commit'le okunamaz olur.
    await EncryptedStore.crypto_shred(db, user_id)

    audit.record(
        db,
        action="account.delete_requested",
        target_type="user",
        target_id=user_id,
        user_id=user_id,
        actor_id=user_id,
    )
    await queue.enqueue(
        db,
        ACCOUNT_DELETE,
        {"user_id": str(user_id)},
        dedupe_key=f"account_delete:{user_id}",
        max_attempts=DELETE_JOB_ATTEMPTS,
    )
    await db.commit()


DeleteClone = Callable[[ProviderAsset], Awaitable[None]]


async def finish_deletion(
    db: AsyncSession, store: EncryptedStore, user_id: uuid.UUID, delete_clone: DeleteClone
) -> None:
    """Silme işinin kendisi. Her adım tekrar çalıştırılabilir; sağlayıcı hatası işi düşürür
    (tekrar denenir) ve kullanıcı satırı o zaman yerinde kalır."""
    user = await db.get(User, user_id)
    if user is None:
        return

    # Arkada bir klon hâlâ oluşturuluyorsa bitmesini bekle; yoksa sağlayıcıda sahipsiz kalır.
    enrollment_ids = [
        str(i)
        for i in (
            await db.execute(
                select(BiometricEnrollment.id).where(BiometricEnrollment.user_id == user_id)
            )
        ).scalars()
    ]
    if enrollment_ids:
        creating = (
            await db.execute(
                select(Job.payload).where(
                    Job.kind == BIOMETRIC_CREATE_ASSET, Job.status.in_(("pending", "running"))
                )
            )
        ).scalars()
        if any(p.get("enrollment_id") in enrollment_ids for p in creating):
            raise DeletionNotReadyError("a voice/face clone is still being created")

    assets = (
        await db.execute(
            select(ProviderAsset)
            .join(BiometricEnrollment, BiometricEnrollment.id == ProviderAsset.enrollment_id)
            .where(BiometricEnrollment.user_id == user_id, ProviderAsset.status != "deleted")
        )
    ).scalars()
    for asset in list(assets):
        await delete_clone(asset)
        asset.status = "deleted"
        asset.deleted_at = utcnow()
        await db.commit()  # silinen klon hemen işaretlensin (tekrar denemede atlanır)

    await store.delete_owner_files(user_id)
    audit.record(
        db,
        action="account.deleted",
        target_type="user",
        target_id=user_id,
        user_id=None,
        actor_id=None,
    )
    await db.delete(user)
    await db.commit()


# --- dışa aktarma ---------------------------------------------------------------


def _iso(value: Any) -> Any:
    return value.isoformat() if value is not None and hasattr(value, "isoformat") else value


async def export(db: AsyncSession, user: User) -> dict[str, Any]:
    """Kullanıcının kendi verisi, okunabilir JSON olarak. Ses/yüz dosyaları ve klonlar
    dışa aktarılmaz (§11.3); yalnızca kayıt bilgisi. Sistem prompt'u ve başkasının verisi yok."""
    personas = {
        p.id: p
        for p in (
            await db.execute(
                select(Persona).where((Persona.owner_id == user.id) | (Persona.owner_id.is_(None)))
            )
        ).scalars()
    }

    memories = (
        await db.execute(
            select(Memory).where(Memory.user_id == user.id).order_by(Memory.created_at)
        )
    ).scalars()

    summaries = (
        await db.execute(
            select(MemorySummary)
            .where(MemorySummary.user_id == user.id)
            .order_by(MemorySummary.year)
        )
    ).scalars()

    conversations = list(
        (
            await db.execute(
                select(Conversation)
                .where(Conversation.user_id == user.id)
                .order_by(Conversation.created_at)
            )
        ).scalars()
    )
    messages_by_conv: dict[uuid.UUID, list[dict[str, Any]]] = {c.id: [] for c in conversations}
    if conversations:
        rows = (
            await db.execute(
                select(Message)
                .where(Message.conversation_id.in_(list(messages_by_conv)))
                .order_by(Message.created_at)
            )
        ).scalars()
        for m in rows:
            messages_by_conv[m.conversation_id].append(
                {
                    "role": m.role,
                    "content": m.content,
                    "channel": m.channel,
                    "interrupted": m.interrupted,
                    "created_at": _iso(m.created_at),
                }
            )

    persona_names = {pid: p.name for pid, p in personas.items()}
    other_names = {
        pid: name
        for pid, name in (
            await db.execute(
                select(Persona.id, Persona.name).where(
                    Persona.id.in_([c.persona_id for c in conversations])
                )
            )
        ).all()
    }

    enrollments = (
        await db.execute(
            select(BiometricEnrollment)
            .where(BiometricEnrollment.user_id == user.id)
            .order_by(BiometricEnrollment.created_at)
        )
    ).scalars()
    consent_events = (
        await db.execute(
            select(ConsentRecord)
            .where(ConsentRecord.user_id == user.id)
            .order_by(ConsentRecord.created_at)
        )
    ).scalars()

    return {
        "format": "eva-export/1",
        "exported_at": _iso(utcnow()),
        "profile": {
            "display_name": user.display_name,
            "email": user.email,
            "locale": user.locale,
            "created_at": _iso(user.created_at),
        },
        "memories": [
            {
                "persona": persona_names.get(m.persona_id),
                "kind": m.kind,
                "content": m.content,
                "occurred_on": _iso(m.occurred_on),
                "people": m.people,
                "emotion": m.emotion,
                "source": m.source,
                "sensitivity": m.sensitivity,
                "legacy_scope": m.legacy_scope,
                "created_at": _iso(m.created_at),
            }
            for m in memories
        ],
        # Anılardan üretilen yıl özetleri (ADR 0015): türetilmiş veri de kişinin verisidir.
        "life_summaries": [
            {"persona": persona_names.get(sm.persona_id), "year": sm.year, "content": sm.content}
            for sm in summaries
        ],
        "conversations": [
            {
                "persona": other_names.get(c.persona_id),
                "created_at": _iso(c.created_at),
                "messages": messages_by_conv[c.id],
            }
            for c in conversations
        ],
        "characters": [
            {
                "type": p.type,
                "name": p.name,
                "visibility": p.visibility,
                "definition": p.definition,
                "created_at": _iso(p.created_at),
            }
            for p in personas.values()
            if p.owner_id == user.id
        ],
        "voice_and_face": [
            {
                "kind": e.kind,
                "status": e.status,
                "consent_text_version": e.consent_text_version,
                "submitted_at": _iso(e.submitted_at),
                "activated_at": _iso(e.activated_at),
                "revoked_at": _iso(e.revoked_at),
            }
            for e in enrollments
        ],
        "consent_history": [
            {
                "event": r.event,
                "text_version": r.text_version,
                "created_at": _iso(r.created_at),
            }
            for r in consent_events
        ],
    }
