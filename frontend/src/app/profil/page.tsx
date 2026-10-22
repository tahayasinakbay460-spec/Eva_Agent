"use client";

import Link from "next/link";
import { useState, type ComponentType, type ReactNode } from "react";
import { AppShell, initials } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import {
  CardIcon,
  ChevronRight,
  HeartIcon,
  InfinityIcon,
  LogoutIcon,
  MicIcon,
  MoonIcon,
  ShieldIcon,
  SunIcon,
  UserIcon,
} from "@/components/icons";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { AccountSection } from "@/components/AccountSection";
import { DevicesSection } from "@/components/DevicesSection";
import { logout, type User } from "@/lib/api/client";
import { getTheme, setTheme, type Theme } from "@/lib/theme";

const t = messages();

export default function Page() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <Profile user={state.user} />
    </AppShell>
  );
}

type Item = { href: string; title: string; body: string; Icon: ComponentType<{ size?: number }> };

function Profile({ user }: { user: User }) {
  const account: Item[] = [
    {
      href: "/planlar",
      title: t.billing.profileTitle,
      body: t.billing.profileBody,
      Icon: CardIcon,
    },
    {
      href: "/profil/ses-yuz",
      title: t.profile.mediaTitle,
      body: t.profile.mediaBody,
      Icon: UserIcon,
    },
    { href: "/gorusme", title: t.profile.callTitle, body: t.profile.callBody, Icon: MicIcon },
    {
      href: "/miras",
      title: t.legacy.profileOwner,
      body: t.legacy.profileOwnerBody,
      Icon: InfinityIcon,
    },
    {
      href: "/miras/anahtar",
      title: t.legacy.profileRecipient,
      body: t.legacy.profileRecipientBody,
      Icon: HeartIcon,
    },
    ...(user.role === "admin"
      ? [
          {
            href: "/yonetim",
            title: t.profile.reviewTitle,
            body: t.profile.reviewBody,
            Icon: ShieldIcon,
          },
        ]
      : []),
  ];

  async function signOut() {
    await logout().catch(() => undefined);
    // Sayfayı tamamen yenile: bellekteki oturum bilgisi de temizlensin.
    window.location.assign(window.location.origin);
  }

  return (
    <main className="flex-1 space-y-6 px-4 pb-8 pt-6 lg:px-6">
      <h1 className="font-serif text-2xl font-semibold lg:text-3xl">{t.profile.title}</h1>

      <section className="card flex items-center gap-4 p-5">
        <span className="btn-primary flex h-16 w-16 shrink-0 items-center justify-center rounded-full text-xl font-semibold">
          {initials(user.display_name)}
        </span>
        <div className="min-w-0">
          <p className="truncate font-serif text-xl font-semibold">{user.display_name}</p>
          {user.email && <p className="truncate text-sm text-muted">{user.email}</p>}
        </div>
      </section>

      <Section title={t.profile.sectionAccount}>
        {account.map((item) => (
          <Row key={item.href} {...item} />
        ))}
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

function Row({ href, title, body, Icon }: Item) {
  return (
    <Link href={href} className="flex items-center gap-3 p-4 hover:bg-surface-strong">
      <span className="rounded-full bg-surface-strong p-2 text-accent">
        <Icon size={20} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block font-semibold">{title}</span>
        <span className="block text-xs text-muted">{body}</span>
      </span>
      <ChevronRight size={18} className="text-muted" />
    </Link>
  );
}

function ThemePicker() {
  // Seçim tarayıcıda saklı. Bu ekran oturum yüklendikten sonra yalnızca tarayıcıda çizilir.
  const [theme, setChoice] = useState<Theme>(() =>
    typeof window === "undefined" ? "system" : getTheme(),
  );

  const options: { value: Theme; label: string; Icon: ComponentType<{ size?: number }> }[] = [
    { value: "system", label: t.profile.themeSystem, Icon: UserIcon },
    { value: "dark", label: t.profile.themeDark, Icon: MoonIcon },
    { value: "light", label: t.profile.themeLight, Icon: SunIcon },
  ];
  return (
    <div
      role="radiogroup"
      aria-label={t.profile.sectionAppearance}
      className="grid grid-cols-3 gap-2 p-2"
    >
      {options.map(({ value, label, Icon }) => (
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
          <Icon size={20} />
          {label}
        </button>
      ))}
    </div>
  );
}
