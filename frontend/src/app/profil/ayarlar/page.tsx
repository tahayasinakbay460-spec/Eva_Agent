"use client";

import Link from "next/link";
import { useState, type ComponentType, type ReactNode } from "react";
import { AppShell, PageHeader } from "@/components/AppShell";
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
      <Settings user={state.user} />
    </AppShell>
  );
}

type Item = { href: string; title: string; body: string; Icon: ComponentType<{ size?: number }> };

/**
 * Ayarlar ("Sen" ekranındaki dişli): plan, ses ve yüz, görüşme, Miras, görünüm, cihazlar,
 * hesap (dışa aktar / sil) ve çıkış. Eski profil ekranının bütün işlevleri burada.
 */
function Settings({ user }: { user: User }) {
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

  const legacy: Item[] = [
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
  ];

  async function signOut() {
    await logout().catch(() => undefined);
    // Sayfayı tamamen yenile: bellekteki oturum bilgisi de temizlensin.
    window.location.assign(window.location.origin);
  }

  return (
    <div className="flex-1 pb-8">
      <PageHeader title={t.settings.title} back="/profil" />
      <main className="space-y-6 px-4 pt-5 lg:px-6">
        {user.email && (
          <p className="px-1 text-sm text-muted">
            {user.display_name} · {user.email}
          </p>
        )}

        <Section title={t.profile.sectionAccount}>
          {account.map((item) => (
            <Row key={item.href} {...item} />
          ))}
        </Section>

        <Section title={t.settings.sectionLegacy}>
          {legacy.map((item) => (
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
    </div>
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
