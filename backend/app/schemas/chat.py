import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    persona_id: uuid.UUID | None = None  # None -> varsayılan EVA


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    persona_id: uuid.UUID
    channel: str
    title: str | None
    created_at: datetime
    updated_at: datetime


class HistoryItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    persona_id: uuid.UUID
    persona_name: str
    persona_type: Literal["eva", "character", "legacy"]
    updated_at: datetime
    message_count: int
    preview: str


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    channel: str
    interrupted: bool
    created_at: datetime


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    # İstemci üretir. Aynı istek tekrar gönderilirse (ör. bağlantı koptu) mesaj iki kez
    # kaydedilmez, ilk sonuç tekrar oynatılır (idempotency, §10).
    idempotency_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


# --- SSE olaylarının içerikleri (OpenAPI şemasında görünsünler diye burada) ------


class SSEMessageStart(BaseModel):
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID


class SSECrisis(BaseModel):
    """Kriz bekçisi bir sinyal gördü; istemci yardım bandını (112) gösterir. İçerik taşımaz."""

    categories: list[Literal["self_harm", "abuse", "medical_emergency"]]


class SSEDelta(BaseModel):
    text: str


class SSEDone(BaseModel):
    assistant_message_id: uuid.UUID
    stop_reason: Literal["end_turn", "max_tokens", "refusal"]
    interrupted: bool


class SSEError(BaseModel):
    code: Literal["provider_error", "internal_error"]
    retryable: bool


class SSEEnvelope(BaseModel):
    """Ağ üzerinden hiç gönderilmez; SSE içerik şemalarını OpenAPI'ye kaydeder ki TS istemcisi
    tiplerini alsın. Her olayın ``data`` alanında bunlardan tam olarak biri bulunur."""

    message_start: SSEMessageStart | None = None
    crisis: SSECrisis | None = None
    delta: SSEDelta | None = None
    done: SSEDone | None = None
    error: SSEError | None = None
