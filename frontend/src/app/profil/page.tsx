"use client";

import Link from "next/link";
import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import { AccountSection } from "@/components/AccountSection";
import { AppShell, initials } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { DevicesSection } from "@/components/DevicesSection";
import { SessionFallback } from "@/components/SessionFallback";
import {
  CardIcon,
  ChevronRight,
  GiftIcon,
  HeartIcon,
  InfinityIcon,
  LogoutIcon,
  MoonIcon,
  ShieldIcon,
  SunIcon,
  UserIcon,
} from "@/components/icons";
import { InviteSheet } from "@/components/profile/StatsCard";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { getBillingSummary, logout, type BillingSummary, type User } from "@/lib/api/client";
import { minutes, planName } from "@/lib/billing";
import { getTheme, setTheme, type Theme } from "@/lib/theme";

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

type Icon = ComponentType<{ size?: number }>;

/** Kalan sesli + görüntülü dakikaların toplamı; admin için "Sınırsız". */
function creditsLabel(summary: BillingSummary): string {
  if (summary.unlimited) return ty.unlimited;
  const left = minutes(summary.voice.remaining_s + summary.video.remaining_s);
  return ty.creditsValue.replace("{n}", String(left));
}

/**
 * "Sen" ekranı: kişisel bir hesap sayfası (sosyal profil değil). Plan ve kalan dakika,
 * anılar, kendi ses/yüz kaydı, Miras anahtarı, görünüm, cihazlar, veriler ve çıkış.
 */
function You({ user }: { user: User }) {
  const [summary, setSummary] = useState<BillingSummary | null>(null);
  const [invite, setInvite] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getBillingSummary()
      .then((s) => {
        if (!cancelled) setSummary(s);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  async function signOut() {
    await logout().catch(() => undefined);
    // Sayfayı tamamen yenile: bellekteki oturum bilgisi de temizlensin.
    window.location.assign(window.location.origin);
  }

  return (
    <main className="flex-1 space-y-6 px-4 pb-8 pt-6 lg:px-6">
      <header className="flex items-center gap-4">
        <span className="btn-primary flex h-16 w-16 shrink-0 items-center justify-center rounded-full font-serif text-xl font-semibold">
          {initials(user.display_name)}
        </span>
        <span className="min-w-0">
          <span className="block truncate font-serif text-2xl font-semibold">
            {user.display_name}
          </span>
          {user.email && <span className="block truncate text-sm text-muted">{user.email}</span>}
        </span>
      </header>

      <Link
        href="/planlar"
        className="card flex items-center gap-4 p-4 transition-colors hover:bg-surface-strong"
      >
        <span className="rounded-2xl bg-surface-strong p-3 text-accent">
          <CardIcon size={22} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-xs text-muted">{ty.planRow}</span>
          <span className="block font-semibold">
            {summary ? `${planName(summary.plan_key)} · ${creditsLabel(summary)}` : "…"}
          </span>
        </span>
        <span className="text-sm font-semibold text-accent">{ty.seePlans}</span>
      </Link>

      <Section title={ty.sectionMine}>
        <Row href="/anilar" title={ty.memoriesRow} body={ty.memoriesRowBody} Icon={HeartIcon} />
        <Row href="/profil/ses-yuz" title={ty.mediaRow} body={ty.mediaRowBody} Icon={UserIcon} />
        <Row href="/miras/anahtar" title={ty.keyRow} body={ty.keyRowBody} Icon={InfinityIcon} />
        <Row
          onClick={() => setInvite(true)}
          title={ty.invite}
          body={ty.inviteRowBody}
          Icon={GiftIcon}
        />
        {user.role === "admin" && (
          <Row href="/yonetim" title={ty.adminRow} body={ty.adminRowBody} Icon={ShieldIcon} />
        )}
      </Section>

      <Section title={t.profile.sectionAppearance}>
        <ThemePicker />
      </Section>

      <Section title={t.devices.title}>
        <DevicesSection />
      </Section>

      <Section title={t.account.title}>
        <AccountSection />
      </Section>

      <button
        type="button"
        onClick={() => void signOut()}
        className="flex w-full items-center justify-center gap-2 rounded-2xl border border-border py-3 text-sm font-semibold text-muted hover:text-text"
      >
        <LogoutIcon size={18} /> {t.profile.logout}
      </button>

      {invite && <InviteSheet onClose={() => setInvite(false)} />}
    </main>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-[0.15em] text-muted">
        {title}
      </h2>
      <div className="card divide-y divide-border overflow-hidden">{children}</div>
    </section>
  );
}

function Row({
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
  Icon: Icon;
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

function ThemePicker() {
  // Seçim tarayıcıda saklı. Bu ekran oturum yüklendikten sonra yalnızca tarayıcıda çizilir.
  const [theme, setChoice] = useState<Theme>(() =>
    typeof window === "undefined" ? "system" : getTheme(),
  );

  const options: { value: Theme; label: string; Icon: Icon; swatch?: string }[] = [
    { value: "system", label: t.profile.themeBordo, Icon: MoonIcon, swatch: "#d13a6a" },
    { value: "night", label: t.profile.themeSystem, Icon: MoonIcon, swatch: "#3cd3ff" },
    { value: "dark", label: t.profile.themeDark, Icon: MoonIcon },
    { value: "light", label: t.profile.themeLight, Icon: SunIcon },
    { value: "blue", label: t.profile.themeBlue, Icon: MoonIcon, swatch: "#5b9dff" },
  ];
  return (
    <div
      role="radiogroup"
      aria-label={t.profile.sectionAppearance}
      className="grid grid-cols-4 gap-2 p-2"
    >
      {options.map(({ value, label, Icon, swatch }) => (
        <button
          key={value}
          type="button"
          role="radio"
          aria-checked={theme === value}
          onClick={() => {
            setTheme(value);
            setChoice(value);
          }}
          className={`flex flex-col items-center gap-1 rounded-xl py-3 text-xs ${
            theme === value ? "bg-surface-strong font-semibold text-text" : "text-muted"
          }`}
        >
          <span style={swatch ? { color: swatch } : undefined}>
            <Icon size={20} />
          </span>
          {label}
        </button>
      ))}
    </div>
  );
}
