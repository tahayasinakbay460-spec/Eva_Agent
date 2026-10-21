"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AppShell, PageHeader } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { ChatIcon, ChevronRight } from "@/components/icons";
import { ErrorText } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { chatHistory, type HistoryItem } from "@/lib/api/client";

const t = messages();

export default function HistoryPage() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <History />
    </AppShell>
  );
}

/** Geçmiş sohbetler ve arama (§10). Yazdıkça kısa bir beklemeyle aranır. */
function History() {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<HistoryItem[] | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const timer = setTimeout(
      () => {
        chatHistory(query.trim() || undefined)
          .then((list) => {
            if (!cancelled) {
              setItems(list);
              setError(false);
            }
          })
          .catch(() => {
            if (!cancelled) setError(true);
          });
      },
      query ? 300 : 0,
    );
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query]);

  return (
    <div className="flex-1 pb-8">
      <PageHeader title={t.history.title} back="/chat" />
      <main className="space-y-4 px-4 pt-4 lg:px-6">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t.history.searchPlaceholder}
          aria-label={t.history.searchPlaceholder}
          maxLength={100}
          className="w-full rounded-2xl border border-border bg-surface px-4 py-3 text-[15px] outline-none focus:border-accent"
        />
        {error && <ErrorText>{t.history.loadFailed}</ErrorText>}
        {items !== null && items.length === 0 && (
          <p className="pt-10 text-center text-sm text-muted">
            {query.trim() ? t.history.noMatch : t.history.empty}
          </p>
        )}
        <ul className="card divide-y divide-border overflow-hidden">
          {items?.map((item) => (
            <li key={item.id}>
              <Link
                href={openHref(item)}
                className="flex items-center gap-3 p-4 hover:bg-surface-strong"
              >
                <span className="rounded-full bg-surface-strong p-2 text-accent">
                  <ChatIcon size={18} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-baseline justify-between gap-2">
                    <span className="truncate font-semibold">{item.persona_name}</span>
                    <span className="shrink-0 text-xs text-muted">
                      {formatDay(item.updated_at)}
                    </span>
                  </span>
                  <span className="mt-0.5 line-clamp-2 block text-sm text-muted">
                    {item.preview}
                  </span>
                </span>
                <ChevronRight size={18} className="text-muted" />
              </Link>
            </li>
          ))}
        </ul>
      </main>
    </div>
  );
}

function openHref(item: HistoryItem): string {
  const params = new URLSearchParams({ sohbet: item.id });
  if (item.persona_type === "character") params.set("karakter", item.persona_id);
  if (item.persona_type === "legacy") params.set("miras", item.persona_id);
  return `/chat?${params}`;
}

function formatDay(iso: string): string {
  return new Date(iso).toLocaleDateString(t.locale, { day: "numeric", month: "short" });
}
