"use client";

import { useEffect, useState } from "react";
import { avatarImageUrl, mediaOptions } from "@/lib/api/client";

/**
 * EVA'nın aurası: nefes alan bir ışık küresi (stili globals.css'te `.aura`). EVA'nın "burada,
 * seni dinliyor" hissini veren imza öğesi. ``speaking`` iken daha hızlı atar.
 */
export function EvaAura({
  className = "",
  speaking = false,
}: {
  className?: string;
  speaking?: boolean;
}) {
  return (
    <div
      aria-hidden="true"
      data-state={speaking ? "speaking" : "idle"}
      className={`aura ${className}`}
    />
  );
}

/**
 * EVA'nın portresi. `frontend/public/eva.jpg` varsa o gösterilir (görselin lisansı bize ait
 * olmalı); yoksa aurası.
 */
export function EvaPortrait({ className = "" }: { className?: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <div
      className={`overflow-hidden ${className.includes("absolute") ? "" : "relative"} ${className}`}
    >
      {failed ? (
        <div className="absolute inset-0 flex items-center justify-center bg-bg-1">
          <div className="absolute inset-0" style={{ background: "var(--hero-glow)" }} />
          <EvaAura className="aspect-square w-[62%]" />
        </div>
      ) : (
        // eslint-disable-next-line @next/next/no-img-element -- isteğe bağlı yerel görsel; yoksa auraya düşer
        <img
          src="/eva.jpg"
          alt=""
          onError={() => setFailed(true)}
          className="absolute inset-0 h-full w-full object-cover object-top"
        />
      )}
    </div>
  );
}

/**
 * EVA'nın şu an seçili yüzü (Sesim/yüzüm ya da katalogdan): fotoğrafı varsa o, yoksa
 * `EvaPortrait` (önce /eva.jpg, o da yoksa aura). Ana sayfada EVA'nın kendisi budur.
 */
export function EvaFace({
  className = "",
  refreshKey = 0,
}: {
  className?: string;
  refreshKey?: number;
}) {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let made: string | null = null;
    mediaOptions()
      .then(async (o) => {
        const key = o.selected.avatar;
        if (!key || (key !== "persona" && !o.avatars.some((a) => a.key === key && a.has_image))) {
          if (!cancelled) setUrl(null);
          return;
        }
        made = await avatarImageUrl(key);
        if (cancelled) URL.revokeObjectURL(made);
        else setUrl(made);
      })
      .catch(() => {
        /* yüklenemezse portre/aura kalır */
      });
    return () => {
      cancelled = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [refreshKey]);

  if (!url) return <EvaPortrait className={className} />;
  return (
    <div className={`relative overflow-hidden ${className}`}>
      {/* eslint-disable-next-line @next/next/no-img-element -- yerel nesne adresi (blob:) */}
      <img src={url} alt="" className="absolute inset-0 h-full w-full object-cover object-top" />
    </div>
  );
}

/**
 * Ana sayfadaki canlı EVA: çerçevesiz, alt kenarı zemine karışan büyük görüntü.
 * Önce `public/eva/<yüz anahtarı>.mp4` (sessiz, sürekli dönen kısa "bekleme" videosu: nefes,
 * göz kırpma, hafif baş hareketi) denenir; yoksa yüzün fotoğrafı çok yavaş "nefes alır";
 * fotoğraf da yoksa EVA'nın aurası. Hareket azaltma açıksa fotoğraf durur.
 */
export function EvaLive({ avatarKey, imageUrl }: { avatarKey: string; imageUrl: string | null }) {
  const [videoFailed, setVideoFailed] = useState<string | null>(null);
  const showVideo = avatarKey !== "" && videoFailed !== avatarKey;

  return (
    // Geniş ekranda dikey fotoğraf enine kırpılırsa yüzün yarısı kalır: ortada dikey bir pencere.
    <div
      aria-hidden="true"
      className="eva-live absolute inset-0 overflow-hidden lg:inset-x-auto lg:left-1/2 lg:aspect-[3/4] lg:-translate-x-1/2"
    >
      {imageUrl ? (
        // eslint-disable-next-line @next/next/no-img-element -- korumalı uçtan gelen blob adresi
        <img
          src={imageUrl}
          alt=""
          className="eva-breathe absolute inset-0 h-full w-full object-cover object-top"
        />
      ) : (
        <div className="absolute inset-0 flex items-start justify-center pt-[18%]">
          <EvaAura className="aspect-square w-[70%] max-w-[360px]" />
        </div>
      )}
      {showVideo && (
        <video
          key={avatarKey}
          src={`/eva/${avatarKey}.mp4`}
          autoPlay
          loop
          muted
          playsInline
          preload="auto"
          onError={() => setVideoFailed(avatarKey)}
          className="absolute inset-0 h-full w-full object-cover object-top"
        />
      )}
      <div className="eva-live-fade absolute inset-0" />
    </div>
  );
}
