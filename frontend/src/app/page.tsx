"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type ComponentType } from "react";
import { AppShell } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { CharacterFace } from "@/components/characters/CharacterFace";
import { EvaLive } from "@/components/EvaPortrait";
import { MediaPicker } from "@/components/MediaPicker";
import { SessionFallback } from "@/components/SessionFallback";
import {
  ChevronRight,
  DotsIcon,
  HeartIcon,
  HistoryIcon,
  MicIcon,
  ChatIcon,
  SparkIcon,
  SwapIcon,
  VideoIcon,
} from "@/components/icons";
import { Sheet } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  avatarImageUrl,
  listCharacters,
  mediaOptions,
  setMediaPreference,
  type Character,
  type User,
} from "@/lib/api/client";

const t = messages();
const th = t.evaHome;

/**
 * Ana sayfa = EVA'nın kendisi: ortada yüzü, altında "Konuş" (sesli/görüntülü görüşme) ve yazma
 * kutusu. Geçmiş sohbetler, anılar ve EVA'nın yüz/ses seçimi sağ üstteki "⋯" menüsünde.
 */
export default function HomePage() {
  const { state, signedIn, retry } = useSession();

  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;

  return (
    <AppShell user={state.user}>
      <Home user={state.user} />
    </AppShell>
  );
}

type Sheet = "menu" | "pick" | "looks" | "video" | "voice" | null;

function greeting(): string {
  const hour = new Date().getHours();
  if (hour >= 5 && hour < 12) return t.home.greetings.morning;
  if (hour >= 12 && hour < 18) return t.home.greetings.afternoon;
  if (hour >= 18 && hour < 24) return t.home.greetings.evening;
  return t.home.greetings.night;
}

type MediaState = Awaited<ReturnType<typeof mediaOptions>>;

/**
 * Ana sayfa = EVA'nın kendisi. Üst yarıda çerçevesiz, hareket eden EVA (EvaLive); altında
 * selamlama, görüntülü / sesli / yazılı konuşma ve "Seninle konuşmak isteyenler" (karakterler).
 * "EVA'yı değiştir" EVA karakterlerini listeler: her biri bir yüz + ona eşli ses (media.yaml).
 */
function Home({ user }: { user: User }) {
  const [sheet, setSheet] = useState<Sheet>(null);
  const [media, setMedia] = useState<MediaState | null>(null);
  const [image, setImage] = useState<{ key: string; url: string } | null>(null);
  const [characters, setCharacters] = useState<Character[]>([]);
  const [saving, setSaving] = useState<string | null>(null);
  const [pickError, setPickError] = useState(false);
  const firstName = user.display_name.split(" ")[0];

  const reloadMedia = useCallback(() => {
    mediaOptions()
      .then(setMedia)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    reloadMedia();
    listCharacters("public")
      .then((list) => setCharacters(list.slice(0, 10)))
      .catch(() => undefined);
  }, [reloadMedia]);

  const avatarKey = media?.selected.avatar ?? "";
  const current = media?.avatars.find((a) => a.key === avatarKey) ?? null;
  const hasImage = current?.has_image ?? false;

  // Seçili yüzün fotoğrafı (video yoksa ya da yüklenirken görünür).
  useEffect(() => {
    if (!hasImage) return;
    let cancelled = false;
    let made: string | null = null;
    avatarImageUrl(avatarKey)
      .then((url) => {
        made = url;
        if (cancelled) URL.revokeObjectURL(url);
        else setImage({ key: avatarKey, url });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [avatarKey, hasImage]);

  const imageUrl = hasImage && image?.key === avatarKey ? image.url : null;

  // EVA karakterleri: eşli sesi olan yüzler.
  const evas = (media?.avatars ?? []).filter((a) => a.voice);
  const evaName = current?.voice ? current.name : "EVA";

  async function pick(avatar: string, voice: string) {
    setSaving(avatar);
    setPickError(false);
    try {
      setMedia(await setMediaPreference({ voice, avatar }));
      setSheet(null);
    } catch {
      setPickError(true);
    } finally {
      setSaving(null);
    }
  }

  return (
    <main className="relative flex flex-1 flex-col">
      <section className="relative h-[60svh] min-h-[400px] max-h-[640px] lg:rounded-b-[40px]">
        <EvaLive avatarKey={avatarKey} imageUrl={imageUrl} />

        <header className="relative flex items-center justify-between px-4 pt-3 lg:px-8 lg:pt-6">
          <button
            type="button"
            onClick={() => setSheet("pick")}
            className="glass-pill flex h-10 items-center gap-2 rounded-full px-4 text-sm font-medium"
          >
            <SwapIcon size={16} /> {th.change}
          </button>
          <button
            type="button"
            onClick={() => setSheet("menu")}
            aria-label={th.menu}
            className="glass-pill flex h-10 w-10 items-center justify-center rounded-full"
          >
            <DotsIcon size={20} />
          </button>
        </header>

        <div className="absolute inset-x-0 bottom-0 px-6 pb-2 lg:px-10">
          <p className="text-sm text-muted">{evaName}</p>
          <h1 className="mt-1 font-serif text-[32px] font-semibold leading-[1.1] lg:text-5xl">
            {greeting()}, {firstName}
          </h1>
          <p className="mt-2 text-[15px] text-muted">{t.home.evaPrompt}</p>
        </div>
      </section>

      <div className="flex gap-2.5 px-6 pt-5 lg:px-10">
        <button
          type="button"
          onClick={() => setSheet("video")}
          className="btn-primary flex h-14 flex-1 items-center justify-center gap-2.5 rounded-[18px] text-[15px] font-semibold"
        >
          <VideoIcon size={20} /> {th.video}
        </button>
        <button
          type="button"
          onClick={() => setSheet("voice")}
          aria-label={th.voiceCall}
          className="flex h-14 w-14 items-center justify-center rounded-[18px] bg-surface-strong text-text"
        >
          <MicIcon size={20} />
        </button>
        <Link
          href="/chat"
          aria-label={th.write}
          className="flex h-14 w-14 items-center justify-center rounded-[18px] bg-surface-strong text-text"
        >
          <ChatIcon size={20} />
        </Link>
      </div>

      {characters.length > 0 && (
        <section className="pt-7" aria-labelledby="others-title">
          <div className="flex items-baseline justify-between px-6 lg:px-10">
            <h2 id="others-title" className="text-[15px] font-semibold">
              {th.others}
            </h2>
            <Link href="/kesfet" className="text-sm text-accent">
              {th.othersAll}
            </Link>
          </div>
          <ul className="no-scrollbar flex gap-4 overflow-x-auto px-6 pb-4 pt-3 lg:px-10">
            {characters.map((c) => (
              <li key={c.id} className="shrink-0">
                <Link
                  href={`/chat?karakter=${encodeURIComponent(c.id)}`}
                  className="flex w-[68px] flex-col items-center gap-2"
                >
                  <CharacterFace
                    id={c.id}
                    name={c.name}
                    hasFace={c.has_face}
                    catalogAvatar={c.catalog_avatar}
                    className="h-[64px] w-[64px] rounded-full object-top"
                  />
                  <span className="w-full truncate text-center text-xs text-muted">
                    {c.name.split(" ")[0]}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {sheet === "menu" && (
        <Sheet title={th.menu} onClose={() => setSheet(null)}>
          <div className="card divide-y divide-border overflow-hidden">
            <MenuRow
              href="/chat/gecmis"
              title={th.history}
              body={th.historyBody}
              Icon={HistoryIcon}
            />
            <MenuRow
              onClick={() => setSheet("looks")}
              title={th.looks}
              body={th.looksBody}
              Icon={SparkIcon}
            />
            <MenuRow href="/anilar" title={th.memories} body={th.memoriesBody} Icon={HeartIcon} />
          </div>
        </Sheet>
      )}

      {sheet === "pick" && (
        <Sheet title={th.pickTitle} onClose={() => setSheet(null)}>
          <p className="-mt-1 mb-4 text-sm text-muted">{th.pickBody}</p>
          <div className="grid grid-cols-3 gap-3" role="radiogroup" aria-label={th.pickTitle}>
            {evas.map((a) => {
              const active = a.key === avatarKey;
              return (
                <button
                  key={a.key}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  disabled={saving !== null}
                  onClick={() => void pick(a.key, a.voice as string)}
                  className={`flex flex-col items-center gap-2 rounded-[20px] p-2 pb-3 text-sm transition-colors ${active ? "bg-accent/15 text-text" : "bg-surface-strong text-muted hover:text-text"}`}
                >
                  <AvatarThumb avatarKey={a.key} hasImage={a.has_image} name={a.name} />
                  <span className="font-medium">{saving === a.key ? th.pickSaving : a.name}</span>
                </button>
              );
            })}
          </div>
          {pickError && <p className="mt-3 text-sm text-danger">{th.pickFailed}</p>}
          <button
            type="button"
            onClick={() => setSheet("looks")}
            className="mt-5 w-full rounded-full border border-border py-3 text-sm text-muted hover:text-text"
          >
            {th.pickMore}
          </button>
        </Sheet>
      )}

      {sheet === "looks" && (
        <Sheet
          title={th.looks}
          onClose={() => {
            setSheet(null);
            reloadMedia();
          }}
        >
          <MediaPicker mode="video" />
        </Sheet>
      )}

      {/* Görüşmeden önce hafif bir pencere: yüzü/sesi seç, "Başla" de, doğrudan görüşmeye geç. */}
      {(sheet === "video" || sheet === "voice") && (
        <Sheet
          title={sheet === "video" ? th.video : th.voiceCall}
          onClose={() => {
            setSheet(null);
            reloadMedia();
          }}
        >
          <MediaPicker mode={sheet} />
          <Link
            href={sheet === "video" ? "/gorusme?mod=video" : "/gorusme"}
            className="btn-primary mt-5 flex h-14 w-full items-center justify-center gap-2.5 rounded-[18px] text-[15px] font-semibold"
          >
            {sheet === "video" ? <VideoIcon size={20} /> : <MicIcon size={20} />} {th.startCall}
          </Link>
        </Sheet>
      )}
    </main>
  );
}

/** Seçim listesindeki küçük dikey yüz (fotoğraf yoksa adın baş harfi). */
function AvatarThumb({
  avatarKey,
  hasImage,
  name,
}: {
  avatarKey: string;
  hasImage: boolean;
  name: string;
}) {
  return (
    <CharacterFace
      id={`eva-${avatarKey}`}
      name={name}
      hasFace={false}
      catalogAvatar={hasImage ? avatarKey : null}
      variant="portrait"
      className="aspect-[3/4] w-full rounded-[14px] text-3xl"
    />
  );
}

function MenuRow({
  href,
  onClick,
  title,
  body,
  Icon,
}: {
  href?: string;
  onClick?: () => void;
  title: string;
  body: string;
  Icon: ComponentType<{ size?: number }>;
}) {
  const inner = (
    <>
      <span className="rounded-full bg-surface-strong p-2 text-accent">
        <Icon size={20} />
      </span>
      <span className="min-w-0 flex-1 text-left">
        <span className="block font-semibold">{title}</span>
        <span className="block text-xs text-muted">{body}</span>
      </span>
      <ChevronRight size={18} className="text-muted" />
    </>
  );
  const cls = "flex w-full items-center gap-3 p-4 hover:bg-surface-strong";
  return href ? (
    <Link href={href} className={cls}>
      {inner}
    </Link>
  ) : (
    <button type="button" onClick={onClick} className={cls}>
      {inner}
    </button>
  );
}
