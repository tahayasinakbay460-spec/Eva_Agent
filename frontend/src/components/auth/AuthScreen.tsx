"use client";

import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { DEFAULT_LOCALE, messages } from "@/i18n";
import {
  passkeyLogin,
  passkeySignUp,
  passwordLoginFinish,
  passwordLoginStart,
  passwordResetFinish,
  passwordResetStart,
  passwordSignUpFinish,
  passwordSignUpStart,
  type User,
} from "@/lib/api/client";
import { EvaAura } from "@/components/EvaPortrait";
import { errorText, type ErrorContext } from "./errors";
import { Welcome } from "./Welcome";
import {
  Checkbox,
  ErrorText,
  Heading,
  PrimaryButton,
  SecondaryButton,
  TextField,
} from "@/components/ui";

const t = messages().auth;
const IS_DEV = process.env.NODE_ENV === "development";
const NOTICE_KEY = "eva.notice";

type Step =
  | { kind: "welcome" }
  | { kind: "sign_up" }
  | { kind: "sign_in"; notice?: string }
  | { kind: "code"; purpose: "signup" | "login"; flowId: string; email: string }
  | { kind: "reset_request" }
  | { kind: "reset_code"; flowId: string; email: string };

/**
 * Kayıt ve giriş ekranı. İlk adım karşılama (Welcome.tsx, ADR 0016): Google, Apple, telefon,
 * e-posta ve misafir. E-posta yolu (ADR 0002) her zaman e-postaya giden bir kodla devam eder;
 * passkey hâlâ var ama küçük bir bağlantının arkasında. Her yeni hesapta "18 yaşından
 * büyüğüm" (§12) ve "yapay zekâyla konuştuğumu biliyorum" (§7) onayları zorunludur.
 */
export function AuthScreen({ onSignedIn }: { onSignedIn: (user: User) => void }) {
  const [step, setStep] = useState<Step>({ kind: "welcome" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Hesap silindikten sonra bir kez gösterilen veda notu (Profil → Hesabımı sil).
  const [goodbye] = useState<string | null>(() => {
    try {
      return typeof window === "undefined" ? null : sessionStorage.getItem(NOTICE_KEY);
    } catch {
      return null;
    }
  });
  useEffect(() => {
    try {
      sessionStorage.removeItem(NOTICE_KEY);
    } catch {
      /* depolama kapalıysa not zaten yok */
    }
  }, []);

  async function run(context: ErrorContext, action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorText(err, context));
    } finally {
      setBusy(false);
    }
  }

  function go(next: Step) {
    setStep(next);
    setError(null);
  }

  const shared = { busy, error, run, go, onSignedIn };

  return (
    <main className="relative mx-auto flex min-h-dvh w-full max-w-md flex-col justify-center px-5 pb-10 pt-10">
      <div
        className="pointer-events-none absolute inset-x-0 top-0 h-96"
        style={{ background: "var(--hero-glow)" }}
      />
      <div className="relative mb-8 flex flex-col items-center text-center">
        <EvaAura className="rise h-24 w-24" />
        <div className="wordmark mt-5 text-5xl">EVA</div>
        <p className="mt-1 font-serif text-lg italic text-muted">{messages().app.tagline}</p>
        {goodbye && (
          <p role="status" className="mt-6 rounded-xl bg-surface p-3 text-sm text-muted">
            {goodbye}
          </p>
        )}
      </div>
      {step.kind === "welcome" && (
        <Welcome
          busy={busy}
          error={error}
          run={run}
          onSignedIn={onSignedIn}
          onEmail={() => go({ kind: "sign_up" })}
          onSignIn={() => go({ kind: "sign_in" })}
        />
      )}
      {step.kind === "sign_up" && <SignUp {...shared} />}
      {step.kind === "sign_in" && <SignIn {...shared} notice={step.notice} />}
      {step.kind === "code" && <CodeStep {...shared} step={step} />}
      {step.kind === "reset_request" && <ResetRequest {...shared} />}
      {step.kind === "reset_code" && <ResetCode {...shared} step={step} />}
    </main>
  );
}

type Shared = {
  busy: boolean;
  error: string | null;
  run: (context: ErrorContext, action: () => Promise<void>) => Promise<void>;
  go: (step: Step) => void;
  onSignedIn: (user: User) => void;
};

function Card({ onSubmit, children }: { onSubmit?: (e: FormEvent) => void; children: ReactNode }) {
  return (
    <form onSubmit={onSubmit ?? ((e) => e.preventDefault())} className="card space-y-4 p-5">
      {children}
    </form>
  );
}

/* ---------------------------------------------------------------- kayıt */

function SignUp({ busy, error, run, go, onSignedIn }: Shared) {
  // Varsayılan e-posta + şifre; passkey küçük bir bağlantıyla seçilir (ADR 0016).
  const [method, setMethod] = useState<"passkey" | "password">("password");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [adult, setAdult] = useState(false);
  const [understood, setUnderstood] = useState(false);

  const declared = name.trim().length > 0 && adult && understood;
  const ready =
    declared && (method === "passkey" || (email.trim().length > 3 && password.length >= 10));

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    const base = {
      display_name: name.trim(),
      locale: DEFAULT_LOCALE,
      age_confirmed: true as const,
      ai_disclosure_accepted: true as const,
    };
    if (method === "passkey") {
      void run("passkey", async () => onSignedIn(await passkeySignUp(base)));
      return;
    }
    void run("form", async () => {
      const flow = await passwordSignUpStart({ ...base, email: email.trim(), password });
      // E-posta kodu geçici olarak kapalıysa kod cevapta gelir, sormadan gönderilir.
      if (flow.code) return onSignedIn(await passwordSignUpFinish(flow.flow_id, flow.code));
      go({ kind: "code", purpose: "signup", flowId: flow.flow_id, email: email.trim() });
    });
  }

  return (
    <Card onSubmit={submit}>
      <Heading title={t.welcomeTitle} body={t.welcomeBody} />
      <TextField
        label={t.nameLabel}
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder={t.namePlaceholder}
        maxLength={80}
        autoComplete="given-name"
        autoFocus
      />
      {method === "password" && (
        <>
          <TextField
            label={t.emailLabel}
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder={t.emailPlaceholder}
            autoComplete="email"
            maxLength={254}
          />
          <TextField
            label={t.passwordLabel}
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            minLength={10}
            maxLength={128}
            hint={t.passwordRule}
          />
        </>
      )}
      <p className="rounded-xl border border-amber/30 bg-amber/10 px-3 py-2 text-xs leading-relaxed text-amber">
        {t.disclosure}
      </p>
      <Checkbox checked={understood} onChange={setUnderstood}>
        {t.disclosureConfirm}
      </Checkbox>
      <Checkbox checked={adult} onChange={setAdult}>
        {t.ageConfirm}
      </Checkbox>
      <p className="text-xs leading-relaxed text-muted">
        {method === "passkey" ? t.passkeyHint : t.passwordHint}
      </p>
      {error && <ErrorText>{error}</ErrorText>}
      <PrimaryButton type="submit" disabled={!ready || busy}>
        {method === "passkey" ? t.createWithPasskey : t.createWithPassword}
      </PrimaryButton>
      <SecondaryButton onClick={() => go({ kind: "sign_in" })} disabled={busy}>
        {t.haveAccount}
      </SecondaryButton>
      <div className="flex justify-between text-xs text-muted">
        <button type="button" onClick={() => go({ kind: "welcome" })} className="hover:text-text">
          ← {t.back}
        </button>
        <button
          type="button"
          onClick={() => setMethod(method === "passkey" ? "password" : "passkey")}
          className="hover:text-text"
        >
          {method === "passkey" ? t.methodPassword : t.welcome.otherWays}
        </button>
      </div>
    </Card>
  );
}

/* ---------------------------------------------------------------- giriş */

function SignIn({ busy, error, run, go, onSignedIn, notice }: Shared & { notice?: string }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!email.trim() || !password) return;
    void run("credentials", async () => {
      const flow = await passwordLoginStart(email.trim(), password);
      if (flow.code) return onSignedIn(await passwordLoginFinish(flow.flow_id, flow.code));
      go({ kind: "code", purpose: "login", flowId: flow.flow_id, email: email.trim() });
    });
  }

  return (
    <Card onSubmit={submit}>
      <Heading title={t.signInTitle} body={t.signInBody} />
      {notice && <p className="text-xs text-mint">{notice}</p>}
      <TextField
        label={t.emailLabel}
        type="email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        placeholder={t.emailPlaceholder}
        autoComplete="username"
        maxLength={254}
      />
      <TextField
        label={t.passwordLabel}
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        autoComplete="current-password"
        maxLength={128}
      />
      {error && <ErrorText>{error}</ErrorText>}
      <PrimaryButton type="submit" disabled={busy || !email.trim() || !password}>
        {t.signInWithPassword}
      </PrimaryButton>
      <SecondaryButton onClick={() => go({ kind: "reset_request" })} disabled={busy}>
        {t.forgotPassword}
      </SecondaryButton>
      <div className="flex justify-between text-xs text-muted">
        <button type="button" onClick={() => go({ kind: "welcome" })} className="hover:text-text">
          ← {t.back}
        </button>
        <button
          type="button"
          onClick={() => void run("passkey", async () => onSignedIn(await passkeyLogin()))}
          disabled={busy}
          className="hover:text-text"
        >
          {t.signInWithPasskey}
        </button>
      </div>
    </Card>
  );
}

/* ---------------------------------------------------------------- kodlar */

function CodeInput({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <TextField
      label={t.codeLabel}
      value={value}
      onChange={(e) => onChange(e.target.value.replace(/\D/g, "").slice(0, 6))}
      inputMode="numeric"
      autoComplete="one-time-code"
      placeholder="123456"
      autoFocus
    />
  );
}

function DevMailboxHint() {
  return IS_DEV ? <p className="text-[11px] text-muted/80">{t.devMailboxHint}</p> : null;
}

function CodeStep({
  busy,
  error,
  run,
  go,
  onSignedIn,
  step,
}: Shared & { step: Extract<Step, { kind: "code" }> }) {
  const [code, setCode] = useState("");

  function submit(e: FormEvent) {
    e.preventDefault();
    if (code.length !== 6) return;
    const finish = step.purpose === "signup" ? passwordSignUpFinish : passwordLoginFinish;
    void run("code", async () => onSignedIn(await finish(step.flowId, code)));
  }

  return (
    <Card onSubmit={submit}>
      <Heading title={t.codeTitle} body={t.codeBody.replace("{email}", step.email)} />
      <CodeInput value={code} onChange={setCode} />
      <DevMailboxHint />
      {error && <ErrorText>{error}</ErrorText>}
      <PrimaryButton type="submit" disabled={busy || code.length !== 6}>
        {t.verify}
      </PrimaryButton>
      <SecondaryButton
        onClick={() => go({ kind: step.purpose === "signup" ? "sign_up" : "sign_in" })}
        disabled={busy}
      >
        {t.back}
      </SecondaryButton>
    </Card>
  );
}

/* ---------------------------------------------------------------- şifre sıfırlama */

function ResetRequest({ busy, error, run, go }: Shared) {
  const [email, setEmail] = useState("");

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!email.trim()) return;
    void run("form", async () => {
      const flow = await passwordResetStart(email.trim(), DEFAULT_LOCALE);
      go({ kind: "reset_code", flowId: flow.flow_id, email: email.trim() });
    });
  }

  return (
    <Card onSubmit={submit}>
      <Heading title={t.resetTitle} body={t.resetBody} />
      <TextField
        label={t.emailLabel}
        type="email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        placeholder={t.emailPlaceholder}
        autoComplete="email"
        maxLength={254}
        autoFocus
      />
      {error && <ErrorText>{error}</ErrorText>}
      <PrimaryButton type="submit" disabled={busy || !email.trim()}>
        {t.sendCode}
      </PrimaryButton>
      <SecondaryButton onClick={() => go({ kind: "sign_in" })} disabled={busy}>
        {t.back}
      </SecondaryButton>
    </Card>
  );
}

function ResetCode({
  busy,
  error,
  run,
  go,
  step,
}: Shared & { step: Extract<Step, { kind: "reset_code" }> }) {
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");

  function submit(e: FormEvent) {
    e.preventDefault();
    if (code.length !== 6 || password.length < 10) return;
    void run("code", async () => {
      await passwordResetFinish(step.flowId, code, password);
      go({ kind: "sign_in", notice: t.resetDone });
    });
  }

  return (
    <Card onSubmit={submit}>
      <Heading title={t.resetTitle} body={t.resetCodeBody.replace("{email}", step.email)} />
      <CodeInput value={code} onChange={setCode} />
      <DevMailboxHint />
      <TextField
        label={t.newPasswordLabel}
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        autoComplete="new-password"
        minLength={10}
        maxLength={128}
        hint={t.passwordRule}
      />
      {error && <ErrorText>{error}</ErrorText>}
      <PrimaryButton type="submit" disabled={busy || code.length !== 6 || password.length < 10}>
        {t.setNewPassword}
      </PrimaryButton>
      <SecondaryButton onClick={() => go({ kind: "sign_in" })} disabled={busy}>
        {t.back}
      </SecondaryButton>
    </Card>
  );
}
