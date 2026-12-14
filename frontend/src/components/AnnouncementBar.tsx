"use client";

import { useEffect, useState } from "react";
import { messages } from "@/i18n";
import { activeAnnouncements } from "@/lib/api/client";
import { CloseIcon } from "./icons";

const t = messages().announcements;
const KEY = "eva.announcements.closed";

type Item = { id: string; title: string; body: string };

function closedIds(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((v) => typeof v === "string") : [];
  } catch {
    return [];
  }
}

// Sayfalar arasında gezerken duyurular yeniden istenmesin.
let pending: Promise<Item[]> | null = null;

async function fetchItems(): Promise<Item[]> {
  const out = await activeAnnouncements();
  // Test aşamasında ekip mesajları okuyabiliyor: kullanıcı bunu bilmeli.
  const notice = out.messages_visible_to_team
    ? [{ id: "team-can-read", title: t.testTitle, body: t.testBody }]
    : [];
  return [...notice, ...out.items];
}

/** Adminin duyuruları ve test bildirimi; kapatılan, bu tarayıcıda bir daha görünmez. */
export function AnnouncementBar() {
  const [items, setItems] = useState<Item[]>([]);

  useEffect(() => {
    let cancelled = false;
    pending ??= fetchItems();
    pending
      .then((all) => {
        const closed = new Set(closedIds());
        if (!cancelled) setItems(all.filter((i) => !closed.has(i.id)));
      })
      .catch(() => {
        pending = null;
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function close(id: string) {
    setItems((list) => list.filter((i) => i.id !== id));
    try {
      localStorage.setItem(KEY, JSON.stringify([...closedIds(), id].slice(-50)));
    } catch {
      /* depolama kapalıysa yalnızca bu sayfada kapanır */
    }
  }

  const item = items[0];
  if (!item) return null;
  return (
    <div role="status" className="flex items-start gap-3 bg-accent/15 px-4 py-2.5 text-sm">
      <p className="min-w-0 flex-1">
        <span className="font-semibold">{item.title}</span>{" "}
        <span className="text-muted">{item.body}</span>
      </p>
      <button
        type="button"
        onClick={() => close(item.id)}
        aria-label={t.close}
        className="shrink-0 rounded-full p-1 text-muted hover:text-text"
      >
        <CloseIcon size={16} />
      </button>
    </div>
  );
}
