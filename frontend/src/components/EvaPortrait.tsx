"use client";

import { useId, useState } from "react";

/**
 * EVA'nın portresi. `frontend/public/eva.jpg` varsa o gösterilir (görselin lisansı bize ait
 * olmalı); yoksa yumuşak ışıklı, soyut bir siluet çizilir.
 */
export function EvaPortrait({ className = "" }: { className?: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <div
      className={`overflow-hidden bg-bg-2 ${className.includes("absolute") ? "" : "relative"} ${className}`}
    >
      {failed ? (
        <Silhouette />
      ) : (
        // eslint-disable-next-line @next/next/no-img-element -- isteğe bağlı yerel görsel; yoksa siluete düşer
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

function Silhouette() {
  // Sayfada birden çok portre olabilir: renk geçişinin kimliği her birinde ayrı olmalı.
  const gradient = `eva-sil-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  return (
    <>
      <div className="absolute inset-0" style={{ background: "var(--hero-glow)" }} />
      <svg
        viewBox="0 0 200 240"
        aria-hidden="true"
        className="absolute bottom-0 left-1/2 h-[88%] -translate-x-1/2 text-accent-2 opacity-80"
      >
        <defs>
          <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="currentColor" stopOpacity="0.9" />
            <stop offset="1" stopColor="currentColor" stopOpacity="0.15" />
          </linearGradient>
        </defs>
        <path
          fill={`url(#${gradient})`}
          d="M100 30c-24 0-40 18-40 44 0 14 4 26 11 35-6 4-11 10-13 18-25 8-44 26-48 52v61h180v-61c-4-26-23-44-48-52-2-8-7-14-13-18 7-9 11-21 11-35 0-26-16-44-40-44Z"
        />
      </svg>
    </>
  );
}
