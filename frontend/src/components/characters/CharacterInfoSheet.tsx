"use client";

import Link from "next/link";
import { useState } from "react";
import { MicIcon, SendIcon, VideoIcon } from "@/components/icons";
import { ErrorText, Sheet } from "@/components/ui";
import { messages } from "@/i18n";
import { deleteCharacter, type Character } from "@/lib/api/client";
import { characterTags } from "./CharacterCard";
import { CharacterFace } from "./CharacterFace";

const t = messages();

/**
 * Kartın (i) düğmesiyle açılan bilgi penceresi: karakterin kim olduğu, kişiliği, konuşma
 * tarzı; yaz / ara; kendi karakteriyse düzenle ve sil (silme iki dokunuşla).
 */
export function CharacterInfoSheet({
  character: c,
  onClose,
  onDeleted,
}: {
  character: Character;
  onClose: () => void;
  onDeleted: (id: string) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove() {
    if (!confirming) {
      setConfirming(true);
      return;
    }
    setBusy(true);
    try {
      await deleteCharacter(c.id);
      onDeleted(c.id);
    } catch {
      setError(t.characters.loadError);
      setBusy(false);
    }
  }

  return (
    <Sheet title={t.explore.info} onClose={onClose}>
      <div className="space-y-4">
        <div className="flex items-center gap-4">
          <CharacterFace
            id={c.id}
            name={c.name}
            hasFace={c.has_face}
            catalogAvatar={c.catalog_avatar}
            variant="portrait"
            className="h-24 w-[72px] shrink-0 rounded-2xl pb-0! text-3xl!"
          />
          <div className="min-w-0">
            <p className="font-serif text-2xl font-semibold leading-tight">{c.name}</p>
            <p className="mt-1 flex flex-wrap gap-x-2 text-xs text-muted">
              {characterTags(c).map((tag) => (
                <span key={tag}>{tag}</span>
              ))}
            </p>
          </div>
        </div>

        <Detail label={t.characters.identity} text={c.identity} />
        <Detail label={t.characters.personality} text={c.personality} />
        <Detail label={t.characters.speakingStyle} text={c.speaking_style} />

        <div className="grid grid-cols-3 gap-2">
          <Link
            href={`/chat?karakter=${c.id}`}
            className="flex items-center justify-center gap-2 rounded-2xl bg-surface-strong py-3 text-sm font-semibold"
          >
            <SendIcon size={16} /> {t.characters.chat}
          </Link>
          <Link
            href={`/gorusme?karakter=${c.id}&mod=ses`}
            className="flex items-center justify-center gap-2 rounded-2xl bg-surface-strong py-3 text-sm font-semibold"
          >
            <MicIcon size={16} /> {t.characters.callVoice}
          </Link>
          <Link
            href={`/gorusme?karakter=${c.id}&mod=video`}
            className="btn-primary flex items-center justify-center gap-2 rounded-2xl py-3 text-sm font-semibold"
          >
            <VideoIcon size={16} /> {t.characters.callVideo}
          </Link>
        </div>

        {c.is_mine && (
          <div className="flex items-center justify-between border-t border-border pt-3 text-sm">
            <Link href={`/kesfet/yeni?id=${c.id}`} className="font-semibold text-accent">
              {t.characters.edit}
            </Link>
            <button
              type="button"
              disabled={busy}
              onClick={() => void remove()}
              className={confirming ? "font-semibold text-danger" : "text-muted underline"}
            >
              {confirming ? t.characters.deleteConfirm : t.characters.delete}
            </button>
          </div>
        )}
        {error && <ErrorText>{error}</ErrorText>}
      </div>
    </Sheet>
  );
}

function Detail({ label, text }: { label: string; text: string }) {
  if (!text.trim()) return null;
  return (
    <section>
      <h3 className="text-xs font-semibold uppercase tracking-[0.12em] text-muted">{label}</h3>
      <p className="mt-1 whitespace-pre-line text-[15px] leading-relaxed">{text}</p>
    </section>
  );
}
