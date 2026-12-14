"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type ComponentType } from "react";
import { AppShell } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { CharacterFace } from "@/components/characters/CharacterFace";
import { EvaLive } from "@/components/EvaPortrait";
import { InstallHint } from "@/components/InstallHint";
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
  VideoIcon,
} from "@/components/icons";
import { Sheet } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { avatarImageUrl, mediaOptions, setMediaPreference, type User } from "@/lib/api/client";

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

type Sheet = "menu" | "looks" | "video" | "voice" | null;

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
 * selamlama, görüntülü / sesli / yazılı konuşma ve EVA Avatarları sırası.
 * EVA Avatarları sırası EVA karakterlerini listeler: her biri bir yüz + ona eşli ses (media.yaml).
 */
function Home({ user }: { user: User }) {
  const [sheet, setSheet] = useState<Sheet>(null);
  const [media, setMedia] = useState<MediaState | null>(null);
  const [image, setImage] = useState<{ key: string; url: string } | null>(null);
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
  }, [reloadMedia]);

  const avatarKey = media?.selected.avatar ?? "";
  const current = media?.avatars.find((a) => a.key === avatarKey) ?? null;
  // "persona": adminin EVA için yüklediği yüz (yönetim paneli).
  const hasImage = avatarKey === "persona" || (current?.has_image ?? false);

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
    } catch {
      setPickError(true);
    } finally {
      setSaving(null);
    }
  }

  // EVA Avatarları: ana sayfada ve görüşme penceresinde aynı sıra. Yüz seçilince eşli sesi de gelir.
  const evaRow = (
    <div
      role="radiogroup"
      aria-label={th.evas}
      className="no-scrollbar flex gap-4 overflow-x-auto px-6 pb-1 pt-3 lg:px-10"
    >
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
            className="flex w-[68px] shrink-0 flex-col items-center gap-2"
          >
            <span
              className={`rounded-full p-[3px] transition-shadow ${active ? "shadow-[0_0_0_2px_var(--accent),0_0_18px_var(--accent)]" : ""}`}
            >
              <span
                className={`relative block h-[60px] w-[60px] overflow-hidden rounded-full transition-opacity ${saving === a.key ? "opacity-50" : ""}`}
              >
                <CharacterFace
                  id={`eva-${a.key}`}
                  name={a.name}
                  hasFace={false}
                  catalogAvatar={a.has_image ? a.key : null}
                  className="h-full w-full rounded-full object-top"
                />
                <MiniLoop avatarKey={a.key} />
              </span>
            </span>
            <span
              className={`w-full truncate text-center text-xs ${active ? "font-semibold text-text" : "text-muted"}`}
            >
              {a.name}
            </span>
          </button>
        );
      })}
    </div>
  );

  return (
    <main className="relative flex flex-1 flex-col">
      <section className="relative h-[60svh] min-h-[400px] max-h-[640px] lg:h-[68svh] lg:max-h-[760px]">
        <EvaLive avatarKey={avatarKey} imageUrl={imageUrl} />

        <header className="relative flex items-center justify-end px-4 pt-3 lg:px-8 lg:pt-6">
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

      <InstallHint />

      {evas.length > 0 && (
        <section className="pt-7" aria-labelledby="evas-title">
          <div className="flex items-baseline justify-between px-6 lg:px-10">
            <h2 id="evas-title" className="text-[15px] font-semibold">
              {th.evas}
            </h2>
            <button type="button" onClick={() => setSheet("looks")} className="text-sm text-accent">
              {th.pickMore}
            </button>
          </div>
          {evaRow}
          {pickError && <p className="px-6 pt-2 text-sm text-danger lg:px-10">{th.pickFailed}</p>}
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

      {/* Görüşmeden önce hafif bir pencere: kiminle konuşacağını seç (yüz + kendi sesi), "Başla". */}
      {(sheet === "video" || sheet === "voice") && (
        <Sheet
          title={sheet === "video" ? th.video : th.voiceCall}
          onClose={() => {
            setSheet(null);
            reloadMedia();
          }}
        >
          <p className="-mt-1 mb-1 text-sm text-muted">{th.whoTitle}</p>
          <div className="-mx-6">{evaRow}</div>
          {pickError && <p className="pt-2 text-sm text-danger">{th.pickFailed}</p>}
          <Link
            href={sheet === "video" ? "/gorusme?mod=video" : "/gorusme?mod=ses"}
            className="btn-primary mt-5 flex h-14 w-full items-center justify-center gap-2.5 rounded-[18px] text-[15px] font-semibold"
          >
            {sheet === "video" ? <VideoIcon size={20} /> : <MicIcon size={20} />} {th.startCall}
          </Link>
        </Sheet>
      )}
    </main>
  );
}

/**
 * Yuvarlak yüzün üstünde küçük döngü video (public/eva/<anahtar>-mini.mp4). Video yoksa ya da
 * açılamazsa görünmez; altında fotoğraf kalır.
 */
function MiniLoop({ avatarKey }: { avatarKey: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return null;
  return (
    <video
      src={`/eva/${avatarKey}-mini.mp4`}
      autoPlay
      loop
      muted
      playsInline
      preload="metadata"
      aria-hidden="true"
      onError={() => setFailed(true)}
      className="absolute inset-0 h-full w-full object-cover object-top"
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
