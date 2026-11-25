"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { AppShell, initials } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { EvaAura } from "@/components/EvaPortrait";
import { FriendshipCard } from "@/components/FriendshipCard";
import {
  ChevronRight,
  CompassIcon,
  HeartIcon,
  InfinityIcon,
  LockIcon,
  MicIcon,
  PlusIcon,
  SendIcon,
  VideoIcon,
} from "@/components/icons";
import { MemoryThumb } from "@/components/memories/MemoryThumb";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { listMemories, type Memory, type User } from "@/lib/api/client";

const t = messages();

/** Ana sayfa = EVA ile buluşma noktası: ortada EVA'nın aurası, selamı ve doğrudan yazma kutusu. */
export default function HomePage() {
  const { state, signedIn, retry } = useSession();

  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;

  return (
    <AppShell user={state.user} width="wide">
      <Home user={state.user} />
    </AppShell>
  );
}

function Home({ user }: { user: User }) {
  const firstName = user.display_name.split(" ")[0];
  return (
    <main className="px-4 pb-4 pt-4 lg:px-8 lg:pt-8">
      <MobileHeader user={user} />
      <div className="lg:grid lg:grid-cols-[minmax(0,1fr)_340px] lg:gap-8">
        <Hero firstName={firstName} />
        <aside className="mt-8 space-y-6 lg:mt-0">
          <h2 className="font-serif text-xl font-semibold">{t.home.together}</h2>
          <FriendshipCard />
          <RecentMemories />
        </aside>
      </div>
      <Explore />
      <Link
        href="/profil"
        className="mt-8 flex items-center justify-center gap-2 text-xs text-muted hover:text-text"
      >
        <LockIcon size={14} /> {t.home.privacyLine}
      </Link>
    </main>
  );
}

function MobileHeader({ user }: { user: User }) {
  return (
    <header className="flex items-center justify-between lg:hidden">
      <span className="wordmark text-2xl leading-none">EVA</span>
      <Link
        href="/profil"
        aria-label={t.nav.profile}
        className="flex h-10 w-10 items-center justify-center rounded-full border border-border bg-surface text-sm font-semibold"
      >
        {initials(user.display_name)}
      </Link>
    </header>
  );
}

/* ---------------------------------------------------------------- EVA */

function greeting(): string {
  const hour = new Date().getHours();
  if (hour >= 5 && hour < 12) return t.home.greetings.morning;
  if (hour >= 12 && hour < 18) return t.home.greetings.afternoon;
  if (hour >= 18 && hour < 24) return t.home.greetings.evening;
  return t.home.greetings.night;
}

function Hero({ firstName }: { firstName: string }) {
  const router = useRouter();
  const [draft, setDraft] = useState("");
  const [typing, setTyping] = useState(false);

  // Yazılan ilk mesaj sohbet ekranına taşınır ve orada gönderilir (?yaz=...).
  function open(text: string) {
    const clean = text.trim();
    if (!clean) return;
    router.push(`/chat?yaz=${encodeURIComponent(clean)}`);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    open(draft);
  }

  return (
    <section className="relative flex flex-col items-center rounded-[32px] lg:overflow-hidden px-2 pb-6 pt-10 text-center lg:border lg:border-border lg:bg-surface lg:px-10 lg:pt-14">
      <div
        className="pointer-events-none absolute -inset-x-4 inset-y-0 lg:inset-0"
        style={{ background: "var(--hero-glow)" }}
      />
      <EvaAura speaking={typing} className="rise h-40 w-40 lg:h-48 lg:w-48" />

      <h1 className="rise relative mt-8 font-serif text-4xl font-semibold leading-tight lg:text-5xl">
        <span className="text-glow">
          {greeting()}, {firstName}
        </span>
      </h1>
      <p
        className="rise relative mt-3 max-w-md text-[15px] text-muted"
        style={{ animationDelay: "80ms" }}
      >
        {t.home.evaPrompt}
      </p>

      <form
        onSubmit={submit}
        className="rise relative mt-7 w-full max-w-xl"
        style={{ animationDelay: "140ms" }}
      >
        <div className="flex items-center gap-2 rounded-full border border-border bg-bg-1 p-1.5 pl-5 shadow-[var(--shadow)] focus-within:border-accent">
          <input
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
              setTyping(e.target.value.length > 0);
            }}
            placeholder={t.home.composerPlaceholder}
            maxLength={4000}
            aria-label={t.home.composerPlaceholder}
            className="min-w-0 flex-1 bg-transparent py-2.5 text-[15px] outline-none placeholder:text-muted"
          />
          <button
            type="submit"
            disabled={draft.trim().length === 0}
            aria-label={t.chat.send}
            className="btn-primary flex h-11 w-11 shrink-0 items-center justify-center rounded-full transition-opacity disabled:opacity-40"
          >
            <SendIcon size={18} />
          </button>
        </div>
      </form>

      <ul
        className="rise relative mt-4 flex flex-wrap justify-center gap-2"
        style={{ animationDelay: "200ms" }}
      >
        {t.chat.starters.map((starter) => (
          <li key={starter}>
            <button
              type="button"
              onClick={() => open(starter)}
              className="rounded-full border border-border bg-surface/70 px-4 py-2 text-sm text-muted transition-colors hover:border-accent/50 hover:text-text"
            >
              {starter}
            </button>
          </li>
        ))}
      </ul>

      <div
        className="rise relative mt-7 flex items-center gap-3"
        style={{ animationDelay: "260ms" }}
      >
        <CallButton href="/gorusme" label={t.home.quick.voice} Icon={MicIcon} />
        <CallButton href="/gorusme?mod=video" label={t.home.quick.video} Icon={VideoIcon} />
      </div>
      <p className="relative mt-5 text-[11px] text-muted/80">{t.app.aiBadge}</p>
    </section>
  );
}

function CallButton({ href, label, Icon }: { href: string; label: string; Icon: typeof MicIcon }) {
  return (
    <Link
      href={href}
      className="flex items-center gap-2 rounded-full border border-border bg-surface px-5 py-3 text-sm font-semibold transition-colors hover:bg-surface-strong"
    >
      <Icon size={18} className="text-accent" /> {label}
    </Link>
  );
}

/* ---------------------------------------------------------------- birlikte */

function RecentMemories() {
  const [items, setItems] = useState<Memory[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    listMemories("episode")
      .then((list) => {
        if (!cancelled) setItems(list.slice(0, 4));
      })
      .catch(() => {
        if (!cancelled) setItems([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <section>
      <div className="mb-3 flex items-center justify-between">
        <h3 className="flex items-center gap-2 text-sm font-semibold">
          <HeartIcon size={16} className="text-accent" /> {t.home.recentMemories}
        </h3>
        <Link href="/anilar" className="flex items-center gap-1 text-xs text-muted hover:text-text">
          {t.home.seeAll} <ChevronRight size={14} />
        </Link>
      </div>
      {/* Telefonda yatay kayan şerit, geniş ekranda alt alta liste. */}
      <ul className="no-scrollbar -mx-4 flex snap-x gap-3 overflow-x-auto px-4 pb-1 lg:mx-0 lg:flex-col lg:overflow-visible lg:px-0">
        {items?.map((m) => (
          <li key={m.id} className="w-56 shrink-0 snap-start lg:w-auto">
            <Link
              href="/anilar"
              className="card flex h-full items-center gap-3 p-3 transition-colors hover:bg-surface-strong"
            >
              <MemoryThumb memory={m} className="h-12 w-12 rounded-2xl" />
              <span className="min-w-0 flex-1">
                <span className="line-clamp-2 text-sm">{m.content}</span>
                {m.occurred_on && (
                  <span className="mt-0.5 block text-xs text-muted">
                    {formatDate(m.occurred_on)}
                  </span>
                )}
              </span>
            </Link>
          </li>
        ))}
        {items !== null && (
          <li className="w-56 shrink-0 snap-start lg:w-auto">
            <Link
              href="/anilar?yeni=1"
              className="flex h-full items-center gap-3 rounded-[20px] border border-dashed border-border p-3 text-left transition-colors hover:border-accent/50"
            >
              <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl bg-surface-strong text-accent">
                <PlusIcon size={20} />
              </span>
              <span>
                <span className="block text-sm font-semibold">{t.home.newMemory}</span>
                <span className="block text-xs text-muted">
                  {items.length === 0 ? t.home.noMemories : t.home.newMemoryBody}
                </span>
              </span>
            </Link>
          </li>
        )}
      </ul>
    </section>
  );
}

/* ---------------------------------------------------------------- keşfet */

const EXPLORE = [
  {
    href: "/kesfet",
    title: t.home.actions.characters,
    body: t.home.actions.charactersBody,
    Icon: CompassIcon,
    glow: "from-amber-400/25",
  },
  {
    href: "/miras",
    title: t.home.actions.legacy,
    body: t.home.actions.legacyBody,
    Icon: InfinityIcon,
    glow: "from-violet-500/25",
  },
  {
    href: "/anilar",
    title: t.home.actions.memories,
    body: t.home.actions.memoriesBody,
    Icon: HeartIcon,
    glow: "from-rose-500/25",
  },
];

function Explore() {
  return (
    <section className="mt-10">
      <h2 className="mb-3 font-serif text-xl font-semibold">{t.home.explore}</h2>
      <ul className="grid gap-3 sm:grid-cols-3">
        {EXPLORE.map(({ href, title, body, Icon, glow }) => (
          <li key={href}>
            <Link
              href={href}
              className={`group relative flex h-full items-center gap-4 overflow-hidden rounded-[24px] border border-border bg-gradient-to-br ${glow} to-transparent p-4 transition-colors hover:border-accent/40 sm:flex-col sm:items-start sm:p-5`}
            >
              <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-surface text-accent">
                <Icon size={22} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block font-serif text-lg font-semibold">{title}</span>
                <span className="mt-0.5 block text-sm text-muted">{body}</span>
              </span>
              <ChevronRight
                size={18}
                className="text-muted transition-transform group-hover:translate-x-0.5 sm:hidden"
              />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function formatDate(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString("tr-TR", {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}
