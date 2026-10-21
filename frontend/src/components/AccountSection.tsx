"use client";

import { useState } from "react";
import { messages } from "@/i18n";
import { deleteAccount, exportAccountUrl } from "@/lib/api/client";
import { ChevronRight, ImageIcon, TrashIcon } from "./icons";
import { StepUpCancelled, useStepUp } from "./StepUpSheet";
import { ErrorText } from "./ui";

const t = messages().account;

/** Profil → Gizlilik ve hesap: verilerimi indir, hesabımı sil (§6.4). İkisi de kimlik
 * doğrulamasını yeniden ister; silme ayrıca "SİL" yazdırır. */
export function AccountSection() {
  const { ensure, sheet } = useStepUp();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  async function download() {
    setBusy(true);
    setError(null);
    try {
      const url = await ensure(() => exportAccountUrl());
      const a = document.createElement("a");
      a.href = url;
      a.download = "eva-verilerim.json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (err) {
      if (!(err instanceof StepUpCancelled)) setError(t.exportFailed);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => void download()}
        disabled={busy}
        className="flex w-full items-center gap-3 p-4 text-left hover:bg-surface-strong disabled:opacity-60"
      >
        <span className="rounded-full bg-surface-strong p-2 text-accent">
          <ImageIcon size={20} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block font-semibold">{t.exportTitle}</span>
          <span className="block text-xs text-muted">{t.exportBody}</span>
        </span>
        <ChevronRight size={18} className="text-muted" />
      </button>
      <button
        type="button"
        onClick={() => setDeleting(true)}
        className="flex w-full items-center gap-3 p-4 text-left hover:bg-surface-strong"
      >
        <span className="rounded-full bg-danger/10 p-2 text-danger">
          <TrashIcon size={20} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-danger">{t.deleteTitle}</span>
          <span className="block text-xs text-muted">{t.deleteBody}</span>
        </span>
        <ChevronRight size={18} className="text-muted" />
      </button>
      {error && (
        <div className="px-4 pb-3">
          <ErrorText>{error}</ErrorText>
        </div>
      )}
      {deleting && <DeleteSheet ensure={ensure} onClose={() => setDeleting(false)} />}
      {sheet}
    </>
  );
}

function DeleteSheet({
  ensure,
  onClose,
}: {
  ensure: <T>(action: () => Promise<T>) => Promise<T>;
  onClose: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirmed = typed.trim().toLocaleUpperCase("tr-TR") === t.deleteWord;

  async function confirm() {
    if (!confirmed || busy) return;
    setBusy(true);
    setError(null);
    try {
      await ensure(() => deleteAccount());
      alertlessGoodbye();
    } catch (err) {
      if (!(err instanceof StepUpCancelled)) setError(t.deleteFailed);
      setBusy(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="delete-title"
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 p-4 sm:items-center"
    >
      <div className="w-full max-w-md space-y-4 rounded-3xl border border-border bg-bg-0 p-5">
        <h2 id="delete-title" className="font-serif text-xl font-semibold">
          {t.deleteSheetTitle}
        </h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-muted">
          {t.deleteSheetItems.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
        <label className="block text-sm">
          <span className="text-muted">{t.deleteTypeLabel}</span>
          <input
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            autoComplete="off"
            className="mt-1 w-full rounded-xl border border-border bg-surface px-4 py-3 text-base outline-none focus:border-danger"
          />
        </label>
        {error && <ErrorText>{error}</ErrorText>}
        <button
          type="button"
          onClick={() => void confirm()}
          disabled={!confirmed || busy}
          className="w-full rounded-xl bg-danger py-3 font-semibold text-white disabled:opacity-40"
        >
          {t.deleteConfirm}
        </button>
        <button
          type="button"
          onClick={onClose}
          disabled={busy}
          className="w-full py-1 text-sm text-muted"
        >
          {t.cancel}
        </button>
      </div>
    </div>
  );
}

/** Silindikten sonra: bu cihazdaki her şeyi bırakıp giriş ekranına dön. */
function alertlessGoodbye() {
  try {
    sessionStorage.setItem("eva.notice", t.deleted);
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith("eva.") && key !== "eva.theme") localStorage.removeItem(key);
    }
  } catch {
    /* depolama kapalıysa da çıkış yapılır */
  }
  window.location.assign(window.location.origin);
}
