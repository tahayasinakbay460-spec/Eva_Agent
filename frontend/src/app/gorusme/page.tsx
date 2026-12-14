"use client";

/**
 * Sesli / görüntülü görüşme ekranı (Faz 2-3). "EVA'yı ara"ya basınca backend bir görüşme açar ve kısa
 * ömürlü bir LiveKit token'ı verir; tarayıcı odaya bağlanıp mikrofonu açar, EVA'nın ajanı
 * da aynı odaya katılır. Ses doğrudan tarayıcı ↔ LiveKit arasında akar.
 *
 * Ekranda: EVA'nın durumu (dinliyor / düşünüyor / konuşuyor; konuşma yazıya dökülüp gösterilmez,
 * yüzü kapatmasın diye — sahibin isteği, 2026-12-05),
 * kalan süre, mikrofon ve kapat düğmeleri; görüşme bitince gecikme panosu. Görüntülü
 * görüşmede EVA'nın avatarı odaya katılıp yüz videosunu yayınlar. Görüşmeden önce EVA'nın sesi
 * ve yüzü seçilir (hazır sesler/yüzler ya da kullanıcının kendi onaylı sesi/fotoğrafı).
 */

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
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
import { AppShell } from "@/components/AppShell";
import { CharacterFace } from "@/components/characters/CharacterFace";
import { CrisisBanner } from "@/components/CrisisBanner";
import { EvaAura } from "@/components/EvaPortrait";
import { CloseIcon, MicIcon, MicOffIcon, PhoneOffIcon } from "@/components/icons";
import { usePersonaParam } from "@/hooks/usePersonaParam";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  ApiError,
  callStatus,
  endCall,
  errorCode,
  startCall,
  warmupCall,
  gpuStatus,
  type GpuState,
  type Call,
  type CallMode,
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
  const params = useSearchParams();
  const wanted = params.get("mod"); // "ses" | "video" | yok
  const autoStarted = useRef(false);
  const router = useRouter();

  const [phase, setPhase] = useState<Phase>("idle");
  const [mode, setMode] = useState<CallMode>("voice");
  const [hasVideo, setHasVideo] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [agentState, setAgentState] = useState<AgentState | null>(null);
  const [muted, setMuted] = useState(false);
  // Ajanın odadaki işaretleri: kriz görüldü (112 bandı), avatar açılamadı (sesli devam).
  const [crisis, setCrisis] = useState(false);
  // Yüz (GPU) durumu: görüşmede GPU düşerse ajan sesli devam eder ve yüzü yeniden açmayı dener.
  const [avatarState, setAvatarState] = useState<"ok" | "reconnecting" | "down">("ok");
  // İnternet kısa süre koparsa LiveKit kendisi yeniden bağlanır; bu sırada görüşme kapanmaz.
  const [reconnecting, setReconnecting] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [deadline, setDeadline] = useState<number | null>(null);
  const roomRef = useRef<Room | null>(null);
  const callRef = useRef<Call | null>(null);
  const audioHost = useRef<HTMLDivElement>(null);

  // Basılan düğme ne dediyse o: "ses" yalnızca sesli, "video" hem sesli hem görüntülü. Bağlantı
  // bir şey söylemiyorsa Miras görüntülü, diğerleri sesli açılır.
  const prefersVideo = wanted ? wanted === "video" : kind === "legacy";
  const [videoDefaulted, setVideoDefaulted] = useState(false);
  if (prefersVideo && !videoDefaulted) {
    setVideoDefaulted(true);
    setMode("video");
  }

  // Ekran açılır açılmaz GPU'yu uyandır: "Ara"ya basılana kadar sunucu ısınmış olsun.
  useEffect(() => {
    warmupCall(personaId ?? undefined).catch(() => {
      /* uyandırma başarısızsa görüşme yine açılır, yalnızca biraz bekler */
    });
  }, [personaId]);

  // GPU durumu: hazır olana kadar birkaç saniyede bir sorulur. Kapalı serverless GPU'nun açılması
  // 1-4 dk sürebilir; bu sırada "Ara" düğmesi bekler, kullanıcı neyi beklediğini görür.
  const [gpu, setGpu] = useState<GpuState | null>(null);
  // GPU açık ama görüşmenin klon sesi (kendi sesi / karakterin yüklü sesi) hazırlanıyor.
  const [voicePreparing, setVoicePreparing] = useState(false);
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const startedAt = Date.now();
    const poll = async () => {
      let state: GpuState = "unavailable";
      let preparingVoice = false;
      try {
        const status = await gpuStatus(personaId ?? undefined);
        state = status.state;
        preparingVoice = Boolean(status.voice_preparing);
      } catch {
        /* sorgu başarısızsa görüşme yine denenebilir */
      }
      if (cancelled) return;
      setGpu(state);
      setVoicePreparing(preparingVoice);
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
  }, [personaId]);
  const gpuStarting = gpu === null || gpu === "starting";

  // Ayrı bir "Ara" ekranı yok: GPU hazır olunca görüşme kendiliğinden açılır.
  useEffect(() => {
    if (autoStarted.current || gpuStarting || phase !== "idle") return;
    autoStarted.current = true;
    void start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gpuStarting, phase]);

  // Görüşme bitince (hata yoksa) geldiği yere döner.
  const leave = useCallback(() => {
    void roomRef.current?.disconnect();
    if (window.history.length > 1) router.back();
    else router.push("/");
  }, [router]);
  useEffect(() => {
    if (phase === "ended" && !error) leave();
  }, [phase, error, leave]);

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
  }, []);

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

  const showVideo = hasVideo && phase === "in_call";

  // Bekleme: GPU uyanıyor, odaya bağlanılıyor ya da yüz/ses henüz gelmedi. Bu sürede ekran
  // koyu lacivert kalır ve ne yapıldığını anlatan yazılar sırayla değişir (sahibin isteği,
  // 2026-12-05: ayrı bir arama ekranı yok, "Başla"dan sonra doğrudan bu ekran gelir).
  const preparing =
    !error &&
    (phase === "idle" ||
      phase === "connecting" ||
      (phase === "in_call" &&
        (agentState === null || (mode === "video" && !showVideo && avatarState === "ok"))));
  const who = name || "EVA";

  return (
    <div className="fixed inset-0 z-50 overflow-hidden bg-[#050a18] text-white">
      <video
        ref={videoRef}
        autoPlay
        playsInline
        className={`absolute inset-0 h-full w-full object-contain ${showVideo ? "" : "hidden"}`}
      />

      {preparing && (
        <Preparing name={who} video={mode === "video"} voicePreparing={voicePreparing} />
      )}

      {!preparing && !showVideo && phase === "in_call" && (
        // Sesli görüşme (ya da yüz gelmezse): yazı yok; ortada EVA'nın ışığı ya da karakterin
        // yüzü konuşurken büyüyüp parlıyor, dinlerken yavaşça nefes alıyor.
        <div className="absolute inset-0 flex items-center justify-center bg-[radial-gradient(ellipse_at_center,rgba(56,120,255,0.16),transparent_65%)]">
          <div
            className={`transition-transform duration-500 ${agentState === "speaking" ? "scale-110" : "scale-100"}`}
          >
            {character ? (
              <CharacterFace
                id={character.id}
                name={character.name}
                hasFace={character.has_face}
                className="eva-breathe h-56 w-56 rounded-full text-6xl"
              />
            ) : (
              <EvaAura speaking={agentState === "speaking"} className="h-64 w-64" />
            )}
          </div>
        </div>
      )}

      {/* Üst: ad, durum, kalan süre, "AI simülasyonu" rozeti (§7) ve kapat. */}
      <div className="absolute inset-x-0 top-0 flex items-start justify-between gap-3 px-4 pt-[max(16px,env(safe-area-inset-top))] [text-shadow:0_1px_6px_rgba(0,0,0,0.9)]">
        <div className="min-h-[44px]">
          {!preparing && phase === "in_call" && (
            <>
              <p className="font-serif text-xl font-semibold">{name}</p>
              <p
                className="mt-0.5 flex items-center gap-2 text-sm text-white/85"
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
            </>
          )}
        </div>
        <div className="flex items-center gap-2">
          <span className="rounded-full bg-black/30 px-2 py-0.5 text-[10px] font-medium text-amber">
            {t.app.aiBadge}
          </span>
          {phase !== "in_call" && (
            <button
              type="button"
              onClick={leave}
              aria-label={t.call.close}
              className="flex h-10 w-10 items-center justify-center rounded-full bg-white/10 backdrop-blur-md"
            >
              <CloseIcon size={18} />
            </button>
          )}
        </div>
      </div>

      {crisis && (
        <div className="absolute inset-x-0 top-20 px-4">
          <CrisisBanner />
        </div>
      )}

      {error && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-5 px-8 text-center">
          <p role="alert" className="max-w-sm text-[15px] text-white/90">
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
          <div className="flex gap-3">
            <button
              type="button"
              onClick={() => void start()}
              className="rounded-full bg-white px-5 py-2.5 text-sm font-semibold text-[#050a18]"
            >
              {t.call.callAgain}
            </button>
            <button
              type="button"
              onClick={leave}
              className="rounded-full bg-white/10 px-5 py-2.5 text-sm font-semibold"
            >
              {t.call.close}
            </button>
          </div>
        </div>
      )}

      {/* Alt: durum notu ve düğmeler (konuşma yazısı yok). */}
      {phase === "in_call" && (
        <div className="absolute inset-x-0 bottom-0 px-4 pb-[max(20px,env(safe-area-inset-bottom))]">
          {mode === "video" && !hasVideo && avatarState !== "ok" && (
            <p className="mb-3 text-center text-xs text-amber [text-shadow:0_1px_4px_rgba(0,0,0,0.9)]">
              {avatarState === "down" ? t.call.avatarDown : t.call.avatarReconnecting}
            </p>
          )}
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
        </div>
      )}
      <div ref={audioHost} hidden />
    </div>
  );
}

/** Hazırlık ekranı: koyu lacivert, ortada yavaşça nabız atan ışık, altında sırayla değişen yazılar.
 * GPU soğuk açılışı dakikalar sürebilir; yazılar döngüde döner ki bir şey yapıldığı belli olsun. */
function Preparing({
  name,
  video,
  voicePreparing,
}: {
  name: string;
  video: boolean;
  voicePreparing: boolean;
}) {
  const steps = (
    voicePreparing ? t.call.prepClonedVoice : video ? t.call.prepVideo : t.call.prepVoice
  ).map((s) => s.replace("{name}", name));
  const [i, setI] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setI((n) => n + 1), 2800);
    return () => clearInterval(id);
  }, []);
  return (
    <div className="absolute inset-0 flex flex-col items-center justify-center bg-[radial-gradient(ellipse_at_50%_42%,#14306b_0%,#0a1630_45%,#050a18_80%)]">
      <span aria-hidden className="relative flex h-40 w-40 items-center justify-center">
        <span className="absolute inset-0 animate-ping rounded-full bg-sky-400/10 [animation-duration:2.8s]" />
        <span className="eva-breathe absolute inset-6 rounded-full bg-[radial-gradient(circle,rgba(125,180,255,0.55),rgba(60,110,255,0.15)_60%,transparent_75%)] blur-md" />
        <span className="h-3 w-3 rounded-full bg-sky-200 shadow-[0_0_24px_8px_rgba(125,180,255,0.6)]" />
      </span>
      <p
        key={i}
        aria-live="polite"
        className="prep-line mt-10 px-8 text-center font-serif text-xl text-white/90"
      >
        {steps[i % steps.length]}
      </p>
    </div>
  );
}

function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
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
