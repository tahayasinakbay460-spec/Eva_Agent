"use client";

import { useCallback, useEffect, useState } from "react";
import { messages } from "@/i18n";
import {
  listSessions,
  revokeOtherSessions,
  revokeSession,
  type SessionInfo,
} from "@/lib/api/client";
import { PhoneIcon } from "./icons";
import { ErrorText } from "./ui";

const t = messages().devices;

/** Profil → Cihazlarım: açık oturumlar ve uzaktan çıkış (§11.2). */
export function DevicesSection() {
  const [sessions, setSessions] = useState<SessionInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    try {
      setSessions(await listSessions());
      setError(null);
    } catch {
      setError(t.loadFailed);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    listSessions()
      .then((list) => {
        if (!cancelled) setSessions(list);
      })
      .catch(() => {
        if (!cancelled) setError(t.loadFailed);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
      await reload();
    } catch {
      setError(t.failed);
    } finally {
      setBusy(false);
    }
  }

  const others = sessions?.filter((s) => !s.current) ?? [];

  return (
    <div className="divide-y divide-border">
      {sessions?.map((s) => (
        <div key={s.id} className="flex items-center gap-3 p-4">
          <span className="rounded-full bg-surface-strong p-2 text-accent">
            <PhoneIcon size={18} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">{s.device_label ?? t.unknownDevice}</span>
            <span className="block text-xs text-muted">
              {s.current
                ? t.thisDevice
                : t.lastUsed.replace("{when}", formatWhen(s.last_used_at ?? s.created_at))}
            </span>
          </span>
          {!s.current && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void run(() => revokeSession(s.id))}
              className="rounded-full border border-border px-3 py-1.5 text-xs font-semibold text-danger disabled:opacity-50"
            >
              {t.signOut}
            </button>
          )}
        </div>
      ))}
      {others.length > 1 && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void run(revokeOtherSessions)}
          className="w-full p-4 text-left text-sm font-semibold text-danger disabled:opacity-50"
        >
          {t.signOutOthers}
        </button>
      )}
      {error && (
        <div className="p-4">
          <ErrorText>{error}</ErrorText>
        </div>
      )}
    </div>
  );
}

function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString(messages().locale, {
    day: "numeric",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
  });
}
