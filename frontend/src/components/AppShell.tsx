"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { messages } from "@/i18n";
import type { User } from "@/lib/api/client";
import {
  ArrowLeft,
  ChatIcon,
  CompassIcon,
  HeartIcon,
  HomeIcon,
  InfinityIcon,
  LeafIcon,
  LockIcon,
  ShieldIcon,
  UserIcon,
  VideoIcon,
} from "./icons";

const t = messages();

const SIDEBAR = [
  { href: "/", label: t.nav.home, Icon: HomeIcon },
  { href: "/chat", label: t.nav.chat, Icon: ChatIcon },
  { href: "/gorusme", label: t.nav.call, Icon: VideoIcon },
  { href: "/anilar", label: t.nav.memories, Icon: HeartIcon },
  { href: "/kesfet", label: t.nav.explore, Icon: CompassIcon },
  { href: "/miras", label: t.nav.legacy, Icon: InfinityIcon },
  { href: "/profil", label: t.nav.profile, Icon: UserIcon },
] as const;

const BOTTOM = [
  { href: "/", label: t.nav.home, Icon: HomeIcon },
  { href: "/chat", label: t.nav.chat, Icon: ChatIcon },
  { href: "/anilar", label: t.nav.memories, Icon: HeartIcon },
  { href: "/kesfet", label: t.nav.explore, Icon: CompassIcon },
  { href: "/profil", label: t.nav.profile, Icon: UserIcon },
] as const;

/** Bir menü öğesi o anki sayfayı mı (ya da alt sayfalarından birini mi) gösteriyor? */
function isActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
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
 * üstte "özel alan" çubuğu; telefonda altta 5 sekmeli menü (`mobileNav`). Sohbet ve görüşme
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
  const items = isAdmin
    ? [...SIDEBAR, { href: "/yonetim", label: t.nav.admin, Icon: ShieldIcon }]
    : SIDEBAR;
  return (
    <aside className="sticky top-0 hidden h-dvh w-64 shrink-0 flex-col border-r border-border bg-bg-1 px-4 py-6 lg:flex">
      <Link href="/" className="flex items-center gap-2 px-2">
        <LeafIcon size={22} className="text-amber" />
        <span className="wordmark text-3xl leading-none">EVA</span>
      </Link>
      <p className="mt-1 px-2 font-script text-lg text-muted">{t.app.tagline}</p>
      <nav aria-label={t.nav.menu} className="mt-8">
        <ul className="space-y-1">
          {items.map(({ href, label, Icon }) => {
            const active = isActive(pathname, href);
            return (
              <li key={href}>
                <Link
                  href={href}
                  aria-current={active ? "page" : undefined}
                  className={`flex items-center gap-3 rounded-xl px-3 py-2.5 text-[15px] transition-colors ${
                    active
                      ? "bg-surface-strong font-semibold text-text"
                      : "text-muted hover:bg-surface hover:text-text"
                  }`}
                >
                  <Icon size={20} className={active ? "text-accent" : undefined} />
                  {label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="mt-auto px-2 text-center">
        <LeafIcon size={18} className="mx-auto text-amber" />
        <p className="mt-2 font-serif text-sm italic text-muted">{t.nav.sidebarNote}</p>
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
  return (
    <nav
      aria-label={t.nav.menu}
      className="sticky bottom-0 z-20 mt-auto border-t border-border bg-bg-0/90 px-2 pb-[max(8px,env(safe-area-inset-bottom))] pt-2 backdrop-blur-xl lg:hidden"
    >
      <ul className="mx-auto grid max-w-md grid-cols-5">
        {BOTTOM.map(({ href, label, Icon }) => {
          const active = isActive(pathname, href);
          return (
            <li key={href} className="flex justify-center">
              <Link
                href={href}
                aria-current={active ? "page" : undefined}
                className={`flex flex-col items-center gap-1 px-2 py-1 text-[11px] ${
                  active ? "font-semibold text-accent" : "text-muted"
                }`}
              >
                <Icon size={22} />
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
