"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { CharacterFace } from "@/components/characters/CharacterFace";
import { AppShell } from "@/components/AppShell";
import { CrisisBanner } from "@/components/CrisisBanner";
import { EvaAura } from "@/components/EvaPortrait";
import {
  ArrowLeft,
  ClockIcon,
  HeartIcon,
  PhoneIcon,
  PlusIcon,
  SendIcon,
  VideoIcon,
} from "@/components/icons";
import { SaveMemorySheet } from "@/components/memories/SaveMemorySheet";
import { usePersonaParam } from "@/hooks/usePersonaParam";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  ApiError,
  createConversation,
  errorCode,
  listMessages,
  newIdempotencyKey,
  sendMessage,
  type Message,
} from "@/lib/api/client";

const t = messages();
const CONVERSATION_KEY = "eva.conversation";

type Bubble = Pick<Message, "id" | "role" | "content" | "interrupted"> & { pending?: boolean };

export default function ChatPage() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user} mobileNav={false}>
      <Suspense fallback={null}>
        <Chat firstName={state.user.display_name.split(" ")[0]} />
      </Suspense>
    </AppShell>
  );
}

/** Sohbeti açan karşılama: EVA (ya da karakter) ilk sözü söyler. Yalnızca ekranda durur. */
function greetingFor(firstName: string, characterName: string | null): string {
  const lines = characterName ? t.chat.greetCharacter : t.chat.greetEva;
  const line = lines[new Date().getMinutes() % lines.length];
  return line.replace("{name}", firstName);
}

/**
 * ``?karakter=<id>`` / ``?miras=<id>`` verilirse o personayla, yoksa EVA ile sohbet.
 * Her açılış yeni bir sohbettir ve karşı taraf selamla başlar (eski sohbetler "Geçmiş"te);
 * ``?sohbet=<id>`` ile geçmişten belirli bir sohbet açılır.
 */
function Chat({ firstName }: { firstName: string }) {
  const { personaId, kind, name, character, failed } = usePersonaParam();
  // Geçmiş sayfasından belirli bir sohbet açılabilir (?sohbet=<id>).
  const params = useSearchParams();
  const requested = params.get("sohbet");
  // Ana sayfadaki kutuya yazılan ilk mesaj (?yaz=...): sohbet hazır olunca bir kez gönderilir.
  const opening = params.get("yaz");
  const openingSent = useRef(false);
  const router = useRouter();
  const pathname = usePathname();
  // Her personanın son sohbeti ayrı hatırlanır.
  const storageKey = personaId ? `${CONVERSATION_KEY}.${personaId}` : CONVERSATION_KEY;
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [bubbles, setBubbles] = useState<Bubble[]>([]);
  const [draft, setDraft] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Anıya çevrilmek üzere seçilen mesaj metni (pencere açıkken dolu).
  const [saving, setSaving] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState(false);
  // Kriz bekçisi bir sinyal gördüyse yardım bandı bu konuşma boyunca açık kalır (§11.6).
  const [crisis, setCrisis] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const greetingBubble = (): Bubble => ({
    id: "greeting",
    role: "assistant",
    content: greetingFor(firstName, character?.name ?? null),
    interrupted: false,
  });

  // Geçmişten seçilen sohbet açılır; yoksa her seferinde yeni bir sohbet başlar ve karşı taraf
  // selam verir (eski sohbet ekrana dökülmez, "Geçmiş"te durur).
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        if (requested) {
          const history = await listMessages(requested);
          if (cancelled) return;
          setConversationId(requested);
          setBubbles(history);
          return;
        }
        const created = await createConversation(personaId ?? undefined);
        if (cancelled) return;
        localStorage.setItem(storageKey, created.id);
        setConversationId(created.id);
        setBubbles([greetingBubble()]);
      } catch {
        if (!cancelled) setError(t.chat.errorRetryable);
      }
    })();
    return () => {
      cancelled = true;
      abortRef.current?.abort();
    };
    // greetingBubble her çizimde yeni; karşılama yalnızca sohbet değişince kurulur.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [personaId, storageKey, requested]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [bubbles]);

  const send = useCallback(
    async (text: string) => {
      if (!conversationId || streaming) return;
      setError(null);
      setStreaming(true);
      const tempUserId = `tmp-u-${Date.now()}`;
      const tempAssistantId = `tmp-a-${Date.now()}`;
      setBubbles((b) => [
        ...b,
        { id: tempUserId, role: "user", content: text, interrupted: false },
        { id: tempAssistantId, role: "assistant", content: "", interrupted: false, pending: true },
      ]);

      const controller = new AbortController();
      abortRef.current = controller;
      let assistantId = tempAssistantId;
      try {
        for await (const ev of sendMessage(
          conversationId,
          text,
          newIdempotencyKey(),
          controller.signal,
        )) {
          if (ev.type === "message_start") {
            assistantId = ev.data.assistant_message_id;
            setBubbles((b) =>
              b.map((m) =>
                m.id === tempUserId
                  ? { ...m, id: ev.data.user_message_id }
                  : m.id === tempAssistantId
                    ? { ...m, id: assistantId }
                    : m,
              ),
            );
          } else if (ev.type === "crisis") {
            setCrisis(true);
          } else if (ev.type === "delta") {
            setBubbles((b) =>
              b.map((m) =>
                m.id === assistantId ? { ...m, content: m.content + ev.text, pending: false } : m,
              ),
            );
          } else if (ev.type === "done") {
            setBubbles((b) =>
              b.map((m) =>
                m.id === assistantId
                  ? { ...m, pending: false, interrupted: ev.data.interrupted }
                  : m,
              ),
            );
          } else if (ev.type === "error") {
            setError(ev.data.retryable ? t.chat.errorRetryable : t.chat.errorFatal);
            setBubbles((b) => b.filter((m) => !(m.id === assistantId && m.content === "")));
          }
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          // Beklenen durumlar (ör. Miras erişimi kapatıldı) açık bir mesajla gösterilir.
          const code = errorCode(err);
          if (code === "legacy_not_found" || (err instanceof ApiError && err.status === 404)) {
            setError(t.chat.notAvailable);
          } else if (code === "legacy_media_unavailable") {
            setError(t.call.legacyMediaUnavailable);
          } else if (code === "chat_limit_reached") {
            setError(t.chat.limitReached);
          } else {
            setError(t.chat.errorRetryable);
            console.error(err);
          }
          setBubbles((b) => b.filter((m) => !(m.id === assistantId && m.content === "")));
        }
      } finally {
        setStreaming(false);
        abortRef.current = null;
      }
    },
    [conversationId, streaming],
  );

  useEffect(() => {
    if (!opening || !conversationId || openingSent.current) return;
    openingSent.current = true;
    void send(opening.slice(0, 4000));
    // Sayfa yenilenirse aynı mesaj ikinci kez gitmesin: parametreyi adres çubuğundan kaldır.
    const rest = new URLSearchParams(params.toString());
    rest.delete("yaz");
    const query = rest.toString();
    router.replace(query ? `${pathname}?${query}` : pathname);
  }, [opening, conversationId, send, params, pathname, router]);

  function submit(e: FormEvent) {
    e.preventDefault();
    const text = draft.trim();
    // Sohbet yüklenene kadar taslağı tut; kullanıcının yazdığı hiçbir şey kaybolmasın.
    if (!text || !conversationId || streaming) return;
    setDraft("");
    void send(text);
  }

  async function startNew() {
    abortRef.current?.abort();
    try {
      const created = await createConversation(personaId ?? undefined);
      localStorage.setItem(storageKey, created.id);
      setConversationId(created.id);
      setBubbles([greetingBubble()]);
      setError(null);
      setCrisis(false);
    } catch {
      setError(t.chat.errorRetryable);
    }
  }

  const title = name || (kind === "legacy" ? t.legacy.genericName : "");
  const base = kind === "legacy" ? `miras=${personaId}` : `karakter=${personaId}`;
  const callHref = personaId ? `/gorusme?${base}&mod=ses` : "/gorusme?mod=ses";
  const videoHref = personaId ? `/gorusme?${base}&mod=video` : "/gorusme?mod=video";

  return (
    <div className="flex flex-1 flex-col">
      <div className="sticky top-0 z-10">
        <header className="flex items-center gap-2 border-b border-border bg-bg-0/85 px-3 py-3 backdrop-blur-xl lg:px-6">
          <Link
            href="/"
            aria-label={t.nav.back}
            className="rounded-full p-1 text-muted hover:text-text lg:hidden"
          >
            <ArrowLeft />
          </Link>
          <span className="relative shrink-0">
            {character ? (
              <CharacterFace
                id={character.id}
                name={character.name}
                hasFace={character.has_face}
                className="h-11 w-11 rounded-full text-sm"
              />
            ) : (
              <EvaAura speaking={streaming} className="h-11 w-11" />
            )}
            <span className="absolute bottom-0 right-0 h-3 w-3 rounded-full border-2 border-bg-0 bg-mint" />
          </span>
          <span className="ml-1 min-w-0 flex-1 leading-tight">
            <span className="block truncate font-serif text-lg font-semibold">{title}</span>
            <span className="text-xs text-mint">{streaming ? t.chat.typing : t.chat.online}</span>
          </span>
          {/* Her zaman görünen "AI simülasyonu" rozeti (CLAUDE.md §7): yapay zekâ bildirimi diyalogda değil, arayüzde yapılır. */}
          <span className="hidden rounded-full border border-amber/40 bg-amber/10 px-2 py-0.5 text-[10px] font-medium text-amber sm:inline">
            {t.app.aiBadge}
          </span>
          <Link
            href={callHref}
            aria-label={t.call.title}
            className="rounded-full p-2 text-muted hover:bg-surface-strong hover:text-text"
          >
            <PhoneIcon size={20} />
          </Link>
          <Link
            href={videoHref}
            aria-label={t.call.titleVideo}
            className="rounded-full p-2 text-muted hover:bg-surface-strong hover:text-text"
          >
            <VideoIcon size={20} />
          </Link>
          <Link
            href="/chat/gecmis"
            aria-label={t.history.title}
            title={t.history.title}
            className="rounded-full p-2 text-muted hover:bg-surface-strong hover:text-text"
          >
            <ClockIcon size={20} />
          </Link>
          <button
            onClick={startNew}
            title={t.chat.newConversation}
            aria-label={t.chat.newConversation}
            className="rounded-full p-2 text-muted hover:bg-surface-strong hover:text-text"
          >
            <PlusIcon size={20} />
          </button>
        </header>
        <p className="border-b border-border bg-amber/10 px-4 py-1 text-center text-[11px] text-amber sm:hidden">
          {t.app.aiBadge}
        </p>
        {crisis && <CrisisBanner />}
      </div>

      <main className="flex-1 space-y-3 px-4 py-5 lg:px-6">
        {bubbles.length === 0 && (
          <div className="flex flex-col items-center pt-12 text-center">
            {!personaId && <EvaAura className="mb-6 h-28 w-28" />}
            <p className="text-sm text-muted">{personaId ? t.chat.emptyCharacter : t.chat.empty}</p>
            {!personaId && (
              <div className="mt-5 flex flex-wrap justify-center gap-2">
                {t.chat.starters.map((starter) => (
                  <button
                    key={starter}
                    type="button"
                    disabled={!conversationId || streaming}
                    onClick={() => void send(starter)}
                    className="rounded-full border border-border bg-surface px-4 py-2 text-sm hover:bg-surface-strong disabled:opacity-50"
                  >
                    {starter}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {bubbles.map((m) => (
          <BubbleView key={m.id} bubble={m} onSaveAsMemory={setSaving} />
        ))}
        {(error ?? (failed ? t.chat.errorFatal : null)) && (
          <p className="text-center text-xs text-danger">
            {error ?? t.chat.errorFatal}
            {error === t.chat.limitReached && (
              <>
                {" "}
                <Link href="/planlar" className="underline">
                  {t.billing.seePlans}
                </Link>
              </>
            )}
          </p>
        )}
        {savedNotice && (
          <p role="status" className="text-center text-xs text-mint">
            {t.chat.savedAsMemory}{" "}
            <Link href="/anilar" className="underline">
              {t.chat.seeMemories}
            </Link>
          </p>
        )}
        <div ref={bottomRef} />
      </main>

      <form
        onSubmit={submit}
        className="sticky bottom-0 border-t border-border bg-bg-0/90 px-3 pb-[max(12px,env(safe-area-inset-bottom))] pt-3 backdrop-blur-xl lg:px-6"
      >
        <div className="flex items-end gap-2 rounded-3xl border border-border bg-surface p-1.5 pl-4 focus-within:border-accent">
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit(e);
              }
            }}
            placeholder={personaId ? t.chat.placeholderCharacter : t.chat.placeholder}
            rows={1}
            maxLength={4000}
            className="max-h-32 min-h-[40px] flex-1 resize-none bg-transparent py-2 text-[15px] outline-none"
          />
          <button
            type="submit"
            disabled={!conversationId || streaming || draft.trim().length === 0}
            aria-label={t.chat.send}
            className="btn-primary flex h-10 w-10 shrink-0 items-center justify-center rounded-full disabled:opacity-40"
          >
            <SendIcon size={18} />
          </button>
        </div>
      </form>

      {saving !== null && (
        <SaveMemorySheet
          text={saving}
          onClose={() => setSaving(null)}
          onSaved={() => {
            setSaving(null);
            setSavedNotice(true);
          }}
        />
      )}
    </div>
  );
}

function BubbleView({
  bubble,
  onSaveAsMemory,
}: {
  bubble: Bubble;
  onSaveAsMemory: (text: string) => void;
}) {
  const mine = bubble.role === "user";
  // Sadece sunucuya kaydedilmiş kendi mesajların anıya çevrilebilir (geçici ID "tmp-" ile başlar).
  const canSave = mine && !bubble.id.startsWith("tmp-") && bubble.content.trim().length > 0;
  return (
    <div className={`flex flex-col ${mine ? "items-end" : "items-start"}`}>
      <div
        className={`rise max-w-[82%] whitespace-pre-wrap rounded-[22px] px-4 py-2.5 text-[15px] leading-relaxed ${
          mine ? "btn-primary rounded-br-md" : "rounded-bl-md bg-bubble"
        }`}
      >
        {bubble.pending ? (
          <span className="flex gap-1 py-1">
            <span className="typing-dot h-1.5 w-1.5 rounded-full bg-muted" />
            <span className="typing-dot h-1.5 w-1.5 rounded-full bg-muted" />
            <span className="typing-dot h-1.5 w-1.5 rounded-full bg-muted" />
          </span>
        ) : (
          bubble.content
        )}
        {bubble.interrupted && (
          <span className="ml-1 text-[11px] opacity-70">{t.chat.interrupted}</span>
        )}
      </div>
      {canSave && (
        <button
          type="button"
          onClick={() => onSaveAsMemory(bubble.content)}
          className="mt-1 flex items-center gap-1 px-1 text-[11px] text-muted hover:text-text"
        >
          <HeartIcon size={12} /> {t.chat.saveAsMemory}
        </button>
      )}
    </div>
  );
}
