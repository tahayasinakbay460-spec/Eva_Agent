"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ComponentType, type FormEvent } from "react";
import { AppShell } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { EvaFace } from "@/components/EvaPortrait";
import { MediaPicker } from "@/components/MediaPicker";
import { SessionFallback } from "@/components/SessionFallback";
import {
  ChevronRight,
  DotsIcon,
  HeartIcon,
  HistoryIcon,
  MicIcon,
  SendIcon,
  SparkIcon,
} from "@/components/icons";
import { Sheet } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import type { User } from "@/lib/api/client";

const t = messages();
const th = t.evaHome;

/**
 * Ana sayfa = EVA'nın kendisi: ortada yüzü, altında "Konuş" (sesli/görüntülü görüşme) ve yazma
 * kutusu. Geçmiş sohbetler, anılar ve EVA'nın yüz/ses seçimi sağ üstteki "⋯" menüsünde.
 */
export default function HomePage() {
  const { state, signedIn, retry } = useSession();

  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;

  return (
    <AppShell user={state.user}>
      <Home user={state.user} />
    </AppShell>
  );
}

type Sheet = "menu" | "looks" | null;

function greeting(): string {
  const hour = new Date().getHours();
  if (hour >= 5 && hour < 12) return t.home.greetings.morning;
  if (hour >= 12 && hour < 18) return t.home.greetings.afternoon;
  if (hour >= 18 && hour < 24) return t.home.greetings.evening;
  return t.home.greetings.night;
}

function Home({ user }: { user: User }) {
  const router = useRouter();
  const [sheet, setSheet] = useState<Sheet>(null);
  const [draft, setDraft] = useState("");
  // Yüz/ses seçimi değişince EVA'nın yüzü yeniden yüklensin.
  const [looksVersion, setLooksVersion] = useState(0);
  const firstName = user.display_name.split(" ")[0];

  // Yazılan mesaj sohbet ekranına taşınır ve orada gönderilir (?yaz=...).
  function submit(e: FormEvent) {
    e.preventDefault();
    const clean = draft.trim();
    if (clean) router.push(`/chat?yaz=${encodeURIComponent(clean)}`);
  }

  return (
    <main className="relative flex flex-1 flex-col px-4 pb-4 pt-3 lg:px-8 lg:pt-8">
      <div
        className="pointer-events-none absolute inset-0"
        style={{ background: "var(--hero-glow)" }}
      />
      <header className="relative flex items-center justify-between">
        <span className="wordmark text-2xl leading-none lg:invisible">EVA</span>
        <button
          type="button"
          onClick={() => setSheet("menu")}
          aria-label={th.menu}
          className="flex h-10 w-10 items-center justify-center rounded-full border border-border bg-surface text-muted hover:text-text"
        >
          <DotsIcon size={20} />
        </button>
      </header>

      <section className="relative flex flex-1 flex-col items-center justify-center text-center">
        <EvaFace
          refreshKey={looksVersion}
          className="rise aspect-[3/4] w-[min(68vw,300px)] rounded-[36px] border border-border shadow-[var(--shadow)]"
        />
        <h1 className="rise mt-6 font-serif text-3xl font-semibold leading-tight lg:text-4xl">
          <span className="text-glow">
            {greeting()}, {firstName}
          </span>
        </h1>
        <p className="rise mt-2 text-[15px] text-muted" style={{ animationDelay: "80ms" }}>
          {th.listening}
        </p>

        <Link
          href="/gorusme"
          className="rise btn-primary mt-6 flex items-center gap-2 rounded-full px-8 py-3.5 text-base font-semibold shadow-[var(--shadow)]"
          style={{ animationDelay: "140ms" }}
        >
          <MicIcon size={20} /> {th.call}
        </Link>
      </section>

      <form onSubmit={submit} className="relative mx-auto mt-6 w-full max-w-xl">
        <div className="flex items-center gap-2 rounded-full border border-border bg-bg-1 p-1.5 pl-5 focus-within:border-accent">
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={t.home.composerPlaceholder}
            maxLength={4000}
            aria-label={th.write}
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
        <p className="mt-2 text-center text-[11px] text-muted/80">{t.app.aiBadge}</p>
      </form>

      {sheet === "menu" && (
        <Sheet title={th.menu} onClose={() => setSheet(null)}>
          <div className="card divide-y divide-border overflow-hidden">
            <MenuRow
              href="/chat/gecmis"
              title={th.history}
              body={th.historyBody}
              Icon={HistoryIcon}
            />
            <MenuRow
              onClick={() => setSheet("looks")}
              title={th.looks}
              body={th.looksBody}
              Icon={SparkIcon}
            />
            <MenuRow href="/anilar" title={th.memories} body={th.memoriesBody} Icon={HeartIcon} />
          </div>
        </Sheet>
      )}

      {sheet === "looks" && (
        <Sheet
          title={th.looks}
          onClose={() => {
            setSheet(null);
            setLooksVersion((v) => v + 1);
          }}
        >
          <MediaPicker mode="video" />
        </Sheet>
      )}
    </main>
  );
}

function MenuRow({
  href,
  onClick,
  title,
  body,
  Icon,
}: {
  href?: string;
  onClick?: () => void;
  title: string;
  body: string;
  Icon: ComponentType<{ size?: number }>;
}) {
  const inner = (
    <>
      <span className="rounded-full bg-surface-strong p-2 text-accent">
        <Icon size={20} />
      </span>
      <span className="min-w-0 flex-1 text-left">
        <span className="block font-semibold">{title}</span>
        <span className="block text-xs text-muted">{body}</span>
      </span>
      <ChevronRight size={18} className="text-muted" />
    </>
  );
  const cls = "flex w-full items-center gap-3 p-4 hover:bg-surface-strong";
  return href ? (
    <Link href={href} className={cls}>
      {inner}
    </Link>
  ) : (
    <button type="button" onClick={onClick} className={cls}>
      {inner}
    </button>
  );
}
