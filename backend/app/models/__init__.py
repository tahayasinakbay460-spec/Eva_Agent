"""ORM modelleri. Alembic autogenerate tüm tabloları görsün diye hepsi burada import edilir."""

from app.models.announcement import Announcement
from app.models.auth import AuthChallenge, AuthCode, Passkey
from app.models.billing import MinutePack, Payment, Subscription, UsageCharge
from app.models.biometric import (
    AuditLog,
    BiometricEnrollment,
    Consent,
    ConsentRecord,
    EnrollmentSample,
    ProviderAsset,
)
from app.models.call import CallSession, TurnLatency
from app.models.conversation import Conversation, Message
from app.models.job import Job
from app.models.legacy import (
    LegacyAccess,
    LegacyDeathReport,
    LegacyGrant,
    LegacyHeir,
    LegacyPosthumous,
    LegacyRedeemFailure,
    PersonaVersion,
)
from app.models.media import MediaPreference
from app.models.memory import Memory, MemoryEmbedding, MemorySummary
from app.models.persona import Persona
from app.models.relationship import Relationship
from app.models.session import AuthSession
from app.models.storage import UserDataKey
from app.models.user import User

__all__ = [
    "Announcement",
    "AuditLog",
    "AuthChallenge",
    "AuthCode",
    "AuthSession",
    "BiometricEnrollment",
    "CallSession",
    "Consent",
    "ConsentRecord",
    "Conversation",
    "EnrollmentSample",
    "Job",
    "LegacyAccess",
    "LegacyDeathReport",
    "LegacyGrant",
    "LegacyHeir",
    "LegacyPosthumous",
    "LegacyRedeemFailure",
    "MediaPreference",
    "Memory",
    "MemoryEmbedding",
    "MemorySummary",
    "Message",
    "MinutePack",
    "Passkey",
    "Payment",
    "Persona",
    "PersonaVersion",
    "ProviderAsset",
    "Relationship",
    "Subscription",
    "TurnLatency",
    "UsageCharge",
    "User",
    "UserDataKey",
]
