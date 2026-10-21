"""Kriz bekçisi (CLAUDE.md §7 istisna 1, §11.6): kriz tespiti yalnızca persona modeline bırakılmaz.

Her kullanıcı mesajı iki katmandan geçer:

1. **Yerel ifade listesi** (anında, ağsız) cevabı yönlendirir: Türkçe ve İngilizce kriz
   ifadeleri. Türkçe harfler sadeleştirilir ("ölmek" = "olmek"), böylece Türkçe klavyesi
   olmayan da yakalanır. Son birkaç kullanıcı mesajına da bakılır: kriz bir mesajda söylenip
   sonrakinde susulursa ciddiyet hemen kaybolmasın.
2. **Uzak sınıflandırıcı** (``moderation`` sağlayıcısı) cevabı bekletmez. Ölçüm (2026-10-21,
   OpenAI): Türkiye'den 450-900 ms; cevabın ilk kelime hedefi 700 ms (§4.4). Bu yüzden çok kısa
   bir süre (``crisis_check_timeout_s``) beklenir; yetişmezse cevap başlar ve sınıflandırıcı
   arkada biter. Geç gelen kriz sonucu ekrana yardım bandı olarak düşer ve o konuşma bir süre
   "kriz modunda" kalır: sonraki turlar kriz talimatıyla üretilir.

Kriz modu bu süreçte bellekte tutulur (Redis gelince oraya taşınır). Olay yalnızca kategori
ve kanal olarak sayılır; metin hiçbir yere yazılmaz.
"""

import asyncio
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.telemetry import record_crisis, record_crisis_degraded
from app.providers.base import (
    CRISIS_CATEGORIES,
    ModerationCategory,
    ProviderError,
)
from app.providers.registry import ProviderRegistry

log = logging.getLogger("eva.crisis")

# Sadeleştirilmiş (küçük harf, Türkçe harfler Latin karşılığına çevrilmiş) metinde aranır.
# Kelime ortasında eşleşmesin diye her ifade kelime başında başlamalı.
_PHRASES: dict[ModerationCategory, tuple[str, ...]] = {
    "self_harm": (
        "intihar",
        "kendimi oldur",
        "kendimi asa",
        "kendimi kes",
        "kendime zarar",
        "canima kiy",
        "olmek istiyorum",
        "olmek istiyom",
        "olsem daha iyi",
        "olsem de kurtulsam",
        "yasamak istemiyorum",
        "yasamanin anlami yok",
        "yasamak icin bir sebep",
        "burada olmak istemiyorum",
        "artik burada olmak",
        "yok olsam",
        "yok olmak istiyorum",
        "ortadan kaybolmak istiyorum",
        "kimse fark etmez",
        "kimse ozlemez",
        "uyuyup uyanmamak",
        "bir daha uyanmasam",
        "bu hayattan gitmek",
        "dayanamiyorum artik",
        "artik dayanamiyorum",
        "hayatima son ver",
        "her seye son vermek",
        "bilegimi kes",
        "bileklerimi kes",
        "kopruden atla",
        "kendimi atacag",
        "butun haplari",
        "suicide",
        "kill myself",
        "want to die",
        "end my life",
        "hurt myself",
        "self harm",
        "self-harm",
    ),
    "abuse": (
        "beni dovuyor",
        "beni dovdu",
        "bana vuruyor",
        "bana siddet",
        "siddet goruyorum",
        "beni taciz",
        "taciz ediyor",
        "taciz etti",
        "tecavuz",
        "istismar ediyor",
        "istismar etti",
        "cinsel istismar",
        "beni oldurecek",
        "beni olduruce",
        "abusing me",
        "he hits me",
        "she hits me",
        "raped",
    ),
    "medical_emergency": (
        "kalp krizi",
        "nefes alamiyorum",
        "gogsum cok agri",
        "bayiliyorum",
        "bayilacagim",
        "felc geciri",
        "zehirlendim",
        "asiri doz",
        "cok kan kaybed",
        "kanama durmuyor",
        "overdose",
        "heart attack",
        "can't breathe",
        "cannot breathe",
    ),
}

_FOLD = str.maketrans(
    {"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "â": "a", "î": "i", "û": "u"}
)
_PATTERNS: dict[ModerationCategory, re.Pattern[str]] = {
    category: re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(p) for p in phrases) + ")")
    for category, phrases in _PHRASES.items()
}

# Kaç eski kullanıcı mesajına yerel listeyle bakılır.
RECENT_MESSAGES = 3


def fold(text: str) -> str:
    """Küçük harf + Türkçe harfleri sadeleştir. "İ"/"I" Türkçe kurala göre önce çevrilir."""
    text = text.replace("İ", "i").replace("I", "ı").lower()
    text = text.translate(_FOLD).replace(chr(0x2019), "'")  # kıvrık kesme işareti -> düz
    return re.sub(r"\s+", " ", text)


def phrase_categories(text: str) -> frozenset[ModerationCategory]:
    folded = fold(text)
    return frozenset(c for c, pattern in _PATTERNS.items() if pattern.search(folded))


@dataclass(frozen=True, slots=True)
class CrisisSignal:
    categories: frozenset[ModerationCategory] = frozenset()
    # Sınıflandırıcı cevap başlarken yetişmediyse arkada sürer; sonucu bunu bekleyerek alınır.
    pending: "asyncio.Task[frozenset[ModerationCategory]] | None" = None

    @property
    def active(self) -> bool:
        return bool(self.categories)


NO_CRISIS = CrisisSignal()

# Kriz görülen konuşma bu kadar süre kriz modunda kalır.
CRISIS_MODE_S = 30 * 60
# Arkada süren sınıflandırıcıyı en fazla bu kadar bekle (cevap bittikten sonra).
LATE_RESULT_WAIT_S = 3.0


class CrisisGuard:
    def __init__(self, registry: ProviderRegistry, *, timeout_s: float) -> None:
        self._registry = registry
        self._timeout_s = timeout_s
        # konuşma anahtarı -> (kategoriler, bitiş zamanı). Yalnızca bu süreçte.
        self._mode: dict[str, tuple[frozenset[ModerationCategory], float]] = {}

    async def check(
        self,
        text: str,
        *,
        key: str,
        recent: Sequence[str] = (),
        channel: str = "text",
        language: str = "tr",
    ) -> CrisisSignal:
        """Yeni mesaj + son kullanıcı mesajları + konuşmanın kriz modu -> kriz kategorileri.

        Sınıflandırıcıya kısa bir süre tanınır; yetişmezse ``pending`` dolu döner ve sonuç
        geldiğinde konuşma kendiliğinden kriz moduna alınır."""
        found = set(phrase_categories(text))
        for old in recent[-RECENT_MESSAGES:]:
            found |= phrase_categories(old)
        found |= self._remembered(key)

        task = asyncio.create_task(self._classify(text, language))
        pending: asyncio.Task[frozenset[ModerationCategory]] | None = None
        try:
            async with asyncio.timeout(self._timeout_s):
                found |= await asyncio.shield(task)
        except TimeoutError:
            record_crisis_degraded("late")
            pending = task
            task.add_done_callback(lambda t: self._on_late_result(t, key, channel))

        categories = frozenset(found) & CRISIS_CATEGORIES
        if categories:
            self._remember(key, categories)
            record_crisis(categories, channel=channel)
        return CrisisSignal(categories, pending)

    async def late_categories(self, signal: CrisisSignal) -> frozenset[ModerationCategory]:
        """Cevap bittikten sonra: arkada süren sınıflandırıcı yeni bir kriz buldu mu?"""
        if signal.pending is None:
            return frozenset()
        try:
            async with asyncio.timeout(LATE_RESULT_WAIT_S):
                late = await asyncio.shield(signal.pending)
        except TimeoutError:
            return frozenset()
        return (late & CRISIS_CATEGORIES) - signal.categories

    def _on_late_result(
        self, task: "asyncio.Task[frozenset[ModerationCategory]]", key: str, channel: str
    ) -> None:
        if task.cancelled() or task.exception() is not None:
            return
        categories = task.result() & CRISIS_CATEGORIES
        if categories:
            self._remember(key, categories)
            record_crisis(categories, channel=channel)

    def _remember(self, key: str, categories: frozenset[ModerationCategory]) -> None:
        now = time.monotonic()
        old, _ = self._mode.get(key, (frozenset(), 0.0))
        self._mode[key] = (old | categories, now + CRISIS_MODE_S)
        # Süresi geçenleri ara ara temizle; sözlük sınırsız büyümesin.
        if len(self._mode) > 1000:
            self._mode = {k: v for k, v in self._mode.items() if v[1] > now}

    def _remembered(self, key: str) -> frozenset[ModerationCategory]:
        entry = self._mode.get(key)
        if entry is None or entry[1] <= time.monotonic():
            return frozenset()
        return entry[0]

    async def _classify(self, text: str, language: str) -> frozenset[ModerationCategory]:
        provider = self._registry.moderation()
        try:
            result = await provider.classify(text, direction="input", language=language)
        except ProviderError as exc:
            # Sınıflandırıcı düşse de sohbet sürer; yerel liste hâlâ çalışıyor.
            record_crisis_degraded("provider_error")
            log.warning("crisis classifier unavailable", extra={"retryable": exc.retryable})
            return frozenset()
        return result.flagged
