"use client";

/**
 * Sesli / görüntülü görüşme ekranı (Faz 2-3). "EVA'yı ara"ya basınca backend bir görüşme açar ve kısa
 * ömürlü bir LiveKit token'ı verir; tarayıcı odaya bağlanıp mikrofonu açar, EVA'nın ajanı
 * da aynı odaya katılır. Ses doğrudan tarayıcı ↔ LiveKit arasında akar.
 *
 * Ekranda: EVA'nın durumu (dinliyor / düşünüyor / konuşuyor), canlı yazıya dökülen konuşma,
 * kalan süre, mikrofon ve kapat düğmeleri; görüşme bitince gecikme panosu. Görüntülü
 * görüşmede EVA'nın avatarı odaya katılıp yüz videosunu yayınlar. Görüşmeden önce EVA'nın sesi
 * ve yüzü seçilir (hazır sesler/yüzler ya da kullanıcının kendi onaylı sesi/fotoğrafı).
 */

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  ConnectionState,
  createLocalAudioTrack,
  Room,
  RoomEvent,
  Track,
  type Participant,
  type RemoteTrack,
} from "livekit-client";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { MediaPicker } from "@/components/MediaPicker";
import { AppShell, PageHeader } from "@/components/AppShell";
import { CharacterFace } from "@/components/characters/CharacterFace";
import { CrisisBanner } from "@/components/CrisisBanner";
import { EvaPortrait } from "@/components/EvaPortrait";
import { MicIcon, MicOffIcon, PhoneOffIcon, VideoIcon } from "@/components/icons";
import { usePersonaParam } from "@/hooks/usePersonaParam";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  ApiError,
  avatarImageUrl,
  callStatus,
  endCall,
  errorCode,
  latencyReport,
  mediaOptions,
  startCall,
  warmupCall,
  gpuStatus,
  type GpuState,
  type Call,
  type CallMode,
  type LatencyReport,
} from "@/lib/api/client";

const t = messages();

type Phase = "idle" | "connecting" | "in_call" | "ended";

// Ajan normalde birkaç saniyede katılır; ilk kurulumda modeller yüklenirken biraz uzayabilir.
const AGENT_JOIN_TIMEOUT_MS = 25_000;
// GPU durumu ilk dakikalarda sık, sonra seyrek sorulur; hazır olana kadar bırakılmaz (soğuk
// açılış 10 dakikayı geçebiliyor: ekran "hazırlanıyor"da takılı kalıyordu, 2026-12-02).
const GPU_POLL_MS = 3_000;
const GPU_POLL_SLOW_AFTER_MS = 10 * 60_000;
const GPU_POLL_SLOW_MS = 10_000;
type AgentState = "initializing" | "listening" | "thinking" | "speaking" | "idle";
type Line = { id: string; who: "user" | "eva"; text: string; final: boolean };

export default function CallPage() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user} mobileNav={false}>
      <Suspense fallback={null}>
        <VoiceCall />
      </Suspense>
    </AppShell>
  );
}

/** ``?karakter=<id>`` / ``?miras=<id>`` verilirse o personayla, yoksa EVA ile görüşme.
 * Miras'ta ses ve yüz her zaman sahibinindir; seçici gösterilmez, varsayılan görüntülü. */
function VoiceCall() {
  const { personaId, kind, name, character } = usePersonaParam();
  const wantsVideo = useSearchParams().get("mod") === "video";

  const [phase, setPhase] = useState<Phase>("idle");
  const [mode, setMode] = useState<CallMode>("voice");
  const [hasVideo, setHasVideo] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [agentState, setAgentState] = useState<AgentState | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [muted, setMuted] = useState(false);
  // Ajanın odadaki işaretleri: kriz görüldü (112 bandı), avatar açılamadı (sesli devam).
  const [crisis, setCrisis] = useState(false);
  // Yüz (GPU) durumu: görüşmede GPU düşerse ajan sesli devam eder ve yüzü yeniden açmayı dener.
  const [avatarState, setAvatarState] = useState<"ok" | "reconnecting" | "down">("ok");
  // İnternet kısa süre koparsa LiveKit kendisi yeniden bağlanır; bu sırada görüşme kapanmaz.
  const [reconnecting, setReconnecting] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [deadline, setDeadline] = useState<number | null>(null);
  const [report, setReport] = useState<LatencyReport | null>(null);
  const roomRef = useRef<Room | null>(null);
  const callRef = useRef<Call | null>(null);
  const audioHost = useRef<HTMLDivElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  // Yüzü olan karakterle ve Miras'la görüntülü görüşme daha doğal: varsayılan o olsun.
  const prefersVideo = wantsVideo || kind === "legacy" || Boolean(character?.has_face);
  const [videoDefaulted, setVideoDefaulted] = useState(false);
  if (prefersVideo && !videoDefaulted) {
    setVideoDefaulted(true);
    setMode("video");
  }

  const loadReport = useCallback(async () => {
    try {
      setReport(await latencyReport());
    } catch {
      /* pano yüklenemezse görüşme yine de çalışır */
    }
  }, []);

  // Görüntülü görüşmede EVA'nın seçili yüzünün fotoğrafı: avatar bağlanana kadar siluet yerine o
  // görünür, görüntü gelince yerini canlı yüze bırakır (sıçrama değil, aynı yüz).
  const [evaFace, setEvaFace] = useState<string | null>(null);
  useEffect(() => {
    if (kind !== "eva" || mode !== "video") return;
    let cancelled = false;
    let url: string | null = null;
    mediaOptions()
      .then(async (o) => {
        const key = o.selected.avatar;
        if (!key || !o.avatars.some((a) => a.key === key && a.has_image)) return;
        url = await avatarImageUrl(key);
        if (cancelled) URL.revokeObjectURL(url);
        else setEvaFace(url);
      })
      .catch(() => {
        /* fotoğraf yüklenemezse portre/siluet kalır */
      });
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [kind, mode]);

  // Ekran açılır açılmaz GPU'yu uyandır: "Ara"ya basılana kadar sunucu ısınmış olsun.
  useEffect(() => {
    warmupCall().catch(() => {
      /* uyandırma başarısızsa görüşme yine açılır, yalnızca biraz bekler */
    });
  }, []);

  // GPU durumu: hazır olana kadar birkaç saniyede bir sorulur. Kapalı serverless GPU'nun açılması
  // 1-4 dk sürebilir; bu sırada "Ara" düğmesi bekler, kullanıcı neyi beklediğini görür.
  const [gpu, setGpu] = useState<GpuState | null>(null);
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const startedAt = Date.now();
    const poll = async () => {
      let state: GpuState = "unavailable";
      try {
        state = (await gpuStatus()).state;
      } catch {
        /* sorgu başarısızsa görüşme yine denenebilir */
      }
      if (cancelled) return;
      setGpu(state);
      if (state !== "ready") {
        const slow = Date.now() - startedAt > GPU_POLL_SLOW_AFTER_MS;
        timer = setTimeout(() => void poll(), slow ? GPU_POLL_SLOW_MS : GPU_POLL_MS);
      }
    };
    void poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, []);
  const gpuStarting = gpu === null || gpu === "starting";

  useEffect(() => {
    let cancelled = false;
    latencyReport()
      .then((r) => {
        if (!cancelled) setReport(r);
      })
      .catch(() => {
        /* pano yüklenemezse görüşme yine de çalışır */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [lines]);

  const hangUp = useCallback(async () => {
    const room = roomRef.current;
    const call = callRef.current;
    roomRef.current = null;
    callRef.current = null;
    await room?.disconnect();
    if (call) {
      try {
        await endCall(call.call_id);
      } catch {
        /* ajan da görüşmeyi kapatır; burada hata önemli değil */
      }
    }
    setPhase("ended");
    setAgentState(null);
    setSecondsLeft(null);
    setDeadline(null);
    // Son turun süreleri yazılsın diye biraz bekleyip panoyu yenile.
    setTimeout(() => void loadReport(), 1500);
  }, [loadReport]);

  // Sayfadan çıkılırsa görüşmeyi kapat.
  useEffect(() => {
    return () => {
      void roomRef.current?.disconnect();
    };
  }, []);

  // Kalan süre sayacı; süre bitince kapat (ajan da kapatır, bu sadece ekran için).
  useEffect(() => {
    if (phase !== "in_call" || deadline === null) return;
    const id = setInterval(() => {
      const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
      setSecondsLeft(left);
      if (left === 0) void hangUp();
    }, 1000);
    return () => clearInterval(id);
  }, [phase, deadline, hangUp]);

  // Ajan (EVA) belli bir süre içinde odaya katılmazsa sonsuza kadar bekletme.
  useEffect(() => {
    if (phase !== "in_call" || agentState !== null) return;
    const id = setTimeout(() => {
      setError(t.call.agentMissing);
      void hangUp();
    }, AGENT_JOIN_TIMEOUT_MS);
    return () => clearTimeout(id);
  }, [phase, agentState, hangUp]);

  async function start() {
    setError(null);
    setLines([]);
    setHasVideo(false);
    setAvatarState("ok");
    setReconnecting(false);
    setPhase("connecting");
    let call: Call;
    try {
      call = await startCall(mode, personaId ?? undefined);
    } catch (err) {
      setPhase("idle");
      const code = errorCode(err);
      if (code === "video_unavailable") setError(t.call.videoUnavailable);
      else if (code === "minutes_exhausted") setError(t.call.minutesExhausted);
      else if (err instanceof ApiError && err.status === 503) setError(t.call.notConfigured);
      else if (code === "no_active_voice") setError(t.call.noActiveVoice);
      else if (code === "no_active_avatar") setError(t.call.noActiveAvatar);
      else if (code === "persona_media_not_configured") setError(t.call.mediaNotConfigured);
      else if (code === "legacy_media_unavailable") setError(t.call.legacyMediaUnavailable);
      else if (err instanceof ApiError && err.status === 404) setError(t.call.notAvailable);
      else setError(t.call.failed);
      return;
    }
    callRef.current = call;

    const room = new Room({ adaptiveStream: true, dynacast: true });
    roomRef.current = room;
    room
      .on(RoomEvent.TrackSubscribed, (track: RemoteTrack) => {
        if (track.kind === Track.Kind.Audio) {
          const el = track.attach();
          audioHost.current?.appendChild(el);
        } else if (track.kind === Track.Kind.Video && videoRef.current) {
          // Avatarın yüz videosu (EVA adına yayın yapan avatar katılımcısından gelir).
          track.attach(videoRef.current);
          setHasVideo(true);
        }
      })
      .on(RoomEvent.TrackUnsubscribed, (track: RemoteTrack) => {
        track.detach().forEach((el) => el.remove());
        // Yüz gitti (ör. GPU düştü): yerine durum yazısı görünsün; yeni yüz gelince yine bağlanır.
        if (track.kind === Track.Kind.Video) setHasVideo(false);
      })
      .on(RoomEvent.ParticipantAttributesChanged, (_changed, participant: Participant) => {
        const value = participant.attributes["lk.agent.state"];
        if (value) setAgentState(value as AgentState);
        if (participant.attributes["eva.crisis"] === "1") setCrisis(true);
        const avatar = participant.attributes["eva.avatar"];
        if (avatar === "unavailable") setAvatarState("down");
        else if (avatar === "reconnecting") setAvatarState("reconnecting");
        else if (avatar === "ready") setAvatarState("ok");
      })
      .on(RoomEvent.Reconnecting, () => setReconnecting(true))
      .on(RoomEvent.Reconnected, () => setReconnecting(false))
      .on(RoomEvent.Disconnected, () => {
        if (roomRef.current !== room) return;
        void (async () => {
          // Ajan kurulumda düşerse odayı siler; sebebini sunucudan öğrenip kullanıcıya söyle.
          try {
            if ((await callStatus(call.call_id)).end_reason === "error") setError(t.call.failed);
          } catch {
            /* durum alınamazsa yalnızca "görüşme bitti" görünür */
          }
          await hangUp();
        })();
      });

    // Canlı yazı: ajan hem kullanıcının hem EVA'nın sözlerini "lk.transcription" akışıyla yollar.
    room.registerTextStreamHandler("lk.transcription", async (reader, participantInfo) => {
      const info = reader.info;
      const segmentId = info.attributes?.["lk.segment_id"] ?? info.id;
      const who: Line["who"] =
        participantInfo.identity === room.localParticipant.identity ? "user" : "eva";
      const final = info.attributes?.["lk.transcription_final"] === "true";
      let text = "";
      try {
        for await (const chunk of reader) {
          text += chunk;
          const snapshot = text;
          setLines((prev) => upsertLine(prev, { id: segmentId, who, text: snapshot, final }));
        }
      } catch {
        /* görüşme kapanırken yarım kalan yazı akışı: gelen kadarı ekranda kalır */
      }
    });

    // Mikrofon izni ve açılışı odaya bağlanmayla aynı anda (ikisi de yüzlerce ms sürebilir).
    const mic = createLocalAudioTrack({ echoCancellation: true, noiseSuppression: true });
    try {
      const [track] = await Promise.all([mic, room.connect(call.livekit_url, call.token)]);
      await room.localParticipant.publishTrack(track);
      await room.startAudio();
    } catch (err) {
      void mic.then((track) => track.stop()).catch(() => undefined);
      await room.disconnect();
      roomRef.current = null;
      setPhase("idle");
      const denied = err instanceof Error && /Permission|NotAllowed/i.test(err.name + err.message);
      setError(denied ? t.call.micDenied : t.call.failed);
      return;
    }
    if (room.state === ConnectionState.Connected) {
      setPhase("in_call");
      setMuted(false);
      setSecondsLeft(call.max_duration_s);
      setDeadline(Date.now() + call.max_duration_s * 1000);
    }
  }

  async function toggleMute() {
    const room = roomRef.current;
    if (!room) return;
    await room.localParticipant.setMicrophoneEnabled(muted);
    setMuted(!muted);
  }

  const statusText =
    phase === "connecting"
      ? t.call.connecting
      : agentState === "speaking"
        ? t.call.speaking
        : agentState === "thinking"
          ? t.call.thinking
          : agentState === "listening"
            ? t.call.listening
            : t.call.waitingAgent;

  const live = phase === "in_call" || phase === "connecting";
  const showVideo = hasVideo && phase === "in_call";
  const chatHref = personaId
    ? `/chat?${kind === "legacy" ? "miras" : "karakter"}=${personaId}`
    : "/chat";

  // Görüntülü görüşme sürerken tüm ekran yüzün: çerçeve yok, yüz kesilmeden sığdırılır,
  // yazılar ve düğmeler şeffaf biçimde görüntünün üstünde durur.
  if (mode === "video" && live) {
    return (
      <div className="fixed inset-0 z-50 overflow-hidden bg-black text-white">
        <video
          ref={videoRef}
          autoPlay
          playsInline
          className={`absolute inset-0 h-full w-full object-contain ${showVideo ? "" : "hidden"}`}
        />
        {!showVideo && (
          <div className="absolute inset-0">
            {character ? (
              <CharacterFace
                id={character.id}
                name={character.name}
                hasFace={character.has_face}
                className="absolute inset-0 h-full w-full text-7xl"
              />
            ) : evaFace ? (
              // eslint-disable-next-line @next/next/no-img-element -- yetkili blob adresi; next/image işlemez
              <img src={evaFace} alt="" className="absolute inset-0 h-full w-full object-contain" />
            ) : (
              <EvaPortrait className="absolute inset-0" />
            )}
          </div>
        )}

        {/* Üst: ad, durum, kalan süre ve her zaman görünen "AI simülasyonu" rozeti (§7). */}
        <div className="absolute inset-x-0 top-0 flex items-start justify-between gap-3 px-4 pt-[max(16px,env(safe-area-inset-top))] [text-shadow:0_1px_6px_rgba(0,0,0,0.9)]">
          <div>
            <p className="font-serif text-xl font-semibold">{name}</p>
            <p className="mt-0.5 flex items-center gap-2 text-sm text-white/85" aria-live="polite">
              {agentState === "speaking" && !muted && <Waveform />}
              {reconnecting ? t.call.reconnecting : muted ? t.call.muted : statusText}
              {secondsLeft !== null && (
                <span className="tabular-nums">
                  · {formatTime(secondsLeft)} {t.call.timeLeft}
                </span>
              )}
            </p>
          </div>
          <span className="rounded-full bg-black/30 px-2 py-0.5 text-[10px] font-medium text-amber">
            {t.app.aiBadge}
          </span>
        </div>

        {crisis && (
          <div className="absolute inset-x-0 top-20 px-4">
            <CrisisBanner />
          </div>
        )}

        {/* Alt: akan yazılar (kutusuz, şeffaf) ve düğmeler. */}
        <div className="absolute inset-x-0 bottom-0 px-4 pb-[max(20px,env(safe-area-inset-bottom))]">
          {phase === "in_call" && !hasVideo && agentState && (
            <p className="mb-3 text-center text-xs text-amber [text-shadow:0_1px_4px_rgba(0,0,0,0.9)]">
              {avatarState === "down"
                ? t.call.avatarDown
                : avatarState === "reconnecting"
                  ? t.call.avatarReconnecting
                  : t.call.mockAvatar}
            </p>
          )}
          <div className="mx-auto mb-5 max-w-2xl space-y-1.5 [text-shadow:0_1px_6px_rgba(0,0,0,0.95)]">
            {lines.slice(-3).map((line) => (
              <p
                key={line.id}
                className={`text-[16px] leading-snug ${line.who === "user" ? "text-right text-white/75" : "text-white"} ${line.final ? "" : "opacity-80"}`}
              >
                {line.text}
              </p>
            ))}
          </div>
          {phase === "in_call" && (
            <div className="flex items-center justify-center gap-8">
              <button
                type="button"
                onClick={toggleMute}
                aria-label={muted ? t.call.unmute : t.call.mute}
                className={`flex h-16 w-16 items-center justify-center rounded-full backdrop-blur-md ${muted ? "bg-white/25" : "bg-white/10"}`}
              >
                {muted ? <MicOffIcon size={26} /> : <MicIcon size={26} />}
              </button>
              <button
                type="button"
                onClick={() => void hangUp()}
                aria-label={t.call.hangUp}
                className="flex h-14 w-14 items-center justify-center rounded-full bg-danger/90 text-white"
              >
                <PhoneOffIcon />
              </button>
            </div>
          )}
        </div>
        <div ref={audioHost} hidden />
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col">
      <PageHeader title={mode === "video" ? t.call.titleVideo : t.call.title} back={chatHref}>
        {/* Her zaman görünen "AI simülasyonu" rozeti (CLAUDE.md §7). */}
        <span className="rounded-full border border-amber/40 bg-amber/10 px-2 py-0.5 text-[10px] font-medium text-amber">
          {t.app.aiBadge}
        </span>
      </PageHeader>

      {crisis && <CrisisBanner />}

      <main className="flex flex-1 flex-col gap-5 px-4 pb-6 pt-4 lg:px-6">
        <section className="card-raised relative overflow-hidden">
          <Stage
            character={character}
            name={kind === "eva" ? null : name}
            active={phase === "in_call"}
            speaking={agentState === "speaking"}
          />
          <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/80 via-black/40 to-transparent px-5 pb-5 pt-16 text-center text-white">
            <p className="font-serif text-2xl font-semibold">{name}</p>
            {live ? (
              <p
                className="mt-1 flex items-center justify-center gap-2 text-sm text-white/80"
                aria-live="polite"
              >
                {agentState === "speaking" && !muted && <Waveform />}
                {reconnecting ? t.call.reconnecting : muted ? t.call.muted : statusText}
                {secondsLeft !== null && (
                  <span className="tabular-nums">
                    · {formatTime(secondsLeft)} {t.call.timeLeft}
                  </span>
                )}
              </p>
            ) : (
              phase === "ended" && <p className="mt-1 text-sm text-white/80">{t.call.ended}</p>
            )}
          </div>
        </section>

        {error && (
          <p role="alert" className="text-center text-sm text-danger">
            {error}
            {error === t.call.minutesExhausted && (
              <>
                {" "}
                <Link href="/planlar" className="underline">
                  {t.billing.seePlans}
                </Link>
              </>
            )}
          </p>
        )}

        {lines.length > 0 && (
          <div className="card max-h-48 space-y-2 overflow-y-auto p-4">
            {lines.map((line) => (
              <p
                key={line.id}
                className={`text-[15px] leading-snug ${line.who === "user" ? "text-right text-muted" : "text-text"} ${line.final ? "" : "opacity-70"}`}
              >
                <span className="mr-1 text-[11px] text-muted">
                  {line.who === "user" ? t.call.you : name}
                </span>
                {line.text}
              </p>
            ))}
            <div ref={bottomRef} />
          </div>
        )}

        {(phase === "idle" || phase === "ended") && (
          <div className="space-y-4">
            <div
              className="grid grid-cols-2 gap-2 rounded-2xl bg-surface-strong p-1"
              role="radiogroup"
            >
              {(["voice", "video"] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  role="radio"
                  aria-checked={mode === m}
                  onClick={() => setMode(m)}
                  className={`flex items-center justify-center gap-2 rounded-xl py-2.5 text-sm font-semibold ${mode === m ? "bg-surface text-text shadow-sm" : "text-muted"}`}
                >
                  {m === "voice" ? <MicIcon size={16} /> : <VideoIcon size={16} />}
                  {m === "voice" ? t.call.modeVoice : t.call.modeVideo}
                </button>
              ))}
            </div>
            <button
              type="button"
              onClick={start}
              disabled={gpuStarting}
              aria-busy={gpuStarting}
              className="btn-primary glow-ring flex w-full items-center justify-center gap-2 rounded-2xl py-4 text-lg font-semibold disabled:cursor-wait disabled:opacity-70"
            >
              {gpuStarting ? (
                <span
                  aria-hidden
                  className="h-5 w-5 animate-spin rounded-full border-2 border-current border-t-transparent"
                />
              ) : mode === "video" ? (
                <VideoIcon />
              ) : (
                <MicIcon />
              )}{" "}
              {gpuStarting
                ? t.call.gpuStarting
                : phase === "ended"
                  ? t.call.callAgain
                  : t.call.start}
            </button>
            <p
              className={`text-center text-xs ${gpu === "unavailable" ? "text-danger" : "text-muted"}`}
              role="status"
            >
              {gpu === "starting"
                ? t.call.gpuStartingHint
                : gpu === "unavailable"
                  ? t.call.gpuUnavailable
                  : t.call.startHint}
            </p>
            {kind !== "legacy" && (
              <details className="card p-4">
                <summary className="cursor-pointer text-sm font-semibold">
                  {t.call.chooseMedia}
                </summary>
                <div className="mt-3">
                  <MediaPicker
                    mode={mode}
                    personaId={personaId ?? undefined}
                    personaName={character?.name}
                  />
                </div>
              </details>
            )}
            <details className="card p-4">
              <summary className="cursor-pointer text-sm font-semibold">
                {t.call.latencyTitle}
              </summary>
              <LatencyBoard report={report} />
            </details>
          </div>
        )}
      </main>

      {phase === "in_call" && (
        <footer className="sticky bottom-0 flex items-center justify-center gap-8 border-t border-border bg-bg-0/90 px-3 pb-[max(16px,env(safe-area-inset-bottom))] pt-4 backdrop-blur-xl">
          <button
            type="button"
            onClick={toggleMute}
            aria-label={muted ? t.call.unmute : t.call.mute}
            className={`flex h-16 w-16 items-center justify-center rounded-full ${muted ? "border border-border bg-surface-strong text-text" : "btn-primary glow-ring"}`}
          >
            {muted ? <MicOffIcon size={26} /> : <MicIcon size={26} />}
          </button>
          <button
            type="button"
            onClick={() => void hangUp()}
            aria-label={t.call.hangUp}
            className="flex h-14 w-14 items-center justify-center rounded-full bg-danger text-white"
          >
            <PhoneOffIcon />
          </button>
        </footer>
      )}
      <div ref={audioHost} hidden />
    </div>
  );
}

function upsertLine(lines: Line[], next: Line): Line[] {
  const i = lines.findIndex((l) => l.id === next.id);
  if (i === -1) return [...lines, next].slice(-30);
  const copy = lines.slice();
  copy[i] = next;
  return copy;
}

function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

function Stage({
  character,
  name,
  active,
  speaking,
}: {
  character: ReturnType<typeof usePersonaParam>["character"];
  // EVA için null: onun portresi gösterilir; Miras'ta adın baş harfi.
  name: string | null;
  active: boolean;
  speaking: boolean;
}) {
  return (
    <div className="relative aspect-[3/4] w-full sm:aspect-video">
      {character ? (
        <CharacterFace
          id={character.id}
          name={character.name}
          hasFace={character.has_face}
          className="absolute inset-0 h-full w-full text-6xl"
        />
      ) : name ? (
        <span className="btn-primary absolute inset-0 flex items-center justify-center font-serif text-7xl">
          {name.slice(0, 1).toUpperCase()}
        </span>
      ) : (
        <EvaPortrait className="absolute inset-0" />
      )}
      {active && (
        <span
          className={`pointer-events-none absolute inset-0 rounded-[24px] ring-4 ring-inset transition-opacity duration-300 ${speaking ? "opacity-100 ring-accent/70" : "opacity-40 ring-accent/30"}`}
        />
      )}
    </div>
  );
}

function Waveform() {
  return (
    <span className="flex h-4 items-center gap-[3px]" aria-hidden="true">
      {[0.5, 0.9, 0.7, 1, 0.6].map((h, i) => (
        <span
          key={i}
          className="wave-bar w-[3px] rounded-full bg-white"
          style={{ height: `${h * 16}px`, animationDelay: `${i * 0.12}s` }}
        />
      ))}
    </span>
  );
}

const STAGE_ORDER = [
  "e2e_ms",
  "end_of_turn_ms",
  "stt_final_ms",
  "llm_ttft_ms",
  "tts_ttfb_ms",
] as const;

function LatencyBoard({ report }: { report: LatencyReport | null }) {
  const e2e = report?.stages["e2e_ms"];
  const target = report?.targets_ms["e2e_ms"]?.["p50"] ?? 800;
  return (
    <section className="mt-2">
      <p className="text-xs text-muted">{t.call.latencyHint}</p>
      {!e2e || e2e.count === 0 ? (
        <p className="mt-3 text-xs text-muted">{t.call.latencyEmpty}</p>
      ) : (
        <table className="mt-3 w-full text-xs">
          <thead className="text-muted">
            <tr>
              <th className="text-left font-normal" />
              <th className="text-right font-normal">p50</th>
              <th className="text-right font-normal">p95</th>
            </tr>
          </thead>
          <tbody>
            {STAGE_ORDER.map((stage) => {
              const s = report?.stages[stage];
              if (!s || s.count === 0) return null;
              const slow = stage === "e2e_ms" && (s.p50 ?? 0) > target;
              return (
                <tr key={stage} className={stage === "e2e_ms" ? "font-semibold" : ""}>
                  <td className="py-0.5">{t.call.stages[stage]}</td>
                  <td className={`text-right tabular-nums ${slow ? "text-danger" : ""}`}>
                    {fmtMs(s.p50)}
                  </td>
                  <td className="text-right tabular-nums">{fmtMs(s.p95)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}

function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "–";
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} sn` : `${Math.round(ms)} ms`;
}
