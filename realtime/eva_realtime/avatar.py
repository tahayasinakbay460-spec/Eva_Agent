"""Görüntülü görüşmede EVA'nın sesi avatara gider (Faz 3; CLAUDE.md §4.3).

Normalde ajan TTS sesini doğrudan odaya basar. Görüntülü görüşmede ses, LiveKit'in standart
avatar kanalıyla (data stream) yalnızca avatar katılımcısına gider; avatar (LemonSlice, Anam ya
da kendi yüz sunucumuz) dudak senkronlu videoyu **ve** sesi aynı saatle odaya kendisi yayınlar.
Böylece ses ile görüntü aynı yerden çıkar, kayma olmaz ve kullanıcı sesi iki kez duymaz.
"""

from datetime import timedelta

from livekit import api, rtc
from livekit.agents.voice.avatar import DataStreamAudioOutput
from livekit.agents.voice.room_io import ATTRIBUTE_PUBLISH_ON_BEHALF

from app.core.config import Settings
from app.providers.base import RoomAvatarSession

AVATAR_IDENTITY = "eva-avatar"
# Söz kesildiğinde avatarın "sustum" cevabını en fazla bu kadar bekle.
CLEAR_BUFFER_TIMEOUT_S = 3.0


def room_avatar_output(room: rtc.Room, avatar: RoomAvatarSession) -> DataStreamAudioOutput:
    """Avatar için ajanın ses çıkışı.

    Ses yalnızca avatar katılımcısına gider. Söz kesince tampon temizleme ve "oynatma bitti"
    bilgisi aynı kanaldan gelir. Avatarın görüntüsü gelene kadar ses bekletilir ki ilk söz
    kaybolmasın (avatar odaya geç girerse EVA'nın selamı onu bekler).

    Avatar "başladım" bildirimi yolluyorsa (``reports_playback``) ilk konuşan kare ölçülür.
    Söz kesince avatarın "bitti" bildirimi en fazla ``CLEAR_BUFFER_TIMEOUT_S`` beklenir:
    resmî eklenti süresiz bekliyor, ama avatar cevap vermezse (ör. ağ, meşgul GPU) ajan
    "düşünüyor"da takılı kalıyordu (2026-11-23 canlı deneme). Süre dolunca konuşma devam eder.
    """
    return DataStreamAudioOutput(
        room,
        destination_identity=AVATAR_IDENTITY,
        sample_rate=avatar.input_format.sample_rate,
        wait_remote_track=rtc.TrackKind.KIND_VIDEO,
        wait_playback_start=avatar.reports_playback,
        clear_buffer_timeout=CLEAR_BUFFER_TIMEOUT_S,
    )


def mint_avatar_token(settings: Settings, *, room_name: str, agent_identity: str) -> str:
    """Avatar katılımcısı için tek odaya giriş token'ı. "agent" türünde ve ajan adına yayın
    yapıyor olarak işaretli: LiveKit avatarın görüntüsünü/sesini EVA'nın çıktısı sayar."""
    if not settings.livekit_api_key or settings.livekit_api_secret is None:
        raise RuntimeError("livekit is not configured")
    return (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret.get_secret_value())
        .with_kind("agent")
        .with_identity(AVATAR_IDENTITY)
        .with_name("EVA")
        .with_ttl(timedelta(minutes=5))
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room_name,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
            )
        )
        .with_attributes({ATTRIBUTE_PUBLISH_ON_BEHALF: agent_identity})
        .to_jwt()
    )
