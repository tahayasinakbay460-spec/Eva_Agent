"use client";

import { messages } from "@/i18n";

const t = messages().offline;

/** Beklenmedik bir hata sayfayı düşürürse: boş ekran yerine sade bir mesaj ve yeniden dene.
 * Hatanın ayrıntısı kullanıcıya gösterilmez. */
export default function ErrorPage({ reset }: { error: Error; reset: () => void }) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
      <div className="wordmark text-4xl">EVA</div>
      <p className="font-semibold">{t.errorTitle}</p>
      <p className="max-w-xs text-sm text-muted">{t.errorBody}</p>
      <button
        type="button"
        onClick={reset}
        className="btn-primary rounded-xl px-6 py-2.5 text-sm font-semibold"
      >
        {t.retry}
      </button>
    </main>
  );
}
