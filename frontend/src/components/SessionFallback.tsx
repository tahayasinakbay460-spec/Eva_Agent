"use client";

import type { SessionState } from "@/hooks/useSession";
import { messages } from "@/i18n";

const t = messages();

/** Oturum hazır değilken her sayfanın gösterdiği ekran: yüklenirken logo, sunucuya
 * ulaşılamıyorsa "tekrar dene". Boş beyaz sayfa yerine. */
export function SessionFallback({
  state,
  retry,
}: {
  state: Exclude<SessionState, { status: "ready" } | { status: "needs_onboarding" }>;
  retry: () => void;
}) {
  if (state.status === "loading") {
    return (
      <main className="flex min-h-dvh items-center justify-center" aria-busy="true">
        <div className="wordmark animate-pulse text-5xl">EVA</div>
      </main>
    );
  }
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
      <div className="wordmark text-4xl">EVA</div>
      <p className="font-semibold">{t.offline.title}</p>
      <p className="max-w-xs text-sm text-muted">{t.offline.body}</p>
      <button
        type="button"
        onClick={retry}
        className="btn-primary rounded-xl px-6 py-2.5 text-sm font-semibold"
      >
        {t.offline.retry}
      </button>
    </main>
  );
}
