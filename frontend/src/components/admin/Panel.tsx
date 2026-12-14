"use client";

/**
 * Yönetim paneli (admin.<alan adı>): özet, karakterler, kullanıcılar, mesajlar, görüşmeler,
 * duyurular ve kayıt onayları. Yetki kontrolü API'de; admin olmayan her uçtan 404 alır.
 */

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { CharacterFace } from "@/components/characters/CharacterFace";
import { CharacterForm } from "@/components/characters/CharacterForm";
import { Checkbox, ErrorText, PrimaryButton, Sheet, TextField } from "@/components/ui";
import { messages } from "@/i18n";
import {
  ApiError,
  deleteCharacter,
  panel,
  updateCharacter,
  type Announcement,
  type Character,
  type PanelConversation,
  type PanelMessage,
  type PanelUser,
} from "@/lib/api/client";
import { Review } from "./Review";

const t = messages();
const p = t.panel;
const PAGE = 50;

const TABS = [
  "overview",
  "characters",
  "users",
  "messages",
  "calls",
  "announcements",
  "reviews",
] as const;
type Tab = (typeof TABS)[number];

export function Panel({ myId }: { myId: string }) {
  const [tab, setTab] = useState<Tab>("overview");
  // Kullanıcılar sekmesinden "sohbetleri" denince Mesajlar o kullanıcıyla açılır.
  const [person, setPerson] = useState<PanelUser | null>(null);
  return (
    <div className="mx-auto min-h-dvh w-full max-w-6xl px-4 pb-16 pt-6 lg:px-8">
      <h1 className="font-serif text-3xl font-semibold">{p.title}</h1>
      <nav aria-label={p.title} className="no-scrollbar -mx-4 mt-5 flex gap-2 overflow-x-auto px-4">
        {TABS.map((key) => (
          <button
            key={key}
            type="button"
            aria-current={tab === key ? "page" : undefined}
            onClick={() => {
              setPerson(null);
              setTab(key);
            }}
            className={`shrink-0 rounded-full px-4 py-2 text-sm font-semibold ${
              tab === key ? "btn-primary" : "bg-surface text-muted hover:text-text"
            }`}
          >
            {p.tabs[key]}
          </button>
        ))}
      </nav>
      <main className="mt-6">
        {tab === "overview" && <Overview />}
        {tab === "characters" && <Characters />}
        {tab === "users" && (
          <Users
            onMessages={(u) => {
              setPerson(u);
              setTab("messages");
            }}
          />
        )}
        {tab === "messages" && <Conversations key={person?.id ?? "all"} person={person} />}
        {tab === "calls" && <Calls />}
        {tab === "announcements" && <Announcements />}
        {tab === "reviews" && <Review myId={myId} />}
      </main>
    </div>
  );
}

const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString(t.locale, { dateStyle: "short", timeStyle: "short" }) : "-";

/** Veriyi yükler; `reload` aynı veriyi yeniden ister. */
function useLoad<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let cancelled = false;
    load()
      .then((d) => {
        if (cancelled) return;
        setData(d);
        setError(null);
      })
      .catch((e) => {
        if (cancelled) return;
        setError(e instanceof ApiError && e.status === 403 ? p.messagesOff : p.loadError);
      });
    return () => {
      cancelled = true;
    };
  }, [load, tick]);
  return { data, error, reload: useCallback(() => setTick((n) => n + 1), []) };
}

/** Sayfalı liste: "Daha fazla" sonraki 50 satırı ekler. */
function usePaged<T>(fetchPage: (offset: number) => Promise<T[]>) {
  const [items, setItems] = useState<T[]>([]);
  const [more, setMore] = useState(false);
  const first = useCallback(() => fetchPage(0), [fetchPage]);
  const { data, error } = useLoad(first);
  const [seen, setSeen] = useState<T[] | null>(null);
  if (data !== seen) {
    // İlk sayfa yenilendi (ör. arama değişti): liste baştan başlar.
    setSeen(data);
    setItems(data ?? []);
    setMore((data?.length ?? 0) === PAGE);
  }
  const next = async () => {
    const page = await fetchPage(items.length).catch(() => [] as T[]);
    setItems((old) => [...old, ...page]);
    setMore(page.length === PAGE);
  };
  return { items, loading: data === null && !error, error, more, next };
}

function State({
  loading,
  error,
  empty,
}: {
  loading: boolean;
  error: string | null;
  empty: boolean;
}) {
  if (error) return <ErrorText>{error}</ErrorText>;
  if (loading) return <p className="text-sm text-muted">{p.loading}</p>;
  if (empty) return <p className="text-sm text-muted">{p.empty}</p>;
  return null;
}

function More({ show, onClick }: { show: boolean; onClick: () => void }) {
  if (!show) return null;
  return (
    <button
      type="button"
      onClick={onClick}
      className="mt-3 w-full rounded-xl border border-border py-2.5 text-sm font-semibold text-muted hover:text-text"
    >
      {p.more}
    </button>
  );
}

function SmallButton({
  children,
  danger = false,
  onClick,
  disabled,
}: {
  children: ReactNode;
  danger?: boolean;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`rounded-full px-3.5 py-1.5 text-sm font-semibold disabled:opacity-50 ${
        danger ? "bg-danger/15 text-danger" : "bg-surface-strong text-text"
      }`}
    >
      {children}
    </button>
  );
}

// --- Özet -----------------------------------------------------------------------------

function Overview() {
  const { data, error } = useLoad(panel.overview);
  if (!data) return <State loading={!error} error={error} empty={false} />;
  const cards: [string, number, string][] = [
    [p.stats.users, data.users, `${data.guests} ${p.stats.guests}`],
    [p.stats.active, data.active_24h, p.stats.last24h],
    [p.stats.messages, data.messages, `${data.messages_24h} ${p.stats.in24h}`],
    [p.stats.calls, data.calls, `${data.calls_24h} ${p.stats.in24h}`],
    [p.stats.minutes, data.call_minutes, `${data.call_minutes_24h} ${p.stats.in24h}`],
    [p.stats.characters, data.characters_public, `${data.characters_private} ${p.stats.private}`],
  ];
  return (
    <dl className="grid grid-cols-2 gap-3 lg:grid-cols-3">
      {cards.map(([label, value, note]) => (
        <div key={label} className="card p-5">
          <dt className="text-sm text-muted">{label}</dt>
          <dd className="mt-1 text-3xl font-semibold tabular-nums">
            {value.toLocaleString(t.locale)}
          </dd>
          <dd className="mt-1 text-xs text-muted">{note}</dd>
        </div>
      ))}
    </dl>
  );
}

// --- Karakterler ----------------------------------------------------------------------

function Characters() {
  const { data, error, reload } = useLoad(panel.characters);
  // null: kapalı · "new": yeni karakter · Character: düzenleme
  const [editing, setEditing] = useState<Character | "new" | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function act(action: () => Promise<unknown>) {
    setActionError(null);
    try {
      await action();
      setConfirm(null);
      reload();
    } catch {
      setActionError(p.actionError);
    }
  }

  const show = (c: Character) =>
    updateCharacter(c.id, {
      name: c.name,
      identity: c.identity,
      personality: c.personality,
      speaking_style: c.speaking_style,
      example_dialogs: c.example_dialogs,
      time_awareness: c.time_awareness,
      visibility: "public",
      voice_key: c.voice_key,
    });

  return (
    <section>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-xl text-sm text-muted">{p.charactersHint}</p>
        <button
          type="button"
          onClick={() => setEditing("new")}
          className="btn-primary rounded-full px-5 py-2.5 text-sm font-semibold"
        >
          {p.newCharacter}
        </button>
      </div>
      {actionError && <ErrorText>{actionError}</ErrorText>}
      <State loading={!data && !error} error={error} empty={data?.length === 0} />
      <ul className="grid gap-3 lg:grid-cols-2">
        {data?.map((c) => {
          const hidden = c.builtin && !c.is_eva && c.visibility !== "public";
          return (
            <li key={c.id} className="card flex gap-4 p-4">
              <CharacterFace
                id={c.id}
                name={c.name}
                hasFace={c.has_face}
                catalogAvatar={c.catalog_avatar}
                className={`h-20 w-16 shrink-0 rounded-xl ${hidden ? "opacity-40" : ""}`}
              />
              <div className="min-w-0 flex-1">
                <p className="truncate font-semibold">{c.name}</p>
                <p className="mt-0.5 text-xs text-muted">
                  {[
                    c.is_eva ? p.tagEva : c.builtin ? p.tagBuiltin : p.tagAdded,
                    c.has_voice ? p.voiceReal : p.voiceStock,
                    hidden ? p.tagHidden : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <SmallButton onClick={() => setEditing(c)}>
                    {c.is_eva ? p.editMedia : t.characters.edit}
                  </SmallButton>
                  {hidden ? (
                    <SmallButton onClick={() => void act(() => show(c))}>{p.show}</SmallButton>
                  ) : (
                    !c.is_eva && (
                      <SmallButton
                        danger
                        onClick={() =>
                          confirm === c.id
                            ? void act(() => deleteCharacter(c.id))
                            : setConfirm(c.id)
                        }
                      >
                        {confirm === c.id
                          ? t.characters.deleteConfirm
                          : c.builtin
                            ? p.hide
                            : t.characters.delete}
                      </SmallButton>
                    )
                  )}
                </div>
              </div>
            </li>
          );
        })}
      </ul>
      {editing && (
        <Sheet
          title={editing === "new" ? p.newCharacter : editing.name}
          onClose={() => setEditing(null)}
        >
          <CharacterForm
            initial={editing === "new" ? null : editing}
            mediaOnly={editing !== "new" && editing.is_eva}
            canPublish
            defaultVisibility="public"
            onSaved={() => {
              setEditing(null);
              reload();
            }}
          />
        </Sheet>
      )}
    </section>
  );
}

// --- Kullanıcılar ---------------------------------------------------------------------

function Users({ onMessages }: { onMessages: (user: PanelUser) => void }) {
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setQ(text.trim()), 300);
    return () => clearTimeout(timer);
  }, [text]);
  const fetchPage = useCallback((offset: number) => panel.users(q, offset), [q]);
  const { items, loading, error, more, next } = usePaged(fetchPage);
  return (
    <section>
      <input
        type="search"
        value={text}
        maxLength={80}
        onChange={(e) => setText(e.target.value)}
        placeholder={p.searchUsers}
        aria-label={p.searchUsers}
        className="mb-4 w-full rounded-full border border-border bg-surface px-5 py-3 text-[15px] outline-none focus:border-accent"
      />
      <State loading={loading} error={error} empty={items.length === 0} />
      <ul className="space-y-2">
        {items.map((u) => (
          <li key={u.id} className="card flex flex-wrap items-center gap-x-4 gap-y-2 p-4">
            <div className="min-w-0 flex-1 basis-56">
              <p className="truncate font-semibold">
                {u.display_name}
                {u.role === "admin" && <span className="ml-2 text-xs text-accent">{p.admin}</span>}
                {u.is_guest && <span className="ml-2 text-xs text-muted">{p.guest}</span>}
              </p>
              <p className="truncate text-xs text-muted">{u.email ?? p.noEmail}</p>
            </div>
            <p className="text-xs text-muted">
              {p.joined}: {when(u.created_at)}
              <br />
              {p.lastSeen}: {when(u.last_active_at)}
            </p>
            <p className="text-xs tabular-nums text-muted">
              {u.messages} {p.messagesUnit}
              <br />
              {u.characters} {p.charactersUnit}
            </p>
            <SmallButton onClick={() => onMessages(u)} disabled={u.messages === 0}>
              {p.openChats}
            </SmallButton>
          </li>
        ))}
      </ul>
      <More show={more} onClick={() => void next()} />
    </section>
  );
}

// --- Mesajlar -------------------------------------------------------------------------

function Conversations({ person }: { person: PanelUser | null }) {
  const [open, setOpen] = useState<PanelConversation | null>(null);
  const fetchPage = useCallback(
    (offset: number) => panel.conversations(offset, person?.id),
    [person?.id],
  );
  const { items, loading, error, more, next } = usePaged(fetchPage);
  return (
    <section>
      <p className="mb-4 text-sm text-muted">
        {person ? `${person.display_name} · ` : ""}
        {p.messagesHint}
      </p>
      <State loading={loading} error={error} empty={items.length === 0} />
      <div className="lg:grid lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] lg:gap-5">
        <div className={open ? "hidden lg:block" : ""}>
          <ul className="space-y-2">
            {items.map((c) => (
              <li key={c.id}>
                <button
                  type="button"
                  onClick={() => setOpen(c)}
                  className={`card w-full p-4 text-left ${open?.id === c.id ? "border-accent" : ""}`}
                >
                  <span className="block truncate font-semibold">
                    {c.user_name} → {c.persona_name}
                  </span>
                  <span className="mt-0.5 block text-xs text-muted">
                    {c.messages} {p.messagesUnit} · {when(c.last_message_at)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          <More show={more} onClick={() => void next()} />
        </div>
        {open && <Thread key={open.id} conversation={open} onBack={() => setOpen(null)} />}
      </div>
    </section>
  );
}

function Thread({
  conversation: c,
  onBack,
}: {
  conversation: PanelConversation;
  onBack: () => void;
}) {
  const load = useCallback(() => panel.messages(c.id), [c.id]);
  const { data, error, reload } = useLoad<PanelMessage[]>(load);
  return (
    <div className="card flex max-h-[75dvh] flex-col p-4 lg:sticky lg:top-6">
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className="min-w-0 truncate font-semibold">
          {c.user_name} → {c.persona_name}
        </p>
        <div className="flex shrink-0 gap-2">
          <SmallButton onClick={reload}>{p.refresh}</SmallButton>
          <span className="lg:hidden">
            <SmallButton onClick={onBack}>{t.nav.back}</SmallButton>
          </span>
        </div>
      </div>
      <State loading={!data && !error} error={error} empty={data?.length === 0} />
      <ol className="space-y-2 overflow-y-auto">
        {data?.map((m) => (
          <li
            key={m.id}
            className={`max-w-[85%] rounded-2xl px-3.5 py-2 text-sm ${
              m.role === "user" ? "ml-auto bg-accent/15" : "bg-bubble"
            }`}
          >
            <p className="whitespace-pre-wrap break-words">{m.content}</p>
            <p className="mt-1 text-[11px] text-muted">
              {when(m.created_at)}
              {m.channel !== "text" && ` · ${p.spoken}`}
            </p>
          </li>
        ))}
      </ol>
    </div>
  );
}

// --- Görüşmeler -----------------------------------------------------------------------

function Calls() {
  const { items, loading, error, more, next } = usePaged(panel.calls);
  return (
    <section>
      <State loading={loading} error={error} empty={items.length === 0} />
      <ul className="space-y-2">
        {items.map((c) => (
          <li key={c.id} className="card flex flex-wrap items-center justify-between gap-2 p-4">
            <span className="min-w-0">
              <span className="block truncate font-semibold">
                {c.user_name} → {c.persona_name}
              </span>
              <span className="text-xs text-muted">{when(c.created_at)}</span>
            </span>
            <span className="text-right text-xs text-muted">
              {c.mode === "video" ? p.video : p.voice} ·{" "}
              <span className="tabular-nums">
                {Math.floor(c.duration_s / 60)}:{String(c.duration_s % 60).padStart(2, "0")}
              </span>
              <br />
              {c.end_reason ?? c.status}
            </span>
          </li>
        ))}
      </ul>
      <More show={more} onClick={() => void next()} />
    </section>
  );
}

// --- Duyurular ------------------------------------------------------------------------

function Announcements() {
  const { data, error, reload } = useLoad(panel.announcements);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [active, setActive] = useState(true);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function act(action: () => Promise<unknown>): Promise<boolean> {
    setActionError(null);
    try {
      await action();
      setConfirm(null);
      reload();
      return true;
    } catch {
      setActionError(p.actionError);
      return false;
    }
  }

  const toggle = (a: Announcement) =>
    panel.updateAnnouncement(a.id, { title: a.title, body: a.body, active: !a.active });

  return (
    <section className="grid gap-6 lg:grid-cols-2">
      <form
        className="card h-fit space-y-4 p-5"
        onSubmit={(e) => {
          e.preventDefault();
          void act(() =>
            panel.createAnnouncement({ title: title.trim(), body: body.trim(), active }),
          ).then((ok) => {
            if (!ok) return;
            setTitle("");
            setBody("");
          });
        }}
      >
        <h2 className="font-serif text-xl font-semibold">{p.newAnnouncement}</h2>
        <TextField
          label={p.annTitle}
          value={title}
          maxLength={120}
          onChange={(e) => setTitle(e.target.value)}
        />
        <label className="block text-sm">
          <span className="text-muted">{p.annBody}</span>
          <textarea
            value={body}
            rows={4}
            maxLength={2000}
            onChange={(e) => setBody(e.target.value)}
            className="mt-1 w-full resize-y rounded-xl border border-border bg-bg-0/60 px-4 py-3 text-base outline-none focus:border-accent"
          />
        </label>
        <Checkbox checked={active} onChange={setActive}>
          {p.annActive}
        </Checkbox>
        <PrimaryButton type="submit" disabled={!title.trim() || !body.trim()}>
          {p.annSave}
        </PrimaryButton>
        {actionError && <ErrorText>{actionError}</ErrorText>}
      </form>
      <div>
        <State loading={!data && !error} error={error} empty={data?.length === 0} />
        <ul className="space-y-2">
          {data?.map((a) => (
            <li key={a.id} className={`card p-4 ${a.active ? "" : "opacity-60"}`}>
              <p className="font-semibold">{a.title}</p>
              <p className="mt-1 whitespace-pre-wrap text-sm text-muted">{a.body}</p>
              <div className="mt-3 flex items-center gap-2">
                <SmallButton onClick={() => void act(() => toggle(a))}>
                  {a.active ? p.annStop : p.annPublish}
                </SmallButton>
                <SmallButton
                  danger
                  onClick={() =>
                    confirm === a.id
                      ? void act(() => panel.deleteAnnouncement(a.id))
                      : setConfirm(a.id)
                  }
                >
                  {confirm === a.id ? t.characters.deleteConfirm : t.characters.delete}
                </SmallButton>
                <span className="ml-auto text-xs text-muted">{when(a.created_at)}</span>
              </div>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
