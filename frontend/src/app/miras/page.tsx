"use client";

/**
 * Miras — sahibin ekranı (Faz 5, ADR 0010; sadeleştirme 2026-12-06): iki kart, "Yaşarken paylaş"
 * ve "Vefat sonrası". Karta dokununca sistem yüzü, sesi ve kişiliği kontrol eder; hazırsa anahtar
 * doğrudan paylaşılır. Anı seçimi ve sürüm yayını sahibe gösterilmez; gönderimden önce güncel hâl
 * kendiliğinden yayınlanır.
 */

import Link from "next/link";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { AppShell, PageHeader } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { ChevronRight, HeartIcon, InfinityIcon } from "@/components/icons";
import { Posthumous } from "@/components/legacy/Posthumous";
import { Recipients, legacyError } from "@/components/legacy/Recipients";
import { useStepUp } from "@/components/StepUpSheet";
import { ErrorText, Sheet } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  getLegacyPersona,
  getPosthumous,
  legacyConsentText,
  listLegacyGrants,
  publishLegacy,
  synthesizeLegacy,
  type LegacyConsentText,
  type LegacyGrant,
  type LegacyPersona,
  type PosthumousSetup,
} from "@/lib/api/client";

const t = messages().legacy;
const POLL_MS = 3000;

export default function LegacyPage() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <Legacy />
    </AppShell>
  );
}

function Legacy() {
  const [persona, setPersona] = useState<LegacyPersona | null>(null);
  const [grants, setGrants] = useState<LegacyGrant[]>([]);
  const [consent, setConsent] = useState<LegacyConsentText | null>(null);
  const [posthumous, setPosthumous] = useState<PosthumousSetup | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<"living" | "posthumous" | null>(null);
  const { ensure, sheet } = useStepUp();

  const reload = useCallback(async () => {
    const [p, g, c, ph] = await Promise.all([
      getLegacyPersona(),
      listLegacyGrants(),
      legacyConsentText(),
      getPosthumous(),
    ]);
    setPersona(p);
    setPosthumous(ph);
    setGrants(g);
    setConsent(c);
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([getLegacyPersona(), listLegacyGrants(), legacyConsentText(), getPosthumous()])
      .then(([p, g, c, ph]) => {
        if (cancelled) return;
        setPersona(p);
        setPosthumous(ph);
        setGrants(g);
        setConsent(c);
      })
      .catch(() => {
        if (!cancelled) setError(t.errors.generic);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Taslak işçide hazırlanırken durumu yokla.
  const pending = persona?.status === "pending";
  useEffect(() => {
    if (!pending) return;
    const timer = setInterval(() => {
      getLegacyPersona()
        .then((p) => {
          if (p.status !== "pending") setPersona(p);
        })
        .catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [pending]);

  async function synthesize() {
    setError(null);
    try {
      setPersona(await synthesizeLegacy());
    } catch (err) {
      setError(legacyError(err));
    }
  }

  // Kişilik taslağı yoksa ve EVA kullanıcıyı yeterince tanıyorsa, pencere açılınca kendiliğinden
  // hazırlanır; sahibe taslak/kapsam/yayın adımları gösterilmez (sahibin isteği, 2026-12-06).
  const needsDraft =
    persona !== null &&
    !persona.has_draft &&
    persona.knows_you_enough &&
    persona.status !== "pending" &&
    persona.status !== "failed";
  function openSheet(mode: "living" | "posthumous") {
    setOpen(mode);
    if (needsDraft) void synthesize();
  }

  // Anahtar göndermeden / alıcıları kaydetmeden hemen önce güncel hâli yayınlanır: alıcı, sahibin
  // o anki kişiliğini, anılarını, sesini ve yüzünü alır. Tek adım-yukarı doğrulama ikisini kapsar.
  const ensureWithPublish = useCallback(
    <T,>(action: () => Promise<T>) =>
      ensure(async () => {
        await publishLegacy();
        return action();
      }),
    [ensure],
  );

  if (!persona) {
    return (
      <Shell>
        {error ? <ErrorText>{error}</ErrorText> : <p className="text-sm text-muted">…</p>}
      </Shell>
    );
  }

  const ready =
    persona.voice_ready && persona.face_ready && persona.knows_you_enough && persona.has_draft;
  const living = grants.filter((g) => g.mode !== "posthumous");
  const activeLiving = living.filter((g) => g.status === "pending" || g.status === "redeemed");

  return (
    <Shell>
      <p className="text-sm text-muted">{t.subtitle}</p>
      {error && !open && <ErrorText>{error}</ErrorText>}

      {/* İki paylaşım biçimi ayrı kartlarda ve ayrı renklerde; dokununca kontrol + paylaşım açılır. */}
      <ModeCard
        tone="living"
        title={t.livingTitle}
        hint={t.livingHint}
        status={
          activeLiving.length
            ? t.sharedWith.replace("{n}", String(activeLiving.length))
            : t.tapToShare
        }
        onOpen={() => openSheet("living")}
      />
      {posthumous && (
        <ModeCard
          tone="posthumous"
          title={t.posthumousTitle}
          hint={t.posthumousHint
            .replace("{days}", String(posthumous.inactivity_days))
            .replace("{warn}", String(posthumous.warning_days))}
          // Sahibin kararı (2026-12-07): vefat sonrası şimdilik "Yakında"; arka uç hazır, ekran kapalı.
          status=""
        />
      )}

      {open && (
        <Sheet
          title={open === "living" ? t.livingTitle : t.posthumousTitle}
          onClose={() => {
            setOpen(null);
            setError(null);
          }}
        >
          <div className="space-y-5">
            <Checks persona={persona} onRetry={() => void synthesize()} />
            {error && <ErrorText>{error}</ErrorText>}
            {ready && <p className="text-sm text-mint">{t.allReady}</p>}

            {open === "living" ? (
              <div className="space-y-3">
                <p className="text-xs text-muted">{t.recipientsHint}</p>
                <Recipients
                  grants={living}
                  consent={consent}
                  canSend={ready}
                  ensure={ensureWithPublish}
                  onChanged={() => void reload().catch(() => setError(t.errors.generic))}
                />
              </div>
            ) : (
              posthumous && (
                <Posthumous
                  setup={posthumous}
                  canSetUp={ready}
                  ensure={ensureWithPublish}
                  onChanged={setPosthumous}
                />
              )
            )}
          </div>
        </Sheet>
      )}
      {sheet}
    </Shell>
  );
}

/** Sistem kontrolü: yüz, ses, kişilik. Eksikse ne yapılacağı tek dokunuşla. */
function Checks({ persona, onRetry }: { persona: LegacyPersona; onRetry: () => void }) {
  const talk = t.checkTalk
    .replace("{m}", String(Math.min(persona.message_count, persona.min_messages)))
    .replace("{gm}", String(persona.min_messages));

  let personality: ReactNode;
  if (persona.has_draft) personality = <Ok />;
  else if (!persona.knows_you_enough || persona.status === "not_enough_data")
    personality = (
      <Link href="/" className="text-accent underline">
        {t.checkTalkLink}
      </Link>
    );
  else if (persona.status === "failed")
    personality = (
      <button type="button" onClick={onRetry} className="text-accent underline">
        {t.checkRetry}
      </button>
    );
  else personality = <span className="text-amber">{t.checkBuilding}</span>;

  const rows: { label: string; hint?: string; state: ReactNode }[] = [
    {
      label: t.checkFace,
      state: persona.face_ready ? <Ok /> : <Fix />,
    },
    {
      label: t.checkVoice,
      state: persona.voice_ready ? <Ok /> : <Fix />,
    },
    {
      label: t.checkPersonality,
      hint: !persona.knows_you_enough ? talk : undefined,
      state: personality,
    },
  ];

  return (
    <section className="space-y-2">
      <h3 className="text-sm font-semibold text-muted">{t.checkTitle}</h3>
      <ul className="divide-y divide-border rounded-2xl bg-surface-strong text-sm">
        {rows.map((r) => (
          <li key={r.label} className="flex items-center justify-between gap-3 px-4 py-3">
            <span className="min-w-0">
              <span className="block">{r.label}</span>
              {r.hint && <span className="block text-xs text-muted">{r.hint}</span>}
            </span>
            <span className="shrink-0">{r.state}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Ok() {
  return <span className="text-mint">✓ {t.ready}</span>;
}

function Fix() {
  return (
    <Link href="/profil/ses-yuz" className="text-accent underline">
      {t.checkFix}
    </Link>
  );
}

function Shell({ children }: { children: ReactNode }) {
  return (
    <div className="flex-1 pb-6">
      <PageHeader title={t.title} />
      <main className="mx-auto max-w-md space-y-5 px-4 py-5">{children}</main>
    </div>
  );
}

function ModeCard({
  tone,
  title,
  hint,
  status,
  onOpen,
}: {
  tone: "living" | "posthumous";
  title: string;
  hint: string;
  status: string;
  onOpen?: () => void;
}) {
  const style = tone === "living" ? "border-accent/40 bg-accent/10" : "border-amber/40 bg-amber/5";
  return (
    <button
      type="button"
      onClick={onOpen}
      disabled={!onOpen}
      className={`block w-full space-y-3 rounded-3xl border p-5 text-left transition-transform active:scale-[0.99] disabled:opacity-60 disabled:active:scale-100 ${style}`}
    >
      <span className="flex items-center gap-2">
        <span className={tone === "living" ? "text-accent" : "text-amber"}>
          {tone === "living" ? <HeartIcon /> : <InfinityIcon />}
        </span>
        <span className="flex-1 text-lg font-semibold">{title}</span>
        {onOpen ? (
          <ChevronRight size={18} className="text-muted" />
        ) : (
          <span className="rounded-full bg-amber/15 px-2.5 py-0.5 text-xs font-semibold text-amber">
            {t.soon}
          </span>
        )}
      </span>
      <span className="block text-xs text-muted">{hint}</span>
      {status && (
        <span className={`block text-sm ${tone === "living" ? "text-accent" : "text-amber"}`}>
          {status}
        </span>
      )}
    </button>
  );
}
