"""Yönetim paneli istek/cevap şemaları."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class OverviewOut(BaseModel):
    users: int
    guests: int
    active_24h: int
    characters_public: int
    characters_private: int
    conversations: int
    messages: int
    messages_24h: int
    calls: int
    calls_24h: int
    call_minutes: int
    call_minutes_24h: int


class PanelUserOut(BaseModel):
    id: uuid.UUID
    display_name: str
    email: str | None
    role: str
    is_guest: bool
    created_at: datetime
    last_active_at: datetime | None
    messages: int
    characters: int


class PanelConversationOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    user_name: str
    persona_name: str
    persona_type: str
    messages: int
    last_message_at: datetime


class PanelMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    channel: str
    created_at: datetime


class PanelCallOut(BaseModel):
    id: uuid.UUID
    user_name: str
    persona_name: str
    mode: str
    status: str
    end_reason: str | None
    created_at: datetime
    duration_s: int


class AnnouncementIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2000)
    active: bool = True


class AnnouncementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    body: str
    active: bool
    created_at: datetime


class AnnouncementsOut(BaseModel):
    items: list[AnnouncementOut]
    # Test aşaması: ekip mesajları okuyabiliyor; uygulama bunu kullanıcıya bildirir.
    messages_visible_to_team: bool
