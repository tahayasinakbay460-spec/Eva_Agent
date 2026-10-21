"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AppShell, initials } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { EvaPortrait } from "@/components/EvaPortrait";
import {
  ChatIcon,
  ChevronRight,
  CompassIcon,
  HeartIcon,
  InfinityIcon,
  LeafIcon,
  LockIcon,
  MicIcon,
  PlusIcon,
  ShieldIcon,
  TrashIcon,
  VideoIcon,
} from "@/components/icons";
import { MemoryThumb } from "@/components/memories/MemoryThumb";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { listMemories, type Memory, type User } from "@/lib/api/client";

const t = messages();

export default function HomePage() {
  const { state, signedIn, retry } = useSession();

  if (state.status === "loading") return <Splash />;
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status === "offline") return <Offline message={state.message} onRetry={retry} />;

  return (
    <AppShell user={state.user} width="wide">
      <Home user={state.user} />
    </AppShell>
  );
}

function Home({ user }: { user: User }) {
  const firstName = user.display_name.split(" ")[0];
  return (
    <main className="px-4 pb-6 pt-4 lg:px-8 lg:pt-6">
      <MobileHeader user={user} />
      <div className="lg:grid lg:grid-cols-[minmax(0,1fr)_300px] lg:gap-6">
        <div className="space-y-6">
          <Hero firstName={firstName} />
          <QuickRow />
          <Actions />
          <RecentMemories />
        </div>
        <aside className="mt-6 space-y-6 lg:mt-0">
          <ControlCard />
          <QuoteCard />
        </aside>
      </div>
    </main>
  );
}

/* ---------------------------------------------------------------- üst kısım */

function MobileHeader({ user }: { user: User }) {
  return (
    <header className="mb-4 flex items-start justify-between lg:hidden">
      <div>
        <div className="wordmark text-4xl leading-none">EVA</div>
        <div className="mt-1 font-script text-lg text-muted">{t.app.tagline}</div>
      </div>
      <Link
        href="/profil"
        aria-label={t.nav.profile}
        className="btn-primary flex h-10 w-10 items-center justify-center rounded-full text-sm font-semibold"
      >
        {initials(user.display_name)}
      </Link>
    </header>
  );
}

function Hero({ firstName }: { firstName: string }) {
  return (
    <section className="card-raised relative overflow-hidden">
      {/* Telefonda: büyük portre, altında EVA'nın karşılama balonu */}
      <div className="lg:hidden">
        <EvaPortrait className="h-[420px] w-full" />
        <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-bg-0 via-bg-0/80 to-transparent p-4 pt-24">
          <div className="rounded-2xl rounded-bl-sm border border-border bg-surface/90 p-4 backdrop-blur">
            <p className="font-semibold">
              {t.home.greeting} {firstName}!
            </p>
            <p className="mt-1 text-sm leading-relaxed text-muted">{t.home.evaIntro}</p>
          </div>
          <Link
            href="/chat"
            className="btn-primary glow-ring mt-4 flex w-full items-center justify-center gap-2 rounded-2xl py-3.5 font-semibold"
          >
            <ChatIcon size={20} /> {t.home.startChat}
          </Link>
        </div>
      </div>

      {/* Geniş ekranda: solda yazı, sağda portre */}
      <div className="hidden min-h-[300px] lg:flex">
        <div className="relative z-10 flex w-[55%] flex-col justify-center p-10">
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-muted">
            {t.home.heroKicker}
          </p>
          <h1 className="mt-3 font-serif text-4xl leading-tight">
            {t.home.greeting} {firstName},
            <br />
            {t.home.heroTitle}
          </h1>
          <p className="mt-3 text-muted">{t.home.heroBody}</p>
          <Link
            href="/chat"
            className="btn-primary mt-6 inline-flex w-fit items-center gap-2 rounded-xl px-5 py-3 font-semibold"
          >
            <ChatIcon size={18} /> {t.home.startChat}
          </Link>
        </div>
        <EvaPortrait className="absolute inset-y-0 right-0 w-[50%]" />
        <div className="pointer-events-none absolute inset-y-0 left-[45%] w-24 bg-gradient-to-r from-surface to-transparent" />
      </div>
    </section>
  );
}

function QuickRow() {
  const items = [
    { href: "/gorusme", label: t.home.quick.voice, Icon: MicIcon },
    { href: "/gorusme?mod=video", label: t.home.quick.video, Icon: VideoIcon },
    { href: "/anilar?yeni=1", label: t.home.quick.addMemory, Icon: PlusIcon },
  ];
  return (
    <ul className="grid grid-cols-3 gap-3 lg:hidden">
      {items.map(({ href, label, Icon }) => (
        <li key={label}>
          <Link href={href} className="card flex flex-col items-center gap-2 py-4 text-xs">
            <span className="rounded-full bg-surface-strong p-2.5 text-accent">
              <Icon size={20} />
            </span>
            {label}
          </Link>
        </li>
      ))}
    </ul>
  );
}

/* ---------------------------------------------------------------- ne yapmak istersin */

const MAIN_ACTIONS = [
  {
    href: "/chat",
    title: t.home.actions.chat,
    body: t.home.actions.chatBody,
    Icon: ChatIcon,
    tone: "from-indigo-400/40 to-purple-500/40",
  },
  {
    href: "/gorusme",
    title: t.home.actions.call,
    body: t.home.actions.callBody,
    Icon: MicIcon,
    tone: "from-amber-300/40 to-rose-400/40",
  },
  {
    href: "/anilar",
    title: t.home.actions.memories,
    body: t.home.actions.memoriesBody,
    Icon: HeartIcon,
    tone: "from-emerald-300/40 to-sky-400/40",
  },
];

const MORE_ACTIONS = [
  {
    href: "/kesfet",
    title: t.home.actions.characters,
    body: t.home.actions.charactersBody,
    Icon: CompassIcon,
  },
  {
    href: "/miras",
    title: t.home.actions.legacy,
    body: t.home.actions.legacyBody,
    Icon: InfinityIcon,
  },
];

function Actions() {
  return (
    <section className="card p-5 lg:p-6">
      <div className="flex items-center gap-3">
        <span className="btn-primary flex h-10 w-10 items-center justify-center rounded-full">
          <ChatIcon size={18} />
        </span>
        <div>
          <h2 className="font-serif text-xl font-semibold lg:text-2xl">{t.home.whoTitle}</h2>
          <p className="text-sm text-muted">{t.home.whoBody}</p>
        </div>
      </div>

      <ul className="mt-5 grid gap-3 lg:grid-cols-3 lg:gap-4">
        {MAIN_ACTIONS.map(({ href, title, body, Icon, tone }) => (
          <li key={href}>
            <Link
              href={href}
              className="flex items-center gap-3 rounded-2xl border border-border bg-bg-1 p-3 transition-colors hover:bg-surface-strong lg:block lg:p-0"
            >
              <span
                className={`flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br text-text lg:h-28 lg:w-full lg:rounded-b-none lg:rounded-t-2xl ${tone}`}
              >
                <Icon size={24} />
              </span>
              <span className="min-w-0 flex-1 lg:block lg:p-4">
                <span className="block font-semibold lg:font-serif lg:text-lg">{title}</span>
                <span className="block text-xs text-muted lg:mt-1 lg:text-sm">{body}</span>
              </span>
              <ChevronRight size={18} className="text-muted lg:hidden" />
            </Link>
          </li>
        ))}
      </ul>

      <ul className="mt-3 grid gap-3 lg:mt-4 lg:grid-cols-2 lg:gap-4">
        {MORE_ACTIONS.map(({ href, title, body, Icon }) => (
          <li key={href}>
            <Link
              href={href}
              className="flex items-center gap-3 rounded-2xl border border-border bg-bg-1 p-3 transition-colors hover:bg-surface-strong"
            >
              <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-surface-strong text-accent">
                <Icon size={22} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block font-semibold">{title}</span>
                <span className="block text-xs text-muted">{body}</span>
              </span>
              <ChevronRight size={18} className="text-muted" />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/* ---------------------------------------------------------------- son anılar */

function RecentMemories() {
  const [items, setItems] = useState<Memory[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    listMemories("episode")
      .then((list) => {
        if (!cancelled) setItems(list.slice(0, 3));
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
        <h2 className="flex items-center gap-2 font-serif text-xl font-semibold">
          <HeartIcon size={18} className="text-accent" /> {t.home.recentMemories}
        </h2>
        <Link href="/anilar" className="flex items-center gap-1 text-xs font-semibold text-muted">
          {t.home.seeAll} <ChevronRight size={14} />
        </Link>
      </div>
      {items !== null && items.length === 0 && (
        <p className="card p-4 text-sm text-muted">{t.home.noMemories}</p>
      )}
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {items?.map((m) => (
          <li key={m.id}>
            <Link
              href="/anilar"
              className="card flex items-center gap-3 p-3 sm:block sm:overflow-hidden sm:p-0"
            >
              <MemoryThumb
                memory={m}
                className="h-14 w-14 rounded-xl sm:h-24 sm:w-full sm:rounded-none"
              />
              <span className="min-w-0 flex-1 sm:block sm:p-3">
                <span className="line-clamp-2 text-sm font-medium">{m.content}</span>
                {m.occurred_on && (
                  <span className="mt-1 block text-xs text-muted">{formatDate(m.occurred_on)}</span>
                )}
              </span>
            </Link>
          </li>
        ))}
        {items !== null && (
          <li>
            <Link
              href="/anilar?yeni=1"
              className="flex h-full min-h-[64px] items-center justify-center gap-3 rounded-[20px] border border-dashed border-border bg-bg-1 p-3 text-center sm:flex-col sm:gap-1"
            >
              <span className="rounded-full bg-surface-strong p-2 text-accent">
                <PlusIcon size={20} />
              </span>
              <span>
                <span className="block text-sm font-semibold">{t.home.newMemory}</span>
                <span className="block text-xs text-muted">{t.home.newMemoryBody}</span>
              </span>
            </Link>
          </li>
        )}
      </ul>
    </section>
  );
}

/* ---------------------------------------------------------------- sağ sütun */

function ControlCard() {
  const items = [
    { text: t.home.controlItems.encrypted, Icon: LockIcon },
    { text: t.home.controlItems.consent, Icon: ShieldIcon },
    { text: t.home.controlItems.delete, Icon: TrashIcon },
  ];
  return (
    <section className="card p-5">
      <p className="flex items-center gap-2 text-xs text-muted">
        <LockIcon size={14} /> {t.home.controlKicker}
      </p>
      <h2 className="mt-2 font-serif text-xl font-semibold">{t.home.controlTitle}</h2>
      <p className="mt-1 text-sm text-muted">{t.home.controlBody}</p>
      <ul className="mt-4 space-y-3">
        {items.map(({ text, Icon }) => (
          <li key={text} className="flex items-center gap-3 text-sm">
            <span className="rounded-full border border-border p-1.5 text-muted">
              <Icon size={16} />
            </span>
            {text}
          </li>
        ))}
      </ul>
      <Link
        href="/profil"
        className="mt-5 flex items-center justify-between rounded-xl border border-border px-3 py-2.5 text-sm font-semibold"
      >
        {t.home.controlLink} <ChevronRight size={16} className="text-muted" />
      </Link>
    </section>
  );
}

function QuoteCard() {
  const quote = t.quotes[dayOfYear() % t.quotes.length];
  return (
    <section className="card-raised relative overflow-hidden p-6">
      <div className="absolute inset-0 opacity-70" style={{ background: "var(--hero-glow)" }} />
      <div className="relative">
        <p className="text-xs font-semibold uppercase tracking-[0.2em] text-muted">
          {t.home.dailyMessage}
        </p>
        <p className="mt-4 font-serif text-2xl italic leading-snug">“{quote}”</p>
        <LeafIcon size={18} className="mt-4 text-amber" />
      </div>
    </section>
  );
}

/* ---------------------------------------------------------------- durum ekranları */

function Splash() {
  return (
    <main className="flex min-h-dvh items-center justify-center">
      <div className="wordmark animate-pulse text-5xl">EVA</div>
    </main>
  );
}

function Offline({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
      <div className="wordmark text-4xl">EVA</div>
      <p className="text-sm text-muted">{t.chat.errorRetryable}</p>
      <code className="max-w-full truncate text-[10px] text-muted/60">{message}</code>
      <button onClick={onRetry} className="btn-primary rounded-xl px-5 py-2 text-sm font-semibold">
        ↻
      </button>
    </main>
  );
}

function formatDate(iso: string): string {
  return new Date(`${iso}T12:00:00`).toLocaleDateString("tr-TR", {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

function dayOfYear(): number {
  const now = new Date();
  const start = new Date(now.getFullYear(), 0, 0);
  return Math.floor((now.getTime() - start.getTime()) / 86_400_000);
}
