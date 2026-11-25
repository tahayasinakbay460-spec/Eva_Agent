"use client";

import { useEffect, useRef } from "react";

/**
 * "Google ile devam et" düğmesi (Google Identity Services, ADR 0016). Düğmeyi Google'ın
 * kendi script'i çizer; tıklanınca Google bir kimlik token'ı (JWT) verir, biz onu backend'e
 * yollarız ve backend doğrular. Token tarayıcıda saklanmaz.
 */

type CredentialResponse = { credential: string };
type GoogleId = {
  initialize(config: {
    client_id: string;
    callback: (response: CredentialResponse) => void;
    ux_mode?: "popup" | "redirect";
    context?: "signin" | "signup" | "use";
  }): void;
  renderButton(
    parent: HTMLElement,
    options: {
      type?: "standard" | "icon";
      theme?: "outline" | "filled_blue" | "filled_black";
      size?: "large" | "medium" | "small";
      text?: "signin_with" | "signup_with" | "continue_with" | "signin";
      shape?: "rectangular" | "pill" | "circle" | "square";
      width?: number;
      locale?: string;
    },
  ): void;
};

declare global {
  interface Window {
    google?: { accounts: { id: GoogleId } };
  }
}

const SCRIPT_URL = "https://accounts.google.com/gsi/client";
let loading: Promise<GoogleId> | null = null;

function loadGoogle(): Promise<GoogleId> {
  loading ??= new Promise((resolve, reject) => {
    if (window.google?.accounts?.id) {
      resolve(window.google.accounts.id);
      return;
    }
    const script = document.createElement("script");
    script.src = SCRIPT_URL;
    script.async = true;
    script.onload = () =>
      window.google?.accounts?.id
        ? resolve(window.google.accounts.id)
        : reject(new Error("google_unavailable"));
    script.onerror = () => {
      loading = null; // sonraki denemede yeniden yüklensin
      reject(new Error("google_unavailable"));
    };
    document.head.appendChild(script);
  });
  return loading;
}

export function GoogleButton({
  clientId,
  locale,
  onCredential,
  onUnavailable,
}: {
  clientId: string;
  locale: string;
  onCredential: (credential: string) => void;
  onUnavailable: () => void;
}) {
  const holder = useRef<HTMLDivElement>(null);
  // Google geri çağrısı bir kez kurulur; her zaman en güncel fonksiyonu çağırsın
  // (ör. kullanıcı onay kutusunu sonradan işaretlemiş olabilir).
  const latest = useRef(onCredential);
  useEffect(() => {
    latest.current = onCredential;
  }, [onCredential]);

  useEffect(() => {
    let cancelled = false;
    loadGoogle()
      .then((google) => {
        if (cancelled || !holder.current) return;
        google.initialize({
          client_id: clientId,
          callback: (response) => latest.current(response.credential),
          ux_mode: "popup",
          context: "use",
        });
        const dark = document.documentElement.dataset.theme
          ? document.documentElement.dataset.theme === "dark"
          : window.matchMedia("(prefers-color-scheme: dark)").matches;
        google.renderButton(holder.current, {
          type: "standard",
          theme: dark ? "filled_black" : "outline",
          size: "large",
          text: "continue_with",
          shape: "pill",
          width: Math.min(400, holder.current.clientWidth || 320),
          locale,
        });
      })
      .catch(() => {
        if (!cancelled) onUnavailable();
      });
    return () => {
      cancelled = true;
    };
  }, [clientId, locale, onUnavailable]);

  return <div ref={holder} className="flex min-h-11 w-full justify-center" />;
}
