"use client";

import { useEffect, useMemo, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import {
  CardSkeletons,
  CharacterCard,
  CreateCard,
  PortraitCard,
} from "@/components/characters/CharacterCard";
import { CharacterInfoSheet } from "@/components/characters/CharacterInfoSheet";
import { BookmarkIcon, CoinIcon, FilterIcon, SearchIcon } from "@/components/icons";
import { Checkbox, ErrorText, IconButton, Sheet, UnderlineTabs } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  listCharacters,
  listSharedLegacies,
  type Character,
  type SharedLegacy,
} from "@/lib/api/client";

const t = messages();
const te = t.explore;

export default function ExplorePage() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user} width="wide">
      <Explore />
    </AppShell>
  );
}

type Tab = "saved" | "forYou" | "rising" | "newest" | "market";
type TimeFilter = "all" | "aware_of_present" | "in_era";

const TABS: readonly { key: Tab; label: string }[] = [
  { key: "saved", label: te.tabs.saved },
  { key: "forYou", label: te.tabs.forYou },
  { key: "rising", label: te.tabs.rising },
  { key: "newest", label: te.tabs.newest },
  { key: "market", label: te.tabs.market },
];

/**
 * Keşfet (Karakter Stüdyosu, Faz 4): dikey kartlardan oluşan iki sütunlu ızgara.
 * Sekmeler yalnızca API'nin verdiği alanlarla çalışır (sayaç ya da kaydetme verisi henüz yok):
 * - Sana Özel: seninle paylaşılan Miras personaları + senin karakterlerin + herkese açıklar
 * - Yükselen: hazır (öne çıkan) karakterler
 * - En yeni: hazır olmayan herkese açık karakterler (API zaten en yeniden eskiye sıralar)
 * - Kaydedilenler: kaydetme özelliği gelene kadar boş durum
 * - Pazar: Karakter Pazarı (kullanıcıların ve onaylı ünlülerin karakterleri), yakında; şimdilik tanıtım
 */
function Explore() {
  const [tab, setTab] = useState<Tab>("forYou");
  const [publicList, setPublicList] = useState<Character[] | null>(null);
  const [mine, setMine] = useState<Character[]>([]);
  // Başkalarının seninle paylaştığı Miras personaları (anahtarla açılmış, hâlâ açık olanlar).
  const [shared, setShared] = useState<SharedLegacy[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [filterOpen, setFilterOpen] = useState(false);
  const [time, setTime] = useState<TimeFilter>("all");
  const [faceOnly, setFaceOnly] = useState(false);
  const [info, setInfo] = useState<Character | null>(null);

  useEffect(() => {
    let cancelled = false;
    listCharacters("public")
      .then((list) => {
        if (!cancelled) setPublicList(list);
      })
      .catch(() => {
        if (!cancelled) setError(t.characters.loadError);
      });
    listCharacters("mine")
      .then((list) => {
        if (!cancelled) setMine(list);
      })
      .catch(() => undefined);
    listSharedLegacies()
      .then((list) => {
        if (!cancelled) setShared(list.filter((s) => s.status === "active"));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  const filtersOn = time !== "all" || faceOnly;

  const visible = useMemo(() => {
    if (!publicList) return null;
    let list: Character[];
    if (tab === "saved" || tab === "market") list = [];
    else if (tab === "rising") list = publicList.filter((c) => c.builtin);
    else if (tab === "newest") list = publicList.filter((c) => !c.builtin);
    else {
      // Kendi karakterlerin önce; admin'in herkese açtığı kendi karakteri iki listede de olabilir.
      const ids = new Set(mine.map((c) => c.id));
      list = [...mine, ...publicList.filter((c) => !ids.has(c.id))];
    }
    const q = query.trim().toLocaleLowerCase(t.locale);
    return list.filter(
      (c) =>
        (time === "all" || c.time_awareness === time) &&
        (!faceOnly || c.has_face || Boolean(c.catalog_avatar)) &&
        (!q ||
          c.name.toLocaleLowerCase(t.locale).includes(q) ||
          c.identity.toLocaleLowerCase(t.locale).includes(q)),
    );
  }, [publicList, mine, tab, query, time, faceOnly]);

  // Paylaşılan Miras personaları yalnızca Sana Özel'de, arama/filtre yokken görünür.
  const showShared = tab === "forYou" && !query.trim() && !filtersOn && shared.length > 0;

  function removed(id: string) {
    setInfo(null);
    setMine((list) => list.filter((c) => c.id !== id));
    setPublicList((list) => list?.filter((c) => c.id !== id) ?? null);
  }

  return (
    <main className="flex-1 px-4 pb-6 pt-5 lg:px-8 lg:pt-8">
      <header className="flex items-center justify-between gap-3">
        <h1 className="font-serif text-[34px] font-semibold leading-none lg:text-4xl">
          {te.title}
        </h1>
        <div className="flex gap-2">
          <IconButton
            label={te.search}
            active={searchOpen}
            onClick={() => {
              setSearchOpen((open) => !open);
              setQuery("");
            }}
          >
            <SearchIcon size={20} />
          </IconButton>
          <IconButton label={te.filter} active={filtersOn} onClick={() => setFilterOpen(true)}>
            <FilterIcon size={20} />
          </IconButton>
        </div>
      </header>

      {searchOpen && (
        <input
          type="search"
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={te.searchPlaceholder}
          aria-label={te.searchPlaceholder}
          maxLength={80}
          className="sheet-in mt-4 w-full rounded-full border border-border bg-surface px-5 py-3 text-[15px] outline-none focus:border-accent"
        />
      )}

      <div className="mt-5">
        <UnderlineTabs tabs={TABS} value={tab} onChange={setTab} label={te.tabsLabel} />
      </div>

      {error && (
        <div className="mt-4">
          <ErrorText>{error}</ErrorText>
        </div>
      )}

      {tab === "market" ? (
        <MarketSoon />
      ) : tab === "saved" ? (
        <div className="flex flex-col items-center px-6 pt-16 text-center">
          <span className="flex h-14 w-14 items-center justify-center rounded-full bg-surface-strong text-accent">
            <BookmarkIcon size={24} />
          </span>
          <p className="mt-4 font-serif text-lg font-semibold">{te.savedEmptyTitle}</p>
          <p className="mt-1 max-w-xs text-sm text-muted">{te.savedEmptyBody}</p>
        </div>
      ) : (
        <ul className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 lg:gap-4">
          {showShared &&
            shared.map((s) => (
              <li key={s.access_id}>
                <PortraitCard
                  href={`/chat?miras=${s.persona_id}`}
                  title={s.owner_name}
                  description={t.characters.sharedBadge}
                  tags={[te.tags.legacy]}
                  image={
                    <span className="portrait-placeholder flex h-full w-full items-center justify-center pb-[35%] font-serif text-6xl font-semibold text-white/85">
                      {s.owner_name.slice(0, 1).toUpperCase()}
                    </span>
                  }
                />
              </li>
            ))}
          {visible === null && !error && <CardSkeletons />}
          {visible?.map((c) => (
            <li key={c.id}>
              <CharacterCard character={c} onInfo={() => setInfo(c)} />
            </li>
          ))}
          {tab === "forYou" && visible !== null && (
            <li>
              <CreateCard label={te.createCta} />
            </li>
          )}
        </ul>
      )}

      {tab !== "saved" && tab !== "market" && visible !== null && visible.length === 0 && (
        <p className="pt-8 text-center text-sm text-muted">
          {query.trim() || filtersOn
            ? te.noMatch
            : tab === "rising"
              ? te.risingEmpty
              : tab === "newest"
                ? te.newestEmpty
                : t.characters.empty}
        </p>
      )}

      {filterOpen && (
        <Sheet title={te.filter} onClose={() => setFilterOpen(false)}>
          <div className="space-y-5">
            <section className="space-y-2">
              <h3 className="text-sm text-muted">{te.filterTime}</h3>
              <div className="flex flex-wrap gap-2" role="radiogroup" aria-label={te.filterTime}>
                {(
                  [
                    ["all", te.filterAll],
                    ["aware_of_present", te.filterPresent],
                    ["in_era", te.filterEra],
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    role="radio"
                    aria-checked={time === value}
                    onClick={() => setTime(value)}
                    className={`rounded-full border px-3.5 py-2 text-sm ${
                      time === value ? "border-accent bg-accent/15 font-semibold" : "border-border"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </section>
            <Checkbox checked={faceOnly} onChange={setFaceOnly}>
              {te.filterWithFace}
            </Checkbox>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => {
                  setTime("all");
                  setFaceOnly(false);
                }}
                className="rounded-2xl border border-border py-3 text-sm font-semibold text-muted"
              >
                {te.filterReset}
              </button>
              <button
                type="button"
                onClick={() => setFilterOpen(false)}
                className="btn-primary rounded-2xl py-3 text-sm font-semibold"
              >
                {te.filterShow}
              </button>
            </div>
          </div>
        </Sheet>
      )}

      {info && (
        <CharacterInfoSheet character={info} onClose={() => setInfo(null)} onDeleted={removed} />
      )}
    </main>
  );
}

/** Karakter Pazarı henüz yok: ne geleceğini anlatan tanıtım (buton yok, sahte işlem yok). */
function MarketSoon() {
  return (
    <section className="mx-auto flex max-w-md flex-col items-center px-4 pt-12 text-center">
      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-surface-strong text-accent">
        <CoinIcon size={26} />
      </span>
      <span className="mt-4 rounded-full bg-accent/15 px-3 py-1 text-xs font-semibold uppercase tracking-wide text-accent">
        {te.marketBadge}
      </span>
      <h2 className="mt-3 font-serif text-2xl font-semibold">{te.marketTitle}</h2>
      <p className="mt-2 text-[15px] text-muted">{te.marketBody}</p>
      <ul className="mt-6 w-full space-y-2.5 text-left">
        {te.marketPoints.map((point) => (
          <li
            key={point}
            className="rounded-2xl border border-border bg-surface px-4 py-3 text-sm leading-snug"
          >
            {point}
          </li>
        ))}
      </ul>
    </section>
  );
}
