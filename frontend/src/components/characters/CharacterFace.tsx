"use client";

import { useEffect, useState } from "react";
import { avatarImageUrl, characterFaceUrl } from "@/lib/api/client";

/*
 * Görseller korumalı uçtan geçici blob adresi olarak gelir. Aynı görsel her kartta ve her sayfa
 * geçişinde yeniden indirilmesin diye adresler sayfa açık kaldıkça burada tutulur (az sayıda,
 * küçük görsel). Karakterin yüzü değişince ``forgetCharacterFace`` eski adresi bırakır.
 */
const cache = new Map<string, Promise<string>>();

function load(key: string, fetcher: () => Promise<string>): Promise<string> {
  let hit = cache.get(key);
  if (!hit) {
    hit = fetcher();
    cache.set(key, hit);
    // Hata olursa saklama: bir sonraki gösterimde yeniden denensin.
    hit.catch(() => cache.delete(key));
  }
  return hit;
}

/** Karakterin yüzü yüklenince/silinince çağrılır (form). */
export function forgetCharacterFace(id: string): void {
  const key = `character:${id}`;
  const hit = cache.get(key);
  cache.delete(key);
  hit?.then((u) => URL.revokeObjectURL(u)).catch(() => undefined);
}

/** Karakterin yüz görseli; yoksa adının baş harfi. Görsel gelene kadar soluk bir yer tutucu. */
export function CharacterFace({
  id,
  name,
  hasFace,
  catalogAvatar = null,
  className = "h-12 w-12 rounded-full",
  variant = "initial",
}: {
  id: string;
  name: string;
  hasFace: boolean;
  // Hazır karakterlerde yüz config/media.yaml kataloğundan gelir.
  catalogAvatar?: string | null;
  className?: string;
  // "portrait": görsel yoksa büyük harfli, renk geçişli dikey kart yer tutucusu (Keşfet).
  variant?: "initial" | "portrait";
}) {
  const key = hasFace ? `character:${id}` : catalogAvatar ? `catalog:${catalogAvatar}` : null;
  const [loaded, setLoaded] = useState<{ key: string; src: string } | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    if (key === null) return;
    let cancelled = false;
    load(key, () => (hasFace ? characterFaceUrl(id) : avatarImageUrl(catalogAvatar as string)))
      .then((src) => {
        if (!cancelled) setLoaded({ key, src });
      })
      .catch(() => {
        if (!cancelled) setFailed(key);
      });
    return () => {
      cancelled = true;
    };
  }, [key, id, hasFace, catalogAvatar]);

  if (key !== null && loaded?.key === key) {
    // eslint-disable-next-line @next/next/no-img-element -- korumalı uçtan gelen geçici blob adresi
    return <img src={loaded.src} alt="" className={`${className} object-cover`} />;
  }
  if (key !== null && failed !== key) {
    // Görsel var, yolda: baş harf yerine soluk yer tutucu ("resim yok" sanılmasın).
    return <span aria-hidden className={`${className} block animate-pulse bg-surface-strong`} />;
  }
  if (variant === "portrait") {
    return (
      <span
        className={`${className} portrait-placeholder flex items-center justify-center pb-[35%] font-serif text-6xl font-semibold text-white/85`}
      >
        {name.slice(0, 1).toUpperCase()}
      </span>
    );
  }
  return (
    <span
      className={`${className} flex shrink-0 items-center justify-center btn-primary text-sm font-bold`}
    >
      {name.slice(0, 1).toUpperCase()}
    </span>
  );
}
