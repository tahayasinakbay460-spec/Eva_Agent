"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AppShell, initials } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { CardSkeletons, CharacterCard, CreateCard } from "@/components/characters/CharacterCard";
import { CharacterInfoSheet } from "@/components/characters/CharacterInfoSheet";
import { ChatIcon, ChevronRight, GearIcon, InfinityIcon } from "@/components/icons";
import { MemoryThumb } from "@/components/memories/MemoryThumb";
import { ComingSoonSheet, InviteSheet, StatsCard } from "@/components/profile/StatsCard";
import { UnderlineTabs } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  chatHistory,
  getBillingSummary,
  listCharacters,
  listMemories,
  type BillingSummary,
  type Character,
  type HistoryItem,
  type Memory,
  type User,
} from "@/lib/api/client";
import { minutes, planName } from "@/lib/billing";

const t = messages();
const ty = t.you;

export default function Page() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <You user={state.user} />
    </AppShell>
  );
}

type Tab = "created" | "saved" | "chats";
type Sheet = "publicProfile" | "tasks" | "invite" | null;

const TABS: readonly { key: Tab; label: string }[] = [
  { key: "created", label: ty.tabs.created },
  { key: "saved", label: ty.tabs.saved },
  { key: "chats", label: ty.tabs.chats },
];

/** Kalan sesli + görüntülü dakikaların toplamı; admin için "Sınırsız". */
function creditsLabel(summary: BillingSummary): string {
  if (summary.unlimited) return ty.unlimited;
  const left = minutes(summary.voice.remaining_s + summary.video.remaining_s);
  return ty.creditsValue.replace("{n}", String(left));
}

/**
 * "Sen" ekranı: büyük avatar, ad, plan çipi, özet kartı (Krediler / Görevler / Davet et),
 * Anılar ve Miras satırları, altında Oluşturulanlar / Kaydedilenler / Sohbetler sekmeleri.
 * Ayarlar (tema, cihazlar, hesap, ses-yüz, çıkış) sağ üstteki dişlide: /profil/ayarlar.
 */
function You({ user }: { user: User }) {
  const [summary, setSummary] = useState<BillingSummary | null>(null);
  const [memories, setMemories] = useState<Memory[] | null>(null);
  const [characters, setCharacters] = useState<Character[] | null>(null);
  const [chats, setChats] = useState<HistoryItem[] | null>(null);
  const [tab, setTab] = useState<Tab>("created");
  const [sheet, setSheet] = useState<Sheet>(null);
  const [info, setInfo] = useState<Character | null>(null);

  useEffect(() => {
    let cancelled = false;
    getBillingSummary()
      .then((s) => {
        if (!cancelled) setSummary(s);
      })
      .catch(() => undefined);
    listMemories()
      .then((list) => {
        if (!cancelled) setMemories(list);
      })
      .catch(() => {
        if (!cancelled) setMemories([]);
      });
    listCharacters("mine")
      .then((list) => {
        if (!cancelled) setCharacters(list);
      })
      .catch(() => {
        if (!cancelled) setCharacters([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Sohbet listesi yalnızca o sekme açılınca yüklenir.
  useEffect(() => {
    if (tab !== "chats" || chats !== null) return;
    let cancelled = false;
    chatHistory()
      .then((list) => {
        if (!cancelled) setChats(list);
      })
      .catch(() => {
        if (!cancelled) setChats([]);
      });
    return () => {
      cancelled = true;
    };
  }, [tab, chats]);

  return (
    <main className="flex-1 px-4 pb-6 pt-4 lg:px-6 lg:pt-8">
      <header className="flex items-center justify-between">
        <h1 className="font-serif text-xl font-semibold lg:text-3xl">{ty.title}</h1>
        <Link
          href="/profil/ayarlar"
          aria-label={ty.settings}
          title={ty.settings}
          className="flex h-10 w-10 items-center justify-center rounded-full border border-border bg-surface hover:bg-surface-strong"
        >
          <GearIcon size={20} />
        </Link>
      </header>

      <section className="mt-2 flex flex-col items-center text-center">
        <span className="glow-ring btn-primary flex h-24 w-24 items-center justify-center rounded-full font-serif text-3xl font-semibold">
          {initials(user.display_name)}
        </span>
        <p className="mt-4 max-w-full truncate font-serif text-2xl font-semibold">
          {user.display_name}
        </p>
        <Link
          href="/planlar"
          className="mt-2 inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-3 py-1 text-xs font-semibold"
        >
          {summary && <span className="text-accent">{planName(summary.plan_key)}</span>}
          {summary && <span className="text-muted">·</span>}
          {ty.seePlans}
          <ChevronRight size={14} className="text-muted" />
        </Link>
        <button
          type="button"
          onClick={() => setSheet("publicProfile")}
          className="mt-4 w-full max-w-xs rounded-full bg-surface-strong py-2.5 text-sm font-semibold hover:bg-surface"
        >
          {ty.editPublicProfile}
        </button>
      </section>

      <div className="mt-6">
        <StatsCard
          credits={summary ? creditsLabel(summary) : null}
          onTasks={() => setSheet("tasks")}
          onInvite={() => setSheet("invite")}
        />
      </div>

      <div className="card mt-3 divide-y divide-border overflow-hidden">
        <Link href="/anilar" className="flex items-center gap-3 p-4 hover:bg-surface-strong">
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">{ty.memories}</span>
            <span className="block text-xs text-muted">
              {memories === null
                ? " "
                : memories.length === 0
                  ? ty.memoriesEmpty
                  : ty.memoriesCount.replace("{n}", String(memories.length))}
            </span>
          </span>
          <span className="flex -space-x-2">
            {memories?.slice(0, 4).map((m) => (
              <MemoryThumb
                key={m.id}
                memory={m}
                className="h-9 w-9 rounded-xl ring-2 ring-[var(--surface)]"
              />
            ))}
          </span>
          <ChevronRight size={18} className="text-muted" />
        </Link>
        <Link href="/miras" className="flex items-center gap-3 p-4 hover:bg-surface-strong">
          <span className="rounded-full bg-surface-strong p-2 text-accent">
            <InfinityIcon size={18} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">{ty.legacy}</span>
            <span className="block text-xs text-muted">{ty.legacyBody}</span>
          </span>
          <ChevronRight size={18} className="text-muted" />
        </Link>
      </div>

      <div className="mt-6">
        <UnderlineTabs tabs={TABS} value={tab} onChange={setTab} label={ty.tabsLabel} />
      </div>

      {tab === "created" && (
        <ul className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3">
          {characters === null ? (
            <CardSkeletons count={2} />
          ) : (
            characters.map((c) => (
              <li key={c.id}>
                <CharacterCard character={c} onInfo={() => setInfo(c)} />
              </li>
            ))
          )}
          <li>
            <CreateCard label={ty.newCharacter} />
          </li>
        </ul>
      )}

      {tab === "saved" && <p className="pt-10 text-center text-sm text-muted">{ty.savedEmpty}</p>}

      {tab === "chats" && <Chats items={chats} />}

      {sheet === "publicProfile" && (
        <ComingSoonSheet
          title={ty.publicProfileTitle}
          body={ty.publicProfileBody}
          onClose={() => setSheet(null)}
        />
      )}
      {sheet === "tasks" && (
        <ComingSoonSheet title={ty.tasks} body={ty.tasksBody} onClose={() => setSheet(null)} />
      )}
      {sheet === "invite" && <InviteSheet onClose={() => setSheet(null)} />}

      {info && (
        <CharacterInfoSheet
          character={info}
          onClose={() => setInfo(null)}
          onDeleted={(id) => {
            setInfo(null);
            setCharacters((list) => list?.filter((c) => c.id !== id) ?? null);
          }}
        />
      )}
    </main>
  );
}

function Chats({ items }: { items: HistoryItem[] | null }) {
  if (items === null)
    return <div aria-hidden className="mt-4 h-40 animate-pulse rounded-[20px] bg-surface-strong" />;
  if (items.length === 0)
    return <p className="pt-10 text-center text-sm text-muted">{t.history.empty}</p>;
  return (
    <div className="mt-4 space-y-3">
      <ul className="card divide-y divide-border overflow-hidden">
        {items.slice(0, 8).map((item) => (
          <li key={item.id}>
            <Link
              href={chatHref(item)}
              className="flex items-center gap-3 p-4 hover:bg-surface-strong"
            >
              <span className="rounded-full bg-surface-strong p-2 text-accent">
                <ChatIcon size={18} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate font-semibold">{item.persona_name}</span>
                <span className="block truncate text-sm text-muted">{item.preview}</span>
              </span>
              <ChevronRight size={18} className="text-muted" />
            </Link>
          </li>
        ))}
      </ul>
      <Link href="/chat/gecmis" className="block text-center text-sm font-semibold text-accent">
        {ty.allChats}
      </Link>
    </div>
  );
}

function chatHref(item: HistoryItem): string {
  const params = new URLSearchParams({ sohbet: item.id });
  if (item.persona_type === "character") params.set("karakter", item.persona_id);
  if (item.persona_type === "legacy") params.set("miras", item.persona_id);
  return `/chat?${params}`;
}
