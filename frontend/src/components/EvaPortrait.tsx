"use client";

import { useState } from "react";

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
