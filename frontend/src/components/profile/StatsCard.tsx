"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { CoinIcon, GiftIcon, TargetIcon } from "@/components/icons";
import { Sheet } from "@/components/ui";
import { messages } from "@/i18n";

const t = messages();
const ty = t.you;

/**
 * "Sen" ekranındaki üç sütunlu özet kartı: Krediler / Görevler / Davet et.
 * Krediler gerçek bakiyeyi gösterir ve /planlar'a gider. Görevler ve Davet et şimdilik
 * yalnızca arayüz: dokununca `onTasks` / `onInvite` çağrılır; davet sistemi gelince sayfa bu
 * geri çağırmayı gerçek akışa bağlar, `inviteReward` da ödülü (ör. "+10 dk") gösterir.
 */
export function StatsCard({
  credits,
  onTasks,
  onInvite,
  tasksBadge = ty.tasksBadge,
  inviteReward = ty.inviteReward,
}: {
  // null: bakiye henüz yüklenmedi ya da alınamadı.
  credits: string | null;
  onTasks: () => void;
  onInvite: () => void;
  tasksBadge?: string;
  inviteReward?: string;
}) {
  return (
    <section
      aria-label={ty.statsLabel}
      className="card grid grid-cols-3 divide-x divide-border overflow-hidden"
    >
      <Link href="/planlar" className="hover:bg-surface-strong">
        <Stat icon={<CoinIcon size={20} />} label={ty.credits}>
          {credits ?? "—"}
        </Stat>
      </Link>
      <button type="button" onClick={onTasks} className="hover:bg-surface-strong">
        <Stat icon={<TargetIcon size={20} />} label={ty.tasks}>
          <span className="rounded-full bg-accent/15 px-2 py-0.5 text-[11px] font-semibold text-accent">
            {tasksBadge}
          </span>
        </Stat>
      </button>
      <button type="button" onClick={onInvite} className="hover:bg-surface-strong">
        <Stat icon={<GiftIcon size={20} />} label={ty.invite}>
          <span className="text-xs font-semibold text-accent">{inviteReward}</span>
        </Stat>
      </button>
    </section>
  );
}

function Stat({ icon, label, children }: { icon: ReactNode; label: string; children: ReactNode }) {
  return (
    <span className="flex h-full flex-col items-center justify-center gap-1 px-2 py-4 text-center">
      <span className="text-accent">{icon}</span>
      <span className="flex min-h-6 items-center text-lg font-semibold leading-none">
        {children}
      </span>
      <span className="text-xs text-muted">{label}</span>
    </span>
  );
}

/**
 * Davet penceresi. Davet sistemi gelene kadar "yakında" der; `children` verilirse (ör. davet
 * kodu ve paylaş düğmesi) açıklamanın altında o gösterilir.
 */
export function InviteSheet({ onClose, children }: { onClose: () => void; children?: ReactNode }) {
  return (
    <Sheet title={ty.inviteTitle} onClose={onClose}>
      <div className="flex flex-col items-center gap-3 pb-2 text-center">
        <span className="btn-primary flex h-16 w-16 items-center justify-center rounded-full">
          <GiftIcon size={30} />
        </span>
        <p className="max-w-sm text-[15px] text-muted">{ty.inviteBody}</p>
        {children ?? (
          <button
            type="button"
            onClick={onClose}
            className="btn-primary mt-2 w-full rounded-2xl py-3 font-semibold"
          >
            {t.common.ok}
          </button>
        )}
      </div>
    </Sheet>
  );
}

/** Henüz arka ucu olmayan özellikler için kısa "yakında" penceresi. */
export function ComingSoonSheet({
  title,
  body,
  onClose,
}: {
  title: string;
  body: string;
  onClose: () => void;
}) {
  return (
    <Sheet title={title} onClose={onClose}>
      <p className="text-[15px] text-muted">{body}</p>
      <button
        type="button"
        onClick={onClose}
        className="btn-primary mt-5 w-full rounded-2xl py-3 font-semibold"
      >
        {t.common.ok}
      </button>
    </Sheet>
  );
}
