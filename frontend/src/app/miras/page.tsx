"use client";

/**
 * Miras — sahibin ekranı (Faz 5, ADR 0010): hazırlık durumu, kişilik taslağı, kapsam, önizleme,
 * yayın ve alıcılar. Ses ve yüz zorunlu; eksikse ses-yüz kaydına yönlendirilir.
 */

import Link from "next/link";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { AppShell, PageHeader } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { HeartIcon, InfinityIcon, MicIcon, SendIcon } from "@/components/icons";
import { Posthumous } from "@/components/legacy/Posthumous";
import { DraftEditor } from "@/components/legacy/DraftEditor";
import { Recipients, legacyError } from "@/components/legacy/Recipients";
import { ScopeList } from "@/components/legacy/ScopeList";
import { StepUpCancelled, useStepUp } from "@/components/StepUpSheet";
import { ErrorText, PrimaryButton } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  getLegacyPersona,
  getPosthumous,
  legacyConsentText,
  listLegacyGrants,
  listMemories,
  publishLegacy,
  synthesizeLegacy,
  type LegacyConsentText,
  type LegacyGrant,
  type LegacyPersona,
  type Memory,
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
  const [memories, setMemories] = useState<Memory[]>([]);
  const [grants, setGrants] = useState<LegacyGrant[]>([]);
  const [consent, setConsent] = useState<LegacyConsentText | null>(null);
  const [posthumous, setPosthumous] = useState<PosthumousSetup | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { ensure, sheet } = useStepUp();

  const reload = useCallback(async () => {
    const [p, m, g, c, ph] = await Promise.all([
      getLegacyPersona(),
      listMemories(),
      listLegacyGrants(),
      legacyConsentText(),
      getPosthumous(),
    ]);
    setPersona(p);
    setPosthumous(ph);
    // Kapsam ekranı yalnızca EVA'yla oluşan anıları gösterir (Miras'ın ham maddesi).
    setMemories(m.filter((x) => x.persona_id !== p.id));
    setGrants(g);
    setConsent(c);
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      getLegacyPersona(),
      listMemories(),
      listLegacyGrants(),
      legacyConsentText(),
      getPosthumous(),
    ])
      .then(([p, m, g, c, ph]) => {
        if (cancelled) return;
        setPersona(p);
        setPosthumous(ph);
        setMemories(m.filter((x) => x.persona_id !== p.id));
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

  async function publish() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const out = await ensure(() => publishLegacy());
      setNotice(t.published.replace("{version}", String(out.version)));
      await reload();
    } catch (err) {
      if (!(err instanceof StepUpCancelled)) setError(legacyError(err));
    } finally {
      setBusy(false);
    }
  }

  if (!persona) {
    return (
      <Shell>
        {error ? <ErrorText>{error}</ErrorText> : <p className="text-sm text-muted">…</p>}
      </Shell>
    );
  }

  const mediaReady = persona.voice_ready && persona.face_ready;
  const published = persona.published_version !== null;
  // İki biçim de aynı temeli ister: yayın + ses/yüz + EVA'nın seni yeterince tanıması.
  const ready = published && mediaReady && persona.knows_you_enough;

  const steps = [
    { label: t.prepMedia, ok: mediaReady, href: "/profil/ses-yuz" },
    {
      label: t.prepKnows
        .replace("{m}", String(Math.min(persona.message_count, persona.min_messages)))
        .replace("{gm}", String(persona.min_messages)),
      ok: persona.knows_you_enough,
      href: "/",
    },
    { label: t.stepDraft, ok: persona.has_draft },
    { label: t.stepPublished, ok: published },
  ];
  const done = steps.filter((x) => x.ok).length;

  return (
    <Shell>
      <p className="text-sm text-muted">{t.subtitle}</p>
      {error && <ErrorText>{error}</ErrorText>}
      {notice && <p className="text-sm text-mint">{notice}</p>}

      {/* İki paylaşım biçimi bilerek ayrı kartlarda ve ayrı renklerde (sahibin isteği). */}
      <ModeCard tone="living" title={t.livingTitle} hint={t.livingHint}>
        <p className="text-xs text-muted">{t.recipientsHint}</p>
        <Recipients
          grants={grants.filter((g) => g.mode !== "posthumous")}
          consent={consent}
          canSend={ready}
          ensure={ensure}
          onChanged={() => void reload().catch(() => setError(t.errors.generic))}
        />
      </ModeCard>

      {posthumous && (
        <ModeCard
          tone="posthumous"
          title={t.posthumousTitle}
          hint={t.posthumousHint
            .replace("{days}", String(posthumous.inactivity_days))
            .replace("{warn}", String(posthumous.warning_days))}
        >
          <Posthumous
            setup={posthumous}
            canSetUp={ready}
            ensure={ensure}
            onChanged={setPosthumous}
          />
        </ModeCard>
      )}

      {/* Hazırlık: göndermeden önce gerekenler. Hazırsa kapalı durur, kalabalık etmez. */}
      <details open={!ready} className="card group p-4">
        <summary className="flex cursor-pointer list-none items-center justify-between">
          <span className="font-semibold">{t.prepTitle}</span>
          <span className={`text-sm ${ready ? "text-mint" : "text-muted"}`}>
            {t.prepCount.replace("{n}", String(done)).replace("{total}", String(steps.length))}
          </span>
        </summary>

        <ul className="mt-3 space-y-2 text-sm">
          {steps.map((step) => (
            <li key={step.label} className="flex items-center justify-between gap-3">
              <span>{step.label}</span>
              {step.ok ? (
                <span className="text-mint">{t.ready}</span>
              ) : step.href ? (
                <Link href={step.href} className="text-accent underline">
                  {t.missing}
                </Link>
              ) : (
                <span className="text-amber">{t.missing}</span>
              )}
            </li>
          ))}
        </ul>

        <div className="mt-5 space-y-5">
          <Section title={t.draftTitle} hint={t.draftHint}>
            {persona.status === "pending" && <p className="text-sm text-amber">{t.synthesizing}</p>}
            {persona.status === "not_enough_data" && (
              <p className="text-sm text-amber">{t.notEnoughData}</p>
            )}
            {persona.status === "failed" && (
              <p className="text-sm text-danger">{t.synthesisFailed}</p>
            )}
            <button
              type="button"
              disabled={pending}
              onClick={() => void synthesize()}
              className="rounded-full border border-border px-4 py-1.5 text-sm hover:border-accent disabled:opacity-50"
            >
              {persona.has_draft ? t.resynthesize : t.synthesize}
            </button>
            {(persona.has_draft || persona.status === "not_enough_data") && (
              // Yeni taslak gelince düzenleyici sıfırdan kurulsun (anahtar değişir).
              <DraftEditor
                key={`${persona.status}-${persona.identity.length}`}
                persona={persona}
                onSaved={setPersona}
              />
            )}
          </Section>

          <Section title={t.scopeTitle} hint={t.scopeHint}>
            <ScopeList
              memories={memories}
              onChanged={(m) => {
                setMemories((list) => list.map((x) => (x.id === m.id ? m : x)));
                void getLegacyPersona().then(setPersona);
              }}
            />
          </Section>

          {persona.has_draft && (
            <Section title={t.previewTitle} hint={t.previewHint}>
              <div className="flex gap-2">
                <Link
                  href={`/chat?miras=${persona.id}`}
                  className="flex flex-1 items-center justify-center gap-1 rounded-xl bg-surface-strong py-2 text-sm font-semibold"
                >
                  <SendIcon size={14} /> {t.previewChat}
                </Link>
                {mediaReady && (
                  <Link
                    href={`/gorusme?miras=${persona.id}`}
                    className="flex flex-1 items-center justify-center gap-1 rounded-xl btn-primary py-2 text-sm font-semibold"
                  >
                    <MicIcon size={14} /> {t.previewCall}
                  </Link>
                )}
              </div>
            </Section>
          )}

          <Section title={t.publishTitle} hint={t.publishHint}>
            <PrimaryButton
              disabled={busy || !persona.has_draft || !mediaReady || !persona.knows_you_enough}
              onClick={() => void publish()}
            >
              {published ? t.republish : t.publish}
            </PrimaryButton>
          </Section>
        </div>
      </details>
      {sheet}
    </Shell>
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
  children,
}: {
  tone: "living" | "posthumous";
  title: string;
  hint: string;
  children: ReactNode;
}) {
  const style = tone === "living" ? "border-accent/40 bg-accent/10" : "border-amber/40 bg-amber/5";
  return (
    <section className={`space-y-3 rounded-3xl border p-4 ${style}`}>
      <div className="flex items-center gap-2">
        <span className={tone === "living" ? "text-accent" : "text-amber"}>
          {tone === "living" ? <HeartIcon /> : <InfinityIcon />}
        </span>
        <h2 className="text-lg font-semibold">{title}</h2>
      </div>
      <p className="text-xs text-muted">{hint}</p>
      {children}
    </section>
  );
}

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="space-y-3">
      <div>
        <h2 className="font-semibold">{title}</h2>
        {hint && <p className="text-xs text-muted">{hint}</p>}
      </div>
      {children}
    </section>
  );
}
