"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { PhoneIcon } from "@/components/icons";
import { Checkbox, ErrorText, SecondaryButton } from "@/components/ui";
import { DEFAULT_LOCALE, messages } from "@/i18n";
import {
  authProviders,
  googleSignIn,
  guestSignIn,
  type AuthProviders,
  type User,
} from "@/lib/api/client";
import type { ErrorContext } from "./errors";
import { GoogleButton } from "./GoogleButton";

const t = messages().auth;

/**
 * Giriş ekranının ilk adımı (ADR 0016): Google, Apple ve telefon (bu ikisi şimdilik
 * "yakında"), e-posta ve misafir. Yeni hesap açan her yolda 18+ ve yapay zekâ bildirimi
 * onayı zorunludur (§7, §12); daha önce kayıt olmuş biri Google'la onaysız da girebilir.
 */
export function Welcome({
  busy,
  error,
  run,
  onSignedIn,
  onEmail,
  onSignIn,
}: {
  busy: boolean;
  error: string | null;
  run: (context: ErrorContext, action: () => Promise<void>) => Promise<void>;
  onSignedIn: (user: User) => void;
  onEmail: () => void;
  onSignIn: () => void;
}) {
  const w = t.welcome;
  const [consent, setConsent] = useState(false);
  const [hint, setHint] = useState<string | null>(null);
  const [providers, setProviders] = useState<AuthProviders | null>(null);
  const [googleBroken, setGoogleBroken] = useState(false);

  useEffect(() => {
    authProviders()
      .then(setProviders)
      .catch(() => setProviders({ google_client_id: null, apple: false, phone: false }));
  }, []);

  const onGoogle = useCallback(
    (credential: string) => {
      setHint(null);
      void run("google", async () =>
        onSignedIn(
          await googleSignIn({
            credential,
            locale: DEFAULT_LOCALE,
            age_confirmed: consent,
            ai_disclosure_accepted: consent,
          }),
        ),
      );
    },
    [consent, run, onSignedIn],
  );
  const onGoogleUnavailable = useCallback(() => setGoogleBroken(true), []);

  function guest() {
    if (!consent) {
      setHint(w.consentFirst);
      return;
    }
    setHint(null);
    void run("guest", async () =>
      onSignedIn(
        await guestSignIn({
          locale: DEFAULT_LOCALE,
          age_confirmed: true,
          ai_disclosure_accepted: true,
        }),
      ),
    );
  }

  const googleId = providers?.google_client_id;
  return (
    <section className="rise relative space-y-4" style={{ animationDelay: "120ms" }}>
      <div className="text-center">
        <h1 className="font-serif text-3xl font-semibold">{w.title}</h1>
        <p className="mt-2 text-sm text-muted">{w.body}</p>
      </div>

      <div className="rounded-2xl border border-border bg-surface p-3.5">
        <Checkbox
          checked={consent}
          onChange={(v) => {
            setConsent(v);
            if (v) setHint(null);
          }}
        >
          {w.consent}
        </Checkbox>
      </div>

      <div className="space-y-2.5">
        {googleId && !googleBroken ? (
          <GoogleButton
            clientId={googleId}
            locale={DEFAULT_LOCALE}
            onCredential={onGoogle}
            onUnavailable={onGoogleUnavailable}
          />
        ) : (
          <ProviderButton icon={<GoogleMark />} label={w.google} soon={providers !== null} />
        )}
        <ProviderButton icon={<AppleMark />} label={w.apple} soon={!providers?.apple} />
        <ProviderButton icon={<PhoneIcon size={18} />} label={w.phone} soon={!providers?.phone} />
        <ProviderButton icon={<MailMark />} label={w.email} onClick={onEmail} disabled={busy} />
      </div>

      <div className="flex items-center gap-3 text-xs text-muted">
        <span className="h-px flex-1 bg-border" />
        {t.or}
        <span className="h-px flex-1 bg-border" />
      </div>

      <div className="text-center">
        <button
          type="button"
          onClick={guest}
          disabled={busy}
          className="btn-primary w-full rounded-full py-3.5 font-semibold disabled:opacity-50"
        >
          {w.guest}
        </button>
        <p className="mt-2 text-xs text-muted">{w.guestHint}</p>
      </div>

      {(hint ?? error) && <ErrorText>{hint ?? error}</ErrorText>}

      <SecondaryButton onClick={onSignIn} disabled={busy}>
        {t.haveAccount}
      </SecondaryButton>
      <p className="text-center text-[11px] text-muted/80">{w.crisis}</p>
    </section>
  );
}

/** Giriş yolu düğmesi. ``soon``: henüz açık değil, "yakında" etiketiyle pasif görünür. */
function ProviderButton({
  icon,
  label,
  soon = false,
  onClick,
  disabled,
}: {
  icon: ReactNode;
  label: string;
  soon?: boolean;
  onClick?: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={soon || disabled || !onClick}
      className="flex h-11 w-full items-center justify-center gap-3 rounded-full border border-border bg-surface px-5 text-[15px] font-medium transition-colors hover:bg-surface-strong disabled:cursor-not-allowed disabled:hover:bg-surface"
    >
      <span className={soon ? "opacity-50" : undefined}>{icon}</span>
      <span className={soon ? "text-muted" : undefined}>{label}</span>
      {soon && (
        <span className="rounded-full bg-surface-strong px-2 py-0.5 text-[10px] text-muted">
          {t.welcome.soon}
        </span>
      )}
    </button>
  );
}

function GoogleMark() {
  return (
    <svg viewBox="0 0 48 48" width={18} height={18} aria-hidden="true">
      <path
        fill="#FFC107"
        d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"
      />
      <path
        fill="#FF3D00"
        d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"
      />
      <path
        fill="#4CAF50"
        d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z"
      />
      <path
        fill="#1976D2"
        d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"
      />
    </svg>
  );
}

function AppleMark() {
  return (
    <svg viewBox="0 0 24 24" width={18} height={18} aria-hidden="true" fill="currentColor">
      <path d="M16.37 12.6c-.03-2.6 2.13-3.86 2.23-3.92-1.22-1.78-3.11-2.02-3.78-2.05-1.6-.16-3.13.95-3.94.95-.82 0-2.07-.93-3.4-.9-1.75.02-3.36 1.02-4.26 2.58-1.82 3.15-.47 7.8 1.3 10.36.87 1.25 1.9 2.65 3.25 2.6 1.31-.05 1.8-.84 3.38-.84 1.57 0 2.02.84 3.4.81 1.4-.02 2.29-1.27 3.15-2.53.99-1.45 1.4-2.86 1.42-2.93-.03-.01-2.72-1.04-2.75-4.13zM13.78 4.97c.72-.87 1.2-2.08 1.07-3.29-1.03.04-2.29.69-3.03 1.56-.66.77-1.25 2-1.09 3.18 1.15.09 2.32-.58 3.05-1.45z" />
    </svg>
  );
}

function MailMark() {
  return (
    <svg
      viewBox="0 0 24 24"
      width={18}
      height={18}
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <rect x="3" y="5" width="18" height="14" rx="3" />
      <path d="m4 7 8 6 8-6" />
    </svg>
  );
}
