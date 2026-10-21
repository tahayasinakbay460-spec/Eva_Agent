"use client";

import { useEffect, useState } from "react";
import { messages } from "@/i18n";
import { getRelationship, listPersonas, type Relationship } from "@/lib/api/client";
import { HeartIcon } from "./icons";

const t = messages().friendship;
const STAGES = ["introduction", "acquaintance", "close", "best_friend"] as const;

/** Ana sayfa: EVA ile arkadaşlığın hangi evrede ve bir sonrakine ne kaldı (§5.2). */
export function FriendshipCard() {
  const [data, setData] = useState<Relationship | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const eva = (await listPersonas()).find((p) => p.slug === "eva");
        if (!eva) return;
        const rel = await getRelationship(eva.id);
        if (!cancelled) setData(rel);
      } catch {
        /* kart gösterilmezse ana sayfa yine çalışır */
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (!data) return null;
  const current = STAGES.indexOf(data.stage);
  const rows = data.next_needs
    ? ([
        [t.messages, data.counts.messages, data.next_needs.messages],
        [t.days, data.counts.days, data.next_needs.days],
        [t.memories, data.counts.memories, data.next_needs.memories],
      ] as const)
    : [];

  return (
    <section className="card p-5">
      <p className="flex items-center gap-2 text-xs text-muted">
        <HeartIcon size={14} /> {t.kicker}
      </p>
      <h2 className="mt-2 font-serif text-2xl font-semibold">{t.stages[data.stage]}</h2>
      <p className="mt-1 text-sm text-muted">{t.descriptions[data.stage]}</p>

      <ol className="mt-4 flex items-center gap-1.5" aria-label={t.kicker}>
        {STAGES.map((stage, i) => (
          <li
            key={stage}
            title={t.stages[stage]}
            aria-current={i === current ? "step" : undefined}
            className={`h-1.5 flex-1 rounded-full ${i <= current ? "btn-primary" : "bg-surface-strong"}`}
          />
        ))}
      </ol>

      {data.next_stage && (
        <div className="mt-5 space-y-3">
          <p className="text-xs font-semibold text-muted">
            {t.toNext.replace("{stage}", t.stages[data.next_stage])}
          </p>
          {rows.map(([label, have, need]) => (
            <div key={label}>
              <div className="flex justify-between text-xs">
                <span>{label}</span>
                <span className="tabular-nums text-muted">
                  {Math.min(have, need)} / {need}
                </span>
              </div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-strong">
                <div
                  className="btn-primary h-full rounded-full"
                  style={{ width: `${Math.min(100, (have / need) * 100)}%` }}
                />
              </div>
            </div>
          ))}
        </div>
      )}
      <p className="mt-4 text-[11px] text-muted">{t.note}</p>
    </section>
  );
}
