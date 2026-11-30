"use client";

/**
 * Keşfet ve profil ızgaralarındaki dikey (3:4) karakter kartı. Görsel kartın tamamını
 * kaplar; altta koyu bir geçişin üstünde ad, iki satırlık açıklama ve etiketler durur.
 * Kartın kendisi sohbeti açar; sağ üstteki (i) düğmesi bilgi penceresini açar.
 */

import Link from "next/link";
import type { ReactNode } from "react";
import { InfoIcon, PlusIcon } from "@/components/icons";
import { messages } from "@/i18n";
import type { Character } from "@/lib/api/client";
import { CharacterFace } from "./CharacterFace";

const t = messages();

export function PortraitCard({
  href,
  title,
  description,
  tags,
  image,
  onInfo,
}: {
  href: string;
  title: string;
  description: string;
  tags: string[];
  image: ReactNode;
  onInfo?: () => void;
}) {
  return (
    <div className="group relative aspect-[3/4] overflow-hidden rounded-[22px] border border-border bg-bg-2 shadow-[0_10px_30px_rgba(0,0,0,0.18)]">
      <div className="absolute inset-0 transition-transform duration-500 group-hover:scale-[1.03]">
        {image}
      </div>
      <div className="portrait-fade pointer-events-none absolute inset-0" />
      {/* Bütün kart tek bir bağlantı; bilgi düğmesi onun üstünde ayrı durur (iç içe öğe yok). */}
      <Link href={href} className="absolute inset-0 flex flex-col justify-end p-3 text-white">
        <span className="truncate font-serif text-[17px] font-semibold leading-tight">{title}</span>
        {description && (
          <span className="mt-1 line-clamp-2 text-[12px] leading-snug text-white/75">
            {description}
          </span>
        )}
        {tags.length > 0 && (
          <span className="mt-1.5 flex flex-wrap gap-x-1.5 gap-y-0.5 text-[11px] font-medium text-white/60">
            {tags.map((tag) => (
              <span key={tag}>{tag}</span>
            ))}
          </span>
        )}
      </Link>
      {onInfo && (
        <button
          type="button"
          onClick={onInfo}
          aria-label={`${t.explore.info}: ${title}`}
          className="glass-chip absolute right-2.5 top-2.5 flex h-8 w-8 items-center justify-center rounded-full"
        >
          <InfoIcon size={17} />
        </button>
      )}
    </div>
  );
}

/** Bir karakterin kartta gösterilen etiketleri; yalnızca API'nin verdiği alanlardan türer. */
export function characterTags(c: Character): string[] {
  const tags: string[] = [];
  if (c.builtin) tags.push(t.explore.tags.builtin);
  tags.push(c.time_awareness === "in_era" ? t.explore.tags.era : t.explore.tags.present);
  if (c.is_mine) tags.push(t.explore.tags.mine);
  if (c.visibility === "private") tags.push(t.explore.tags.private);
  return tags;
}

export function CharacterCard({
  character: c,
  onInfo,
}: {
  character: Character;
  onInfo: () => void;
}) {
  return (
    <PortraitCard
      href={`/chat?karakter=${c.id}`}
      title={c.name}
      description={c.identity}
      tags={characterTags(c)}
      onInfo={onInfo}
      image={
        <CharacterFace
          id={c.id}
          name={c.name}
          hasFace={c.has_face}
          catalogAvatar={c.catalog_avatar}
          variant="portrait"
          className="h-full w-full"
        />
      }
    />
  );
}

/** Izgaranın sonunda kesik çizgili "yeni karakter" kartı. */
export function CreateCard({ label }: { label: string }) {
  return (
    <Link
      href="/kesfet/yeni"
      className="flex aspect-[3/4] flex-col items-center justify-center gap-3 rounded-[22px] border-2 border-dashed border-border text-muted transition-colors hover:border-accent hover:text-text"
    >
      <span className="btn-primary flex h-12 w-12 items-center justify-center rounded-full">
        <PlusIcon size={24} />
      </span>
      <span className="px-3 text-center text-sm font-semibold">{label}</span>
    </Link>
  );
}

/** Yüklenirken kartların yerini tutan soluk kutular. */
export function CardSkeletons({ count = 4 }: { count?: number }) {
  return (
    <>
      {Array.from({ length: count }, (_, i) => (
        <li
          key={i}
          aria-hidden
          className="aspect-[3/4] animate-pulse rounded-[22px] bg-surface-strong"
        />
      ))}
    </>
  );
}
