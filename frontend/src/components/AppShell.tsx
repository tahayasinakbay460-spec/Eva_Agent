"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { messages } from "@/i18n";
import type { User } from "@/lib/api/client";
import { EvaAura } from "./EvaPortrait";
import {
  ArrowLeft,
  ChatIcon,
  CompassIcon,
  CreateIcon,
  HeartIcon,
  HistoryIcon,
  HomeIcon,
  InfinityIcon,
  LockIcon,
  ShieldIcon,
  UserIcon,
  VideoIcon,
} from "./icons";

const t = messages();

type NavItem = { href: string; label: string; Icon: (p: { size?: number }) => ReactNode };

const SIDEBAR: readonly NavItem[] = [
  { href: "/", label: t.nav.home, Icon: HomeIcon },
  { href: "/chat", label: t.nav.chat, Icon: ChatIcon },
  { href: "/gorusme", label: t.nav.call, Icon: VideoIcon },
  { href: "/anilar", label: t.nav.memories, Icon: HeartIcon },
  { href: "/kesfet", label: t.explore.title, Icon: CompassIcon },
  { href: "/kesfet/yeni", label: t.nav.create, Icon: CreateIcon },
  { href: "/chat/gecmis", label: t.nav.history, Icon: HistoryIcon },
  { href: "/miras", label: t.nav.legacy, Icon: InfinityIcon },
  { href: "/profil", label: t.nav.you, Icon: UserIcon },
];

// Telefondaki yüzen alt menü: EVA / Keşfet / Oluştur / Geçmiş / Sen.
const BOTTOM: readonly NavItem[] = [
  { href: "/", label: t.nav.eva, Icon: HomeIcon },
  { href: "/kesfet", label: t.explore.title, Icon: CompassIcon },
  { href: "/kesfet/yeni", label: t.nav.create, Icon: CreateIcon },
  { href: "/chat/gecmis", label: t.nav.history, Icon: HistoryIcon },
  { href: "/profil", label: t.nav.you, Icon: UserIcon },
];

function matches(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

/**
 * Menüdeki hangi öğe seçili? Birden çok öğe eşleşirse en uzun adres kazanır: /kesfet/yeni
 * açıkken "Keşfet" değil "Oluştur", /chat/gecmis açıkken "Sohbet" değil "Geçmiş" yanar.
 */
function activeHref(pathname: string, items: readonly NavItem[]): string | null {
  let best: string | null = null;
  for (const { href } of items) {
    if (matches(pathname, href) && (best === null || href.length > best.length)) best = href;
  }
  return best;
}

export function initials(name: string): string {
  return name
    .split(" ")
    .filter(Boolean)
    .map((s) => s[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}

/**
 * Giriş yapmış kullanıcının bütün sayfalarını saran iskelet. Geniş ekranda solda menü ve
 * üstte "özel alan" çubuğu; telefonda altta yüzen, hap biçimli 5 sekmeli menü (`mobileNav`). Sohbet ve görüşme
 * gibi kendi alt çubuğu olan ekranlar telefonda alt menüyü kapatır.
 */
export function AppShell({
  user,
  children,
  mobileNav = true,
  width = "narrow",
}: {
  user: User;
  children: ReactNode;
  mobileNav?: boolean;
  width?: "narrow" | "wide";
}) {
  const pathname = usePathname();
  return (
    <div className="flex min-h-dvh">
      <Sidebar pathname={pathname} isAdmin={user.role === "admin"} />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar user={user} />
        <div
          className={`mx-auto flex w-full flex-1 flex-col ${width === "wide" ? "max-w-6xl" : "max-w-3xl"}`}
        >
          {children}
        </div>
        {mobileNav && <BottomNav pathname={pathname} />}
      </div>
    </div>
  );
}

function Sidebar({ pathname, isAdmin }: { pathname: string; isAdmin: boolean }) {
  const items: readonly NavItem[] = isAdmin
    ? [...SIDEBAR, { href: "/yonetim", label: t.nav.admin, Icon: ShieldIcon }]
    : SIDEBAR;
  const current = activeHref(pathname, items);
  return (
    <aside className="sticky top-0 hidden h-dvh w-64 shrink-0 flex-col border-r border-border bg-bg-1 px-4 py-6 lg:flex">
      <Link href="/" className="flex items-center gap-3 px-2">
        <EvaAura className="h-8 w-8" />
        <span className="wordmark text-3xl leading-none">EVA</span>
      </Link>
      <p className="mt-1 px-2 font-serif text-base italic text-muted">{t.app.tagline}</p>
      <nav aria-label={t.nav.menu} className="mt-8">
        <ul className="space-y-1">
          {items.map(({ href, label, Icon }) => {
            const active = href === current;
            return (
              <li key={href}>
                <Link
                  href={href}
                  aria-current={active ? "page" : undefined}
                  className={`relative flex items-center gap-3 rounded-2xl px-3 py-2.5 text-[15px] transition-colors ${
                    active
                      ? "bg-surface-strong font-semibold text-text"
                      : "text-muted hover:bg-surface hover:text-text"
                  }`}
                >
                  {active && (
                    <span className="btn-primary absolute left-0 top-1/2 h-5 w-1 -translate-y-1/2 rounded-full" />
                  )}
                  <span className={active ? "text-accent" : undefined}>
                    <Icon size={20} />
                  </span>
                  {label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="mt-auto rounded-2xl border border-border bg-surface p-4">
        <LockIcon size={16} className="text-accent" />
        <p className="mt-2 font-serif text-sm italic leading-snug text-muted">
          {t.nav.sidebarNote}
        </p>
      </div>
    </aside>
  );
}

function TopBar({ user }: { user: User }) {
  return (
    <header className="hidden items-center justify-between border-b border-border px-8 py-4 lg:flex">
      <p className="font-serif text-sm italic text-muted">{t.app.tagline}</p>
      <div className="flex items-center gap-6">
        <span className="flex items-center gap-2 text-xs">
          <LockIcon size={18} className="text-muted" />
          <span className="leading-tight">
            <span className="block font-semibold">{t.nav.privateSpace}</span>
            <span className="block text-muted">{t.nav.privateSpaceBody}</span>
          </span>
        </span>
        <Link href="/profil" className="flex items-center gap-2 text-sm font-semibold">
          <span className="btn-primary flex h-9 w-9 items-center justify-center rounded-full text-xs">
            {initials(user.display_name)}
          </span>
          {user.display_name}
        </Link>
      </div>
    </header>
  );
}

function BottomNav({ pathname }: { pathname: string }) {
  const current = activeHref(pathname, BOTTOM);
  return (
    <nav
      aria-label={t.nav.menu}
      className="pointer-events-none sticky bottom-0 z-20 mt-auto px-3 pb-[max(10px,env(safe-area-inset-bottom))] pt-2 lg:hidden"
    >
      <ul className="dock pointer-events-auto mx-auto grid max-w-md grid-cols-5 gap-0.5 rounded-full p-1.5">
        {BOTTOM.map(({ href, label, Icon }) => {
          const active = href === current;
          const create = href === "/kesfet/yeni";
          return (
            <li key={href} className="flex justify-center">
              <Link
                href={href}
                aria-current={active ? "page" : undefined}
                className={`flex w-full flex-col items-center gap-0.5 rounded-full py-1.5 text-[10.5px] leading-tight transition-colors ${
                  active
                    ? "bg-surface-strong font-semibold text-text"
                    : "text-muted hover:text-text"
                }`}
              >
                {create ? (
                  // Oluştur, menünün ortasında küçük renkli bir rozetle öne çıkar.
                  <span className="btn-primary flex h-[26px] w-[26px] items-center justify-center rounded-full">
                    <Icon size={18} />
                  </span>
                ) : (
                  <span
                    className={`flex h-[26px] items-center ${active ? "text-accent" : undefined}`}
                  >
                    <Icon size={22} />
                  </span>
                )}
                {label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** Alt sayfaların üst çubuğu: geri oku, başlık ve sağda isteğe bağlı düğmeler. */
export function PageHeader({
  title,
  back = "/",
  children,
}: {
  title: ReactNode;
  back?: string;
  children?: ReactNode;
}) {
  return (
    <header className="sticky top-0 z-10 flex items-center gap-3 border-b border-border bg-bg-0/85 px-3 py-3 backdrop-blur-xl lg:static lg:border-none lg:bg-transparent lg:px-6 lg:pt-6 lg:backdrop-blur-none">
      <Link
        href={back}
        aria-label={t.nav.back}
        className="rounded-full p-1 text-muted hover:text-text"
      >
        <ArrowLeft />
      </Link>
      <div className="min-w-0 flex-1 truncate font-serif text-lg font-semibold lg:text-2xl">
        {title}
      </div>
      {children}
    </header>
  );
}
