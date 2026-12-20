"use client";

/**
 * Karakter oluşturma / düzenleme akışı, telefon uygulaması gibi üç adımda:
 * 1) fotoğraf: tek fotoğraf ya da çizim karakterin yüzü olur (isteğe bağlı; yüklemeden önce
 *    hak ve 18+ beyanı), 2) ad / kim / kişilik (+ isteğe bağlı ayrıntılar), 3) ses ve kayıt.
 * Düzenlemede adım yoktur: yüz, kişilik ve ses tek sayfada, altta tek Kaydet.
 * Kullanıcının karakteri yalnızca kendisine görünür; "Herkes"e açma seçeneği yalnızca adminde.
 */

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ChevronRight, ImageIcon, PlayIcon, UserIcon } from "@/components/icons";
import { Checkbox, ErrorText, PrimaryButton, TextField } from "@/components/ui";
import { messages } from "@/i18n";
import {
  ApiError,
  catalogVoicePreview,
  createCharacter,
  errorCode,
  mediaOptions,
  removeCharacterFace,
  removeCharacterVoice,
  updateCharacter,
  uploadCharacterFace,
  uploadCharacterVoice,
  type Character,
  type CharacterIn,
  type MediaOption,
} from "@/lib/api/client";
import { CharacterFace, forgetCharacterFace } from "./CharacterFace";
import { useRecorder } from "@/hooks/useRecorder";

// Uygulama içi ses kaydı en fazla bu kadar sürer (ses sunucusu 5-30 sn'lik örnek kullanıyor).
const VOICE_RECORD_MAX_S = 30;

const t = messages().characters;
const w = t.wizard;

const IMAGE_TYPES = "image/jpeg,image/png,image/webp";
const STEPS = [w.steps.photo, w.steps.about, w.steps.voice] as const;

export function CharacterForm({
  initial,
  canPublish,
  mediaOnly = false,
  defaultVisibility = "private",
  onSaved,
}: {
  initial: Character | null;
  canPublish: boolean;
  // Yalnızca yüz ve ses (yönetim panelinde EVA).
  mediaOnly?: boolean;
  defaultVisibility?: CharacterIn["visibility"];
  onSaved: (character: Character) => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [identity, setIdentity] = useState(initial?.identity ?? "");
  const [personality, setPersonality] = useState(initial?.personality ?? "");
  const [speakingStyle, setSpeakingStyle] = useState(initial?.speaking_style ?? "");
  const [exampleUser, setExampleUser] = useState(initial?.example_dialogs[0]?.user ?? "");
  const [examplePersona, setExamplePersona] = useState(initial?.example_dialogs[0]?.persona ?? "");
  const [timeAwareness, setTimeAwareness] = useState<CharacterIn["time_awareness"]>(
    initial?.time_awareness ?? "aware_of_present",
  );
  const [visibility, setVisibility] = useState<CharacterIn["visibility"]>(
    initial?.visibility ?? defaultVisibility,
  );
  const [voiceKey, setVoiceKey] = useState<string | null>(initial?.voice_key ?? null);
  const [voices, setVoices] = useState<MediaOption[]>([]);
  const [photo, setPhoto] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [removeFace, setRemoveFace] = useState(false);
  const [rights, setRights] = useState(false);
  const [voiceFile, setVoiceFile] = useState<File | null>(null);
  const [removeVoice, setRemoveVoice] = useState(false);
  const [voiceRights, setVoiceRights] = useState(false);
  const recorder = useRecorder("audio", VOICE_RECORD_MAX_S);
  // Ses kaydı yüklendiyse (ya da yeni seçildiyse) karakter onunla konuşur; hazır seslerden
  // hiçbiri seçili görünmez. Hazır bir ses seçmek kaydı bırakır.
  const usingUpload = Boolean(voiceFile || (initial?.has_voice && !removeVoice));
  function pickCatalogVoice(key: string | null) {
    setVoiceKey(key);
    setVoiceFile(null);
    if (initial?.has_voice) setRemoveVoice(true);
  }

  async function recordVoice() {
    if (recorder.recording) {
      recorder.stop();
      return;
    }
    const result = await recorder.start();
    if (!result) return;
    const ext = result.blob.type.includes("mp4")
      ? "m4a"
      : result.blob.type.includes("ogg")
        ? "ogg"
        : "webm";
    setVoiceFile(new File([result.blob], `${t.voiceRecorded}.${ext}`, { type: result.blob.type }));
    setRemoveVoice(false);
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [step, setStep] = useState(0);
  const single = initial !== null;
  const [moreOpen, setMoreOpen] = useState(
    Boolean(initial?.speaking_style || initial?.example_dialogs.length),
  );
  const [playing, setPlaying] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    mediaOptions()
      .then((o) => {
        if (!cancelled) setVoices(o.voices);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  // Önizleme adresi yeni dosya seçilince ya da sayfadan çıkınca bırakılır.
  const previewRef = useRef<string | null>(null);
  useEffect(
    () => () => {
      if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    },
    [],
  );

  function pickPhoto(file: File | null) {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = file ? URL.createObjectURL(file) : null;
    setPreview(previewRef.current);
    setPhoto(file);
  }

  const required = name.trim() && identity.trim() && personality.trim();
  const canSave = Boolean(required) && !busy && (!photo || rights) && (!voiceFile || voiceRights);
  // Her adımın "devam edilebilir mi" koşulu.
  const stepOk = [!photo || rights, Boolean(required), canSave];

  function go(next: number) {
    setError(null);
    setStep(Math.max(0, Math.min(STEPS.length - 1, next)));
  }

  async function submit() {
    if (!canSave) return;
    setBusy(true);
    setError(null);
    const body: CharacterIn = {
      name: name.trim(),
      identity: identity.trim(),
      personality: personality.trim(),
      speaking_style: speakingStyle.trim(),
      example_dialogs:
        exampleUser.trim() && examplePersona.trim()
          ? [
              { user: exampleUser.trim(), persona: examplePersona.trim() },
              // Formda yalnızca ilk örnek görünür; hazır karakterlerin diğerleri kaybolmasın.
              ...(initial?.example_dialogs.slice(1) ?? []),
            ]
          : [],
      time_awareness: timeAwareness,
      visibility,
      voice_key: voiceKey,
    };
    let saved: Character;
    try {
      if (!initial) saved = await createCharacter(body);
      else saved = mediaOnly ? initial : await updateCharacter(initial.id, body);
    } catch (err) {
      const code = errorCode(err);
      if (code?.startsWith("blocked_")) {
        // Ad engelliyse adın yazıldığı adıma dön ki kullanıcı hemen düzeltsin.
        setStep(1);
        setError(t.blockedName);
      } else setError(err instanceof ApiError && err.status === 409 ? t.limitError : t.saveError);
      setBusy(false);
      return;
    }
    try {
      if (photo) saved = await uploadCharacterFace(saved.id, photo);
      else if (removeFace && saved.has_face) saved = await removeCharacterFace(saved.id);
      // Kartlardaki önbellek eski görseli göstermesin.
      if (photo || removeFace) forgetCharacterFace(saved.id);
    } catch {
      // Karakter kaydedildi; yalnızca görsel olmadı. Düzenleme ekranında tekrar denenebilir.
      setError(t.faceError);
      setBusy(false);
      return;
    }
    try {
      if (voiceFile) saved = await uploadCharacterVoice(saved.id, voiceFile);
      else if (removeVoice && saved.has_voice) saved = await removeCharacterVoice(saved.id);
    } catch (err) {
      // Karakter kaydedildi; yalnızca ses olmadı. Düzenleme ekranında tekrar denenebilir.
      const code = errorCode(err);
      setError(
        code === "sample_too_short"
          ? t.voiceTooShort
          : code === "voice_server_unavailable"
            ? t.voiceServerOff
            : t.voiceError,
      );
      setBusy(false);
      return;
    }
    setBusy(false);
    onSaved(saved);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    // Son adımdan önce Enter tuşu kaydetmez, bir sonraki adıma geçer.
    if (!single && step < STEPS.length - 1) {
      if (stepOk[step]) go(step + 1);
      return;
    }
    void submit();
  }

  async function playVoice(key: string) {
    setPlaying(key);
    try {
      const url = await catalogVoicePreview(key);
      const audio = new Audio(url);
      audio.onended = () => {
        URL.revokeObjectURL(url);
        setPlaying(null);
      };
      await audio.play();
    } catch (err) {
      setPlaying(null);
      setError(errorCode(err) === "voice_unavailable" ? w.previewUnavailable : w.previewFailed);
    }
  }

  const showExistingFace = Boolean(
    !photo && ((initial?.has_face && !removeFace) || initial?.catalog_avatar),
  );
  const hasImage = Boolean(preview) || showExistingFace;

  return (
    <form onSubmit={onSubmit} className="space-y-5">
      {!single && (
        <Stepper
          step={step}
          // İleri bir adıma ancak aradaki adımlar tamamsa atlanır.
          onPick={(i) => {
            if (i <= step || stepOk.slice(0, i).every(Boolean)) go(i);
          }}
        />
      )}

      {(single || step === 0) && (
        <section className="space-y-4">
          {!single && <StepTitle title={w.photoTitle} body={w.photoBody} />}
          <label
            className={`relative mx-auto block aspect-[3/4] w-full ${single ? "max-w-[150px]" : "max-w-[260px]"} cursor-pointer overflow-hidden rounded-[26px] border-2 border-dashed border-border bg-surface transition-colors hover:border-accent`}
          >
            {preview ? (
              // eslint-disable-next-line @next/next/no-img-element -- yerel önizleme (blob adresi)
              <img src={preview} alt="" className="h-full w-full object-cover" />
            ) : showExistingFace && initial ? (
              <CharacterFace
                id={initial.id}
                name={initial.name}
                hasFace={initial.has_face && !removeFace}
                catalogAvatar={initial.catalog_avatar}
                className="h-full w-full"
              />
            ) : (
              <span className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
                <span className="btn-primary flex h-14 w-14 items-center justify-center rounded-full">
                  <ImageIcon size={26} />
                </span>
                <span className="font-semibold">{w.photoDrop}</span>
                <span className="text-xs text-muted">{w.photoFormats}</span>
              </span>
            )}
            {hasImage && (
              <span className="glass-chip absolute bottom-3 left-1/2 -translate-x-1/2 rounded-full px-4 py-1.5 text-sm font-semibold">
                {t.changePhoto}
              </span>
            )}
            <input
              type="file"
              accept={IMAGE_TYPES}
              className="sr-only"
              onChange={(e) => {
                pickPhoto(e.target.files?.[0] ?? null);
                setRemoveFace(false);
                setRights(false);
              }}
            />
          </label>
          {(photo || (initial?.has_face && !removeFace)) && (
            <button
              type="button"
              onClick={() => {
                pickPhoto(null);
                setRemoveFace(true);
              }}
              className="mx-auto block text-xs text-muted underline"
            >
              {t.removePhoto}
            </button>
          )}
          {photo && (
            <Checkbox checked={rights} onChange={setRights}>
              {t.rights}
            </Checkbox>
          )}
          {!single && (
            <PrimaryButton type="submit" disabled={!stepOk[0]}>
              {hasImage ? w.next : w.skipPhoto}
            </PrimaryButton>
          )}

          {!initial && (
            <>
              <div className="flex items-center gap-3 text-xs text-muted">
                <span className="h-px flex-1 bg-border" />
                {w.or}
                <span className="h-px flex-1 bg-border" />
              </div>
              <Link
                href="/profil/ses-yuz"
                className="flex items-center gap-3 rounded-2xl border border-border bg-surface p-4 hover:border-accent"
              >
                <span className="rounded-full bg-accent/15 p-2.5 text-accent">
                  <UserIcon size={22} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block font-semibold">{w.ownTitle}</span>
                  <span className="block text-xs text-muted">{w.ownBody}</span>
                </span>
                <ChevronRight size={18} className="text-muted" />
              </Link>
            </>
          )}
        </section>
      )}

      {(single ? !mediaOnly : step === 1) && (
        <section className="space-y-4">
          {!single && <StepTitle title={w.aboutTitle} body={w.aboutBody} />}
          <TextField
            label={t.name}
            placeholder={t.namePlaceholder}
            value={name}
            maxLength={80}
            onChange={(e) => setName(e.target.value)}
            required
          />
          <TextArea
            label={t.identity}
            placeholder={t.identityPlaceholder}
            value={identity}
            maxLength={2000}
            onChange={setIdentity}
          />
          <TextArea
            label={t.personality}
            placeholder={t.personalityPlaceholder}
            value={personality}
            maxLength={4000}
            onChange={setPersonality}
          />

          <div className="rounded-2xl border border-border bg-surface">
            <button
              type="button"
              aria-expanded={moreOpen}
              onClick={() => setMoreOpen((v) => !v)}
              className="flex w-full items-center justify-between p-4 text-left text-sm font-semibold"
            >
              {w.more}
              <ChevronRight
                size={18}
                className={`text-muted transition-transform ${moreOpen ? "rotate-90" : ""}`}
              />
            </button>
            {moreOpen && (
              <div className="space-y-4 px-4 pb-4">
                <TextArea
                  label={t.speakingStyle}
                  placeholder={t.speakingStylePlaceholder}
                  value={speakingStyle}
                  maxLength={4000}
                  onChange={setSpeakingStyle}
                />
                <section className="space-y-2 rounded-2xl bg-surface-strong p-3">
                  <span className="text-sm text-muted">{t.exampleTitle}</span>
                  <TextField
                    label={t.exampleUser}
                    value={exampleUser}
                    maxLength={500}
                    onChange={(e) => setExampleUser(e.target.value)}
                  />
                  <TextField
                    label={t.examplePersona}
                    value={examplePersona}
                    maxLength={1000}
                    onChange={(e) => setExamplePersona(e.target.value)}
                  />
                </section>
                <Choice label={t.timeAwareness}>
                  <Pill
                    active={timeAwareness === "aware_of_present"}
                    onClick={() => setTimeAwareness("aware_of_present")}
                  >
                    {t.awareOfPresent}
                  </Pill>
                  <Pill
                    active={timeAwareness === "in_era"}
                    onClick={() => setTimeAwareness("in_era")}
                  >
                    {t.inEra}
                  </Pill>
                </Choice>
                {canPublish && (
                  <Choice label={t.visibility}>
                    <Pill active={visibility === "public"} onClick={() => setVisibility("public")}>
                      {t.public}
                    </Pill>
                    <Pill
                      active={visibility === "private"}
                      onClick={() => setVisibility("private")}
                    >
                      {t.onlyMe}
                    </Pill>
                  </Choice>
                )}
              </div>
            )}
          </div>

          {error && !single && <ErrorText>{error}</ErrorText>}
          {!required && <p className="text-xs text-muted">{w.required}</p>}
          {!single && <NavButtons onBack={() => go(0)} next={w.next} nextDisabled={!stepOk[1]} />}
        </section>
      )}

      {(single || step === 2) && (
        <section className="space-y-4">
          <StepTitle
            title={single ? t.voice : w.voiceTitle}
            body={single ? w.voiceEditBody : w.voiceBody}
          />
          <div className="card space-y-3 p-4">
            <p className="font-semibold">{t.voiceUpload}</p>
            <p className="text-xs text-muted">{t.voiceUploadBody}</p>
            {voiceFile ? (
              <p className="truncate text-sm text-accent">{voiceFile.name}</p>
            ) : initial?.has_voice && !removeVoice ? (
              <p className="text-sm text-accent">{t.voiceUploaded}</p>
            ) : null}
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <button
                type="button"
                onClick={() => void recordVoice()}
                className={`rounded-full px-4 py-2 font-semibold ${recorder.recording ? "bg-danger text-white" : "btn-primary"}`}
              >
                {recorder.recording
                  ? `${t.voiceStop} · ${recorder.elapsed}/${VOICE_RECORD_MAX_S} sn`
                  : t.voiceRecord}
              </button>
              <label className="cursor-pointer rounded-full bg-surface-strong px-4 py-2 font-semibold">
                {voiceFile || (initial?.has_voice && !removeVoice) ? t.voiceChange : t.voiceUpload}
                <input
                  type="file"
                  accept="audio/*,.m4a,.mp3,.wav,.ogg,.webm"
                  className="sr-only"
                  onChange={(e) => {
                    setVoiceFile(e.target.files?.[0] ?? null);
                    setRemoveVoice(false);
                    e.target.value = "";
                  }}
                />
              </label>
              {(voiceFile || (initial?.has_voice && !removeVoice)) && (
                <button
                  type="button"
                  className="text-muted underline"
                  onClick={() => {
                    setVoiceFile(null);
                    setRemoveVoice(true);
                  }}
                >
                  {t.voiceRemove}
                </button>
              )}
            </div>
            {recorder.recording && <p className="text-xs text-muted">{t.voiceRecordHint}</p>}
            {busy && voiceFile && <p className="text-xs text-accent">{t.voicePreparing}</p>}
            {recorder.error && <ErrorText>{t.voiceMicError}</ErrorText>}
            {voiceFile && (
              <Checkbox checked={voiceRights} onChange={setVoiceRights}>
                {t.voiceRights}
              </Checkbox>
            )}
          </div>
          {!mediaOnly && <p className="text-center text-xs text-muted">{t.voiceOrPick}</p>}
          <ul
            hidden={mediaOnly}
            className="card divide-y divide-border overflow-hidden"
            role="radiogroup"
            aria-label={t.voice}
          >
            <VoiceRow
              name={t.defaultVoice}
              active={!usingUpload && voiceKey === null}
              onPick={() => pickCatalogVoice(null)}
            />
            {voices.map((v) => (
              <VoiceRow
                key={v.key}
                name={v.name}
                active={!usingUpload && voiceKey === v.key}
                onPick={() => pickCatalogVoice(v.key)}
                playing={playing === v.key}
                onPlay={() => void playVoice(v.key)}
              />
            ))}
          </ul>
          {error && <ErrorText>{error}</ErrorText>}
          {single ? (
            <PrimaryButton type="submit" disabled={!canSave}>
              {busy ? t.saving : t.save}
            </PrimaryButton>
          ) : (
            <NavButtons
              onBack={() => go(1)}
              next={busy ? t.saving : t.save}
              nextDisabled={!canSave}
            />
          )}
        </section>
      )}
    </form>
  );
}

/** Üstteki adım göstergesi: üç ince çubuk ve adım adları; geçilmiş adıma dokunup dönülebilir. */
function Stepper({ step, onPick }: { step: number; onPick: (i: number) => void }) {
  return (
    <nav aria-label={w.stepsLabel}>
      <p className="mb-2 text-xs text-muted">
        {w.step.replace("{n}", String(step + 1)).replace("{total}", String(STEPS.length))}
      </p>
      <ol className="grid grid-cols-3 gap-2">
        {STEPS.map((label, i) => (
          <li key={label}>
            <button
              type="button"
              onClick={() => onPick(i)}
              aria-current={i === step ? "step" : undefined}
              className="w-full text-left"
            >
              <span
                className={`block h-1 rounded-full ${i <= step ? "btn-primary" : "bg-surface-strong"}`}
              />
              <span
                className={`mt-1.5 block text-xs ${i === step ? "font-semibold text-text" : "text-muted"}`}
              >
                {label}
              </span>
            </button>
          </li>
        ))}
      </ol>
    </nav>
  );
}

function StepTitle({ title, body }: { title: string; body: string }) {
  return (
    <div>
      <h2 className="font-serif text-2xl font-semibold">{title}</h2>
      <p className="mt-1 text-sm text-muted">{body}</p>
    </div>
  );
}

/** Geri + ileri düğmeleri. İleri düğmesi formu gönderir; ara adımlarda bu bir sonraki adımdır. */
function NavButtons({
  onBack,
  next,
  nextDisabled,
}: {
  onBack: () => void;
  next: string;
  nextDisabled: boolean;
}) {
  return (
    <div className="flex gap-2 pt-1">
      <button
        type="button"
        onClick={onBack}
        className="rounded-xl border border-border px-5 py-3 text-sm font-semibold text-muted hover:text-text"
      >
        {w.prev}
      </button>
      <button
        type="submit"
        disabled={nextDisabled}
        className="btn-primary flex-1 rounded-xl py-3 font-semibold disabled:opacity-50"
      >
        {next}
      </button>
    </div>
  );
}

function VoiceRow({
  name,
  active,
  onPick,
  playing = false,
  onPlay,
}: {
  name: string;
  active: boolean;
  onPick: () => void;
  playing?: boolean;
  onPlay?: () => void;
}) {
  return (
    <li className="flex items-center gap-3 p-3">
      <button
        type="button"
        role="radio"
        aria-checked={active}
        onClick={onPick}
        className="flex min-w-0 flex-1 items-center gap-3 py-1 text-left"
      >
        <span
          className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2 ${
            active ? "border-accent" : "border-border"
          }`}
        >
          {active && <span className="btn-primary h-2.5 w-2.5 rounded-full" />}
        </span>
        <span className={`truncate ${active ? "font-semibold" : ""}`}>{name}</span>
      </button>
      {onPlay && (
        <button
          type="button"
          onClick={onPlay}
          disabled={playing}
          className="flex shrink-0 items-center gap-1.5 rounded-full bg-surface-strong px-3 py-1.5 text-xs font-semibold disabled:opacity-60"
        >
          <PlayIcon size={14} /> {playing ? w.playing : w.play}
        </button>
      )}
    </li>
  );
}

function TextArea({
  label,
  value,
  onChange,
  placeholder,
  maxLength,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  maxLength: number;
}) {
  return (
    <label className="block text-sm">
      <span className="text-muted">{label}</span>
      <textarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        maxLength={maxLength}
        rows={3}
        className="mt-1 w-full resize-y rounded-xl border border-border bg-bg-0/60 px-4 py-3 text-base outline-none focus:border-accent"
      />
    </label>
  );
}

function Choice({ label, children }: { label: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <span className="text-sm text-muted">{label}</span>
      <div className="flex flex-wrap gap-2" role="radiogroup" aria-label={label}>
        {children}
      </div>
    </section>
  );
}

function Pill({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={active}
      onClick={onClick}
      className={`rounded-full border px-3 py-1.5 text-sm ${active ? "border-accent bg-accent/15" : "border-border"}`}
    >
      {children}
    </button>
  );
}
