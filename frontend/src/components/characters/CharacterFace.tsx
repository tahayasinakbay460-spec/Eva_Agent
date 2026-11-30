"use client";

import { useEffect, useState } from "react";
import { avatarImageUrl, characterFaceUrl } from "@/lib/api/client";

/** Karakterin yüz görseli; yoksa adının baş harfi. Görsel korumalı uçtan geçici blob olarak gelir. */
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
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    if (!hasFace && !catalogAvatar) return;
    let url: string | null = null;
    let cancelled = false;
    (hasFace ? characterFaceUrl(id) : avatarImageUrl(catalogAvatar as string))
      .then((u) => {
        url = u;
        if (!cancelled) setSrc(u);
        else URL.revokeObjectURL(u);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      setSrc(null);
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, hasFace, catalogAvatar]);

  if ((hasFace || catalogAvatar) && src) {
    // eslint-disable-next-line @next/next/no-img-element -- korumalı uçtan gelen geçici blob adresi
    return <img src={src} alt="" className={`${className} object-cover`} />;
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
