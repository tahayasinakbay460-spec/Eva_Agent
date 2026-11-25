"""40 yıllık hafıza simülasyonu: EVA bir insanı 40 yıl sonra hâlâ hatırlıyor mu? (ADR 0015)

Bir kullanıcı 2026'dan 2065'e kadar EVA'yla her gün konuşuyor. Günde ortalama 3 anı
çıkarıldığını varsayıyoruz, yani ~44 bin anı. Bunların çoğu sıradan gündelik şeyler
("patronum yine geç kaldı", "akşam mercimek çorbası yedik"); aynı kelimeler binlerce kez
tekrar ediyor, tıpkı gerçek hayattaki gibi. Aralarına farklı yıllardan birkaç "iğne" anı
gömüyoruz (çocukluk köpeği, eşiyle tanışma, kızının doğumu...) ve 40. yılda soruyoruz:

- Doğru anı prompt'a giriyor mu? (hatırlama)
- 44 bin anı varken arama hâlâ hızlı mı? (gecikme)
- Sistem bir sınıra takılıp yeni anı kaydetmeyi bırakıyor mu? (kapasite)
- 40 yılın büyük resmi (yıl özetleri) prompt'a sığıyor mu? "Unut" denilen şey özetten de
  siliniyor mu?

Testler sahte (mock) yapay zekâyla, ağsız çalışır; anılar veritabanına doğrudan yazılır.
"""

import random
import statistics
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import insert, select

from app.models.memory import Memory, MemorySummary, build_search_text
from app.providers.base import LLMEvent, LLMRequest, StreamEnd, TextDelta
from app.services import memory_retrieval, memory_summary
from app.worker.runner import drain
from tests.conftest import build_app, login, make_settings

START_YEAR = 2026
YEARS = 40
PER_DAY = 3
NOW = datetime(START_YEAR + YEARS - 1, 12, 31, 12, tzinfo=UTC)

# Kurulumu bir kez yapılan 44 bin anılık dünya tüm testlerde ortak; aynı olay döngüsünde koşmalı.
pytestmark = pytest.mark.asyncio(loop_scope="module")


@dataclass(frozen=True)
class Needle:
    """Hayatın önemli bir anı: hangi yıl anlatıldı, 40. yılda nasıl soruluyor."""

    year: int
    content: str
    question: str
    kind: str = "episode"
    importance: float = 0.8
    people: tuple[str, ...] = ()


NEEDLES = [
    Needle(
        2026,
        "Çocukluk köpeğimin adı Karabaş'tı, dedemin köyünde büyüdü.",
        "Karabaş'ı hatırlıyor musun?",
    ),
    Needle(
        2026,
        "Çocukluk köpeğimin adı Karabaş'tı, dedemin köyünde büyüdü.",
        "Çocukken bir köpeğim vardı, adı neydi?",
    ),
    Needle(
        2027,
        "Babaannem Hatice her bayram baklava yapardı.",
        "Babaannemin bayramda yaptığı tatlı neydi?",
        people=("Hatice",),
    ),
    Needle(
        2028,
        "İlk işimde patronum Kemal Bey çok sertti.",
        "İlk işimdeki patronun adı neydi?",
        people=("Kemal Bey",),
    ),
    Needle(
        2031,
        "Eşim Zeynep'le 2031 yazında Kaş'ta tanıştık.",
        "Zeynep'le nerede tanışmıştık?",
        kind="fact",
        importance=0.95,
        people=("Zeynep",),
    ),
    Needle(
        2037,
        "Kızım Defne 2037 baharında doğdu.",
        "Defne hangi yıl doğmuştu?",
        kind="fact",
        importance=0.95,
        people=("Defne",),
    ),
    Needle(
        2051,
        "Emekli olunca Urla'da bir bağ evi almak istiyorum.",
        "Emeklilik için bağ evi hayalim nerede?",
    ),
    Needle(
        2064,
        "Torunum Ali ilk adımlarını bugün attı.",
        "Ali yürümeye başladı mı, ilk adımlarını ne zaman attı?",
        people=("Ali",),
    ),
]

# Anahtar kelimeyle bulunamayan, anlamla bulunması gereken soru: "evcil hayvan" kelimesi
# anıda geçmiyor. Embedding (anlam araması) bağlanınca geçmeli (ADR 0015, adım 2).
SEMANTIC_NEEDLE = Needle(
    2026,
    "Çocukluk köpeğimin adı Karabaş'tı, dedemin köyünde büyüdü.",
    "Küçükken evcil hayvanın var mıydı?",
)

# Gündelik hayat: aynı kelimeler (patron, köpek, adı, ilk, bayram, kahve...) yıllarca tekrar eder.
_PEOPLE = ["annem", "babam", "Zeynep", "Mert", "Elif", "Can", "komşu", "Defne", "Ayşe teyze"]
_CITIES = ["İzmir", "Ankara", "Bodrum", "Eskişehir", "Kaş", "Bursa", "Urla"]
_FOODS = ["mercimek çorbası", "mantı", "karnıyarık", "balık", "baklava", "menemen"]
_NOISE = [
    "Patronum bugün yine geç kaldı, toplantı uzadı.",
    "Akşam {food} yedik, çok güzeldi.",
    "{person} ile kahve içtik, eski günleri hatırladık.",
    "Komşunun köpeği bütün gece havladı, uyuyamadım.",
    "Yeni dizinin adı çok tuhaf ama bayağı sardı.",
    "Hafta sonu {city}'e gittik, hava harikaydı.",
    "Spor salonunda {n} dakika koştum.",
    "İlk defa ekmek yaptım, biraz yandı.",
    "Bayram için {city}'e gidip {person} ile buluştuk.",
    "İşte yeni projeye başladık, ilk hafta zor geçti.",
    "Doğum günü için {person} pasta yaptı.",
    "Kahvaltıda {food} vardı, keyifliydi.",
    "Yürüyüşe çıktık, {city} sahili kalabalıktı.",
    "Bugün çok yorgunum, erken yatacağım.",
]
_FACT_NOISE = [
    "{food} sever.",
    "{person} ile arası iyi.",
    "{city}'i çok sever.",
]


def _noise_rows(user_id: uuid.UUID, persona_id: uuid.UUID) -> list[dict[str, Any]]:
    rnd = random.Random(40)  # noqa: S311 - kripto değil, tekrarlanabilir sahte veri
    rows: list[dict[str, Any]] = []
    day = datetime(START_YEAR, 1, 1, 9, tzinfo=UTC)
    for _ in range(YEARS * 365):
        for slot in range(PER_DAY):
            is_fact = rnd.random() < 0.08
            template = rnd.choice(_FACT_NOISE if is_fact else _NOISE)
            person = rnd.choice(_PEOPLE)
            content = template.format(
                food=rnd.choice(_FOODS),
                person=person,
                city=rnd.choice(_CITIES),
                n=rnd.randint(10, 90),
            )
            people = [person] if "{person}" in template else []
            rows.append(
                _row(
                    user_id,
                    persona_id,
                    content,
                    kind="fact" if is_fact else "episode",
                    importance=round(rnd.uniform(0.2, 0.9), 2),
                    people=people,
                    created_at=day + timedelta(hours=slot * 4),
                )
            )
        day += timedelta(days=1)
    return rows


def _row(
    user_id: uuid.UUID,
    persona_id: uuid.UUID,
    content: str,
    *,
    kind: str,
    importance: float,
    people: list[str],
    created_at: datetime,
    occurred_on: date | None = None,
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "user_id": user_id,
        "persona_id": persona_id,
        "kind": kind,
        "content": content,
        "occurred_on": occurred_on,
        "people": people,
        "emotion": None,
        "importance": importance,
        "source": "auto",
        "sensitivity": "normal",
        "legacy_scope": "included",
        "conversation_id": None,
        "search_text": build_search_text(content, people),
        "created_at": created_at,
        "updated_at": created_at,
    }


@dataclass
class World:
    app: FastAPI
    client: httpx.AsyncClient
    headers: dict[str, str]
    user_id: uuid.UUID
    persona_id: uuid.UUID
    total: int


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[World]:
    """44 bin anılık dünya bir kez kurulur, modüldeki tüm testler onu kullanır."""
    app = await build_app(make_settings(tmp_path_factory.mktemp("forty_years")))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        headers = await login(client)
        seed = await client.post("/memories", json={"content": "İlk anı."}, headers=headers)
        assert seed.status_code == 201, seed.text
        async with app.state.session_factory() as db:
            first = await db.get(Memory, uuid.UUID(seed.json()["id"]))
            assert first is not None
            user_id, persona_id = first.user_id, first.persona_id
            rows = _noise_rows(user_id, persona_id)
            seen: set[str] = set()
            for n in NEEDLES:
                if n.content in seen:
                    continue
                seen.add(n.content)
                rows.append(
                    _row(
                        user_id,
                        persona_id,
                        n.content,
                        kind=n.kind,
                        importance=n.importance,
                        people=list(n.people),
                        created_at=datetime(n.year, 6, 15, 20, tzinfo=UTC),
                    )
                )
            for start in range(0, len(rows), 5000):
                await db.execute(insert(Memory), rows[start : start + 5000])
            await db.commit()
        yield World(app, client, headers, user_id, persona_id, total=len(rows) + 1)
    await app.state.engine.dispose()


async def _recall(world: World, question: str) -> list[str]:
    async with world.app.state.session_factory() as db:
        return await memory_retrieval.retrieve(
            db, user_id=world.user_id, persona_id=world.persona_id, query_text=question
        )


@pytest.mark.parametrize("needle", NEEDLES, ids=lambda n: f"{n.year}:{n.question[:30]}")
async def test_remembers_after_40_years(world: World, needle: Needle) -> None:
    lines = await _recall(world, needle.question)
    assert any(needle.content in line for line in lines), (
        f"{world.total} anı arasında {needle.year} yılındaki anı bulunamadı.\n"
        f"Soru: {needle.question}\nGelenler:\n" + "\n".join(lines)
    )


@pytest.mark.xfail(strict=True, reason="anlam araması (embedding) bağlanınca geçecek; ADR 0015")
async def test_remembers_by_meaning_not_just_words(world: World) -> None:
    lines = await _recall(world, SEMANTIC_NEEDLE.question)
    assert any(SEMANTIC_NEEDLE.content in line for line in lines)


async def test_recall_stays_fast_with_44k_memories(world: World) -> None:
    """Hedef (§4.4) Postgres'te p50 < 20 ms, p95 < 50 ms. Test SQLite'ta koşar ve paylaşımlı
    CI makinelerinde dalgalanır; bu yüzden sınır gevşek, ölçülen değer çıktıda yazılır."""
    durations: list[float] = []
    for _ in range(3):
        for needle in NEEDLES:
            started = time.perf_counter()
            await _recall(world, needle.question)
            durations.append((time.perf_counter() - started) * 1000)
    durations.sort()
    p50 = statistics.median(durations)
    p95 = durations[int(len(durations) * 0.95) - 1]
    print(f"\n{world.total} anıda arama: p50={p50:.1f} ms, p95={p95:.1f} ms")
    assert p95 < 250, f"p50={p50:.1f} ms, p95={p95:.1f} ms"


async def test_still_accepts_new_memories_in_year_40(world: World) -> None:
    r = await world.client.post(
        "/memories", json={"content": "Bugün 40. yılımızı kutladık."}, headers=world.headers
    )
    assert r.status_code == 201, f"{world.total} anıdan sonra yeni anı reddedildi: {r.text}"


async def test_memories_stay_isolated_per_user(world: World) -> None:
    async with world.app.state.session_factory() as db:
        lines = await memory_retrieval.retrieve(
            db, user_id=uuid.uuid4(), persona_id=world.persona_id, query_text="Karabaş"
        )
        count = len((await db.execute(select(Memory.id).limit(1))).all())
    assert lines == [] and count == 1


# --- yıl özetleri -------------------------------------------------------------------


class _EchoSummarizer:
    """Gerçek model yerine: o yılın en önemli anısını özet olarak geri verir.
    (Sıralama ve unutma mantığını test ediyoruz, modelin yazı kalitesini değil.)"""

    name = "echo"

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.calls += 1
        data = request.messages[0].content
        first = data.split("<memories>\n- [", 1)[1].split("] ", 1)[1].split("\n", 1)[0]
        yield TextDelta(f"Bu yılın en önemlisi: {first}")
        yield StreamEnd(stop_reason="end_turn")


async def test_life_overview_covers_all_40_years(world: World) -> None:
    summarizer = _EchoSummarizer()
    world.app.state.registry.register_llm("mock", summarizer)
    async with world.app.state.session_factory() as db:
        for year in range(START_YEAR, START_YEAR + YEARS):
            await memory_summary.summarize_year(
                db, world.app.state.registry, world.user_id, world.persona_id, year
            )
    assert summarizer.calls == YEARS

    started = time.perf_counter()
    async with world.app.state.session_factory() as db:
        recalled = await memory_retrieval.recall(
            db, user_id=world.user_id, persona_id=world.persona_id, query_text="Nasılsın?"
        )
    elapsed_ms = (time.perf_counter() - started) * 1000
    print(f"\nanı araması + 40 yıl özeti: {elapsed_ms:.1f} ms")

    years = [int(line.split(":", 1)[0]) for line in recalled.life]
    assert years == list(range(START_YEAR, START_YEAR + YEARS)), "40 yılın hepsi, sırayla"
    life = "\n".join(recalled.life)
    assert "Zeynep'le 2031 yazında Kaş'ta tanıştık" in life, "konu açılmasa da büyük olaylar"
    assert "Kızım Defne 2037 baharında doğdu" in life
    assert len(life) < YEARS * (memory_summary.MAX_SUMMARY_CHARS + 10), "prompt'a sığmalı"


async def test_life_overview_reaches_the_prompt(world: World) -> None:
    captured: list[LLMRequest] = []

    class _Recorder:
        name = "recorder"

        async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
            captured.append(request)
            yield TextDelta("tamam")
            yield StreamEnd(stop_reason="end_turn")

    world.app.state.registry.register_llm("mock", _Recorder())
    conv = (await world.client.post("/chat/conversations", json={}, headers=world.headers)).json()
    r = await world.client.post(
        f"/chat/conversations/{conv['id']}/messages",
        json={"content": "Karabaş'ı hatırlıyor musun?", "idempotency_key": "forty-years-1"},
        headers=world.headers,
    )
    assert r.status_code == 200
    system = "\n".join(block.text for block in captured[-1].system)
    assert "# The user's life so far" in system
    assert "Zeynep'le 2031" in system, "yıl özeti"
    assert "Karabaş'tı" in system, "mesajla ilgili 40 yıllık anı"


async def test_forgotten_memory_leaves_the_life_overview_too(world: World) -> None:
    """Bu test dünyayı değiştirir; dosyada en sonda kalmalı."""
    world.app.state.registry.register_llm("mock", _EchoSummarizer())
    async with world.app.state.session_factory() as db:
        zeynep = await db.scalar(select(Memory).where(Memory.content.like("Eşim Zeynep%")))
        assert zeynep is not None
        zeynep_id = zeynep.id
    r = await world.client.delete(f"/memories/{zeynep_id}", headers=world.headers)
    assert r.status_code == 204

    async with world.app.state.session_factory() as db:
        life = await memory_summary.life_overview(
            db, user_id=world.user_id, persona_id=world.persona_id
        )
        assert not any(line.startswith("2031:") for line in life), "özet hemen silinmeli"
        assert len(life) == YEARS - 1

    await drain(world.app.state.worker_context)  # yeniden üretim (ve diğer bekleyen işler)
    async with world.app.state.session_factory() as db:
        summary = await db.scalar(select(MemorySummary).where(MemorySummary.year == 2031))
        assert summary is not None, "o yılın kalan anılarından yeniden üretildi"
        assert "Kaş'ta tanıştık" not in summary.content, "unutulan anı özette yaşamamalı"
