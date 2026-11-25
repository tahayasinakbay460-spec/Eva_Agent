"""Sohbet sırasında ilgili anıları bulma (CLAUDE.md §6.3).

Her mesajda çalışır, yani "sıcak yol"dadır: cevabı geciktirmemesi için tek bir
veritabanı sorgusu atar ve puanlamayı bellekte yapar (hedef: 20 ms altı, §4.4).

Puan (her biri 0 ile 1 arası) dört parçadan oluşur:
- kelime eşleşmesi: mesajdaki kelimeler anıda geçiyor mu? Türkçe ekler için kelimelerin
  ilk 5 harfi karşılaştırılır ("Bodrum'a" ile "Bodrum" eşleşir). Nadir kelime daha değerlidir
  (IDF): 40 yıllık hafızada "adı" binlerce anıda geçer, "Karabaş" bir kez; eşleşme puanı
  kelimenin kaç anıda geçtiğine göre ağırlıklandırılır (ADR 0015).
- anlam benzerliği: embedding vektörleri. Embedding sağlayıcısı seçilene kadar (§15)
  sıfır sayılır; adım 3'te bağlanacak.
- yakınlık: yeni anılar biraz öne çıkar.
- önem: önemli anılar biraz öne çıkar.

Ayrıca en önemli birkaç kalıcı bilgi ("kahveyi sütsüz içer") konu açılmasa da her zaman
eklenir; EVA'nın seni tanıdığı hissi buradan gelir.
"""

import math
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import case, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.telemetry import record_memory_retrieval
from app.database import utcnow
from app.models.memory import Memory, turkish_lower
from app.services import memory_summary

# Kaç anı adayı okunacak. Adaylar veritabanında nadir kelime ağırlığıyla sıralanır, yani
# 40 yıl önceki bir anı da (en yenilerin arasında kaybolmadan) aday olabilir (ADR 0015).
CANDIDATE_LIMIT = 2000
# Mesajla ilgili olarak eklenecek en fazla anı sayısı.
TOP_K = 6
# Konu açılmasa da her zaman eklenecek en önemli kalıcı bilgi sayısı.
CORE_FACTS = 3
# Yakınlık puanı bu kadar günde yarıya iner.
RECENCY_HALF_LIFE_DAYS = 30.0

W_KEYWORD, W_SEMANTIC, W_RECENCY, W_IMPORTANCE = 0.6, 0.25, 0.05, 0.10

# Anlamı az, her cümlede geçen kelimeler: eşleşme sayılmaz.
_STOPWORDS = frozenset(
    "ve ile ama fakat ki de da mi mı mu mü bir bu şu o ben sen biz siz onlar çok daha "
    "gibi için diye ne neden nasıl nerede şey var yok evet hayır şimdi sonra önce bana "
    "sana beni seni benim senin olan oldu olarak ise hem en the and you are was".split()
)
_WORD = re.compile(r"[0-9a-zçğıöşü]+")
STEM_LEN = 5


@dataclass(frozen=True, slots=True)
class Recall:
    """Bir mesaj için hafızadan gelenler: hayatın yıl özetleri + mesajla ilgili anılar."""

    life: list[str]
    memories: list[str]


@dataclass(frozen=True, slots=True)
class Candidate:
    """Puanlama için gereken alanlar. Tam ORM nesnesi yüklemek 2000 anıda çok yavaş."""

    id: object
    kind: str
    content: str
    people: list[str]
    importance: float
    created_at: datetime
    occurred_on: date | None


def _stems(text: str) -> set[str]:
    words = _WORD.findall(turkish_lower(text))
    return {w[:STEM_LEN] for w in words if len(w) >= 3 and w not in _STOPWORDS}


def _keyword_score(
    query: set[str], memory: set[str], weights: Mapping[str, float] | None = None
) -> float:
    """Eşleşen kelimelerin ağırlık toplamı / mesajdaki kelimelerin ağırlık toplamı.

    Ağırlık verilmezse her kelime 1 sayılır. Hiçbir anıda geçmeyen kelimenin ağırlığı 0'dır
    (sıralamayı değiştirmez, sadece puanı düşürürdü).
    """
    if not query or not memory:
        return 0.0
    if weights is None:
        return len(query & memory) / len(query)
    total = sum(weights.get(s, 0.0) for s in query)
    if total == 0.0:
        return 0.0
    return sum(weights.get(s, 0.0) for s in query & memory) / total


def idf_weights(doc_freq: Mapping[str, int], total: int) -> dict[str, float]:
    """Kelime kaç anıda geçiyorsa o kadar az değerli: log(1 + toplam / geçtiği anı sayısı)."""
    return {s: math.log(1 + total / df) for s, df in doc_freq.items() if df > 0}


def _recency_score(created_at: datetime, now: datetime) -> float:
    age_days = max((now - created_at).total_seconds() / 86_400, 0.0)
    return math.exp(-math.log(2) * age_days / RECENCY_HALF_LIFE_DAYS)


def _format_date(d: date) -> str:
    return d.isoformat()


def render_memory(memory: Candidate | Memory) -> str:
    """Prompt'a girecek tek satır: "[anı · 2025-07-20 · annem] Bodrum'a gittik"."""
    tags = ["anı" if memory.kind == "episode" else "bilgi"]
    if memory.occurred_on is not None:
        tags.append(_format_date(memory.occurred_on))
    if memory.people:
        tags.append(", ".join(memory.people))
    return f"[{' · '.join(tags)}] {memory.content}"


def rank[M: (Candidate, Memory)](
    memories: Sequence[M],
    query_text: str,
    *,
    now: datetime,
    top_k: int,
    core_facts: int,
    weights: Mapping[str, float] | None = None,
) -> list[M]:
    """Saf fonksiyon (veritabanı yok): test etmesi ve ölçmesi kolay."""
    query = _stems(query_text)
    scored: list[tuple[float, M]] = []
    for m in memories:
        keyword = _keyword_score(query, _stems(m.content + " " + " ".join(m.people)), weights)
        if keyword == 0.0:
            continue  # konuyla ilgisi yok; kalıcı bilgiler aşağıda ayrıca ele alınıyor
        score = (
            W_KEYWORD * keyword
            + W_RECENCY * _recency_score(m.created_at, now)
            + W_IMPORTANCE * m.importance
        )
        scored.append((score, m))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    picked = [m for _, m in scored[:top_k]]

    chosen = {m.id for m in picked}
    facts = sorted(
        (m for m in memories if m.kind == "fact" and m.id not in chosen),
        key=lambda m: m.importance,
        reverse=True,
    )
    return picked + facts[:core_facts]


def _columns() -> tuple[Any, ...]:
    return (
        Memory.id,
        Memory.kind,
        Memory.content,
        Memory.people,
        Memory.importance,
        Memory.created_at,
        Memory.occurred_on,
    )


async def retrieve(
    db: AsyncSession, *, user_id: object, persona_id: object, query_text: str
) -> list[str]:
    """Mesaja göre prompt'a eklenecek anı satırlarını döndürür. Süresi ölçülür."""
    started = time.perf_counter()
    picked, candidates = await search(
        db, user_id=user_id, persona_id=persona_id, query_text=query_text
    )
    record_memory_retrieval((time.perf_counter() - started) * 1000, candidates=candidates)
    return [render_memory(m) for m in picked]


async def search(
    db: AsyncSession,
    *,
    user_id: object,
    persona_id: object,
    query_text: str,
    top_k: int = TOP_K,
    core_facts: int = CORE_FACTS,
) -> tuple[list[Candidate], int]:
    """Metne en uygun anılar ve kaç aday okunduğu. Sohbet ve anı çıkarma ortak kullanır.

    Tek sorgu, iki parça (UNION ALL):
    1. arama metninde mesajdaki kelime köklerinden biri geçen anılar. Veritabanı her kökün
       kaç anıda geçtiğini de sayar (pencere fonksiyonu, ``OVER ()``) ve adayları nadir
       kelime ağırlığıyla sıralar; böylece 40 bin anıda bile en ilgili 2000 aday okunur.
    2. en önemli kalıcı bilgiler.
    """
    owned = (Memory.user_id == user_id, Memory.persona_id == persona_id)
    stems = sorted(_stems(query_text))
    # Her iki parçanın sütunları aynı olmalı: aday sütunları + her kök için "kaç anıda geçti".
    facts = (
        select(*_columns(), *(literal(0).label(f"df{i}") for i in range(len(stems))))
        .where(*owned, Memory.kind == "fact")
        .order_by(Memory.importance.desc())
        .limit(core_facts + top_k)
        .subquery()
    )
    query: Any = select(facts)
    if stems:
        # Kökler sadece harf/rakam içerir (regex), yani LIKE'ın % ve _ işaretleri giremez.
        hits = [
            case((Memory.search_text.like(f"%{stem}%"), 1), else_=0).label(f"h{i}")
            for i, stem in enumerate(stems)
        ]
        matched = (
            select(*_columns(), *hits)
            .where(*owned, or_(*(Memory.search_text.like(f"%{stem}%") for stem in stems)))
            .subquery()
        )
        # Önce her satıra "kaç anıda geçti" sayıları eklenir, sonra dış sorguda sıralanır.
        # (Pencere fonksiyonunu doğrudan ORDER BY içinde kullanmak SQLite'ta yanlış sıralıyor.)
        counted = select(
            matched,
            *(func.sum(matched.c[f"h{i}"]).over().label(f"df{i}") for i in range(len(stems))),
        ).subquery()
        # Kaba ön sıralama: eşleşen her kök 1 / (geçtiği anı sayısı) kadar puan getirir.
        # Hiçbir anıda geçmeyen kökte sayı 0'dır; sıfıra bölme SQL'de NULL verir ve bütün
        # toplamı NULL yapar, o yüzden o kök 0 puan sayılır.
        rarity = sum(
            (
                func.coalesce(counted.c[f"h{i}"] * 1.0 / func.nullif(counted.c[f"df{i}"], 0), 0)
                for i in range(len(stems))
            ),
            literal(0.0),
        )
        matches = (
            select(
                *(counted.c[c.key] for c in _columns()),
                *(counted.c[f"df{i}"] for i in range(len(stems))),
            )
            .order_by(rarity.desc(), counted.c.importance.desc(), counted.c.created_at.desc())
            .limit(CANDIDATE_LIMIT)
            .subquery()
        )
        query = union_all(select(matches), select(facts))
    rows = (await db.execute(query)).all()

    seen: set[object] = set()
    memories: list[Candidate] = []
    doc_freq_by_stem: dict[str, int] = dict.fromkeys(stems, 0)
    width = len(_columns())
    for row in rows:
        for i, stem in enumerate(stems):
            doc_freq_by_stem[stem] = max(doc_freq_by_stem[stem], int(row[width + i] or 0))
        if row[0] not in seen:
            seen.add(row[0])
            memories.append(Candidate(*row[:width]))
    weights = idf_weights(doc_freq_by_stem, total=len(memories))
    picked = rank(
        memories, query_text, now=utcnow(), top_k=top_k, core_facts=core_facts, weights=weights
    )
    return picked, len(memories)


async def recall(
    db: AsyncSession, *, user_id: object, persona_id: object, query_text: str
) -> Recall:
    """Sıcak yolda hafıza: anı araması + yıl özetleri (ikincisi en fazla 100 satırlık,
    indeksli küçük bir sorgu; ölçüm 40 yıl testinde)."""
    memories = await retrieve(db, user_id=user_id, persona_id=persona_id, query_text=query_text)
    life = await memory_summary.life_overview(db, user_id=user_id, persona_id=persona_id)
    return Recall(life=life, memories=memories)
