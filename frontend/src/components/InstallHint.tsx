"use client";

import { useEffect, useState } from "react";
import { CloseIcon } from "@/components/icons";
import { messages } from "@/i18n";

const t = messages().install;
const KEY = "eva.installHint";

/** Chrome/Android'in "yükle" olayı (standart tiplerde yok). */
type InstallEvent = Event & { prompt: () => Promise<void> };

function initial(): "ios" | "hidden" {
  if (typeof window === "undefined") return "hidden";
  try {
    if (localStorage.getItem(KEY) === "closed") return "hidden";
  } catch {
    /* depolama kapalıysa ipucu yine gösterilebilir */
  }
  const standalone =
    window.matchMedia("(display-mode: standalone)").matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true;
  if (standalone) return "hidden";
  return /iPhone|iPad|iPod/.test(navigator.userAgent) ? "ios" : "hidden";
}

/**
 * Ana ekrana ekle ipucu: iPhone'da "Paylaş → Ana Ekrana Ekle" tarifi, Android/Chrome'da tek
 * dokunuşla "Yükle". Uygulama olarak açıldıysa ya da kapatıldıysa görünmez.
 */
export function InstallHint() {
  const [mode, setMode] = useState<"ios" | "android" | "hidden">(initial);
  const [event, setEvent] = useState<InstallEvent | null>(null);

  useEffect(() => {
    function onPrompt(e: Event) {
      e.preventDefault();
      try {
        if (localStorage.getItem(KEY) === "closed") return;
      } catch {
        /* yok say */
      }
      setEvent(e as InstallEvent);
      setMode("android");
    }
    window.addEventListener("beforeinstallprompt", onPrompt);
    return () => window.removeEventListener("beforeinstallprompt", onPrompt);
  }, []);

  function close() {
    setMode("hidden");
    try {
      localStorage.setItem(KEY, "closed");
    } catch {
      /* yok say */
    }
  }

  if (mode === "hidden") return null;

  return (
    <div className="mx-6 mt-5 flex items-center gap-3 rounded-2xl bg-surface-strong p-3 lg:mx-10">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src="/icons/icon-192.png" alt="" className="h-10 w-10 shrink-0 rounded-xl" />
      <div className="min-w-0 flex-1 text-sm">
        <p className="font-semibold">{t.title}</p>
        <p className="text-xs text-muted">{mode === "ios" ? t.ios : t.android}</p>
      </div>
      {mode === "android" && event && (
        <button
          type="button"
          onClick={() => {
            void event.prompt().finally(close);
          }}
          className="btn-primary shrink-0 rounded-full px-4 py-2 text-sm font-semibold"
        >
          {t.install}
        </button>
      )}
      <button
        type="button"
        onClick={close}
        aria-label={t.close}
        className="shrink-0 p-1 text-muted hover:text-text"
      >
        <CloseIcon size={18} />
      </button>
    </div>
  );
}
