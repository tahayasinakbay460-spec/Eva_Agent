/**
 * EVA API'sini çağırmak için ince, tipli bir sarmalayıcı. Tipler `schema.d.ts`'ten gelir;
 * o dosya backend'in OpenAPI şemasından otomatik üretilir (`npm run gen-client`) - elle
 * asla düzenlenmez.
 *
 * Giriş passkey ile ya da e-posta + şifre + e-postaya gelen kodla yapılır (ADR 0002).
 * Oturum token'ları JavaScript'in okuyamadığı httpOnly çerezlerde durur (ADR 0012): bu dosya
 * token görmez ve saklamaz. Erişim token'ı 15 dakikada dolar; bir istek 401 alınca çerezdeki
 * yenileme token'ıyla bir kez yenilenir ve istek tekrarlanır.
 */

import { readSSE } from "../sse";
import { createPasskey, getPasskey } from "../webauthn";
import type { components } from "./schema";

type Schemas = components["schemas"];
export type User = Schemas["UserOut"];
export type Conversation = Schemas["ConversationOut"];
export type Message = Schemas["MessageOut"];
export type SSEDone = Schemas["SSEDone"];
export type SSEError = Schemas["SSEError"];
export type SSEMessageStart = Schemas["SSEMessageStart"];

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

let refreshing: Promise<boolean> | null = null;

/** Oturumu çerezdeki yenileme token'ıyla tazeler. Aynı anda gelen istekler tek yenilemeyi
 * paylaşır. Başka bir sekme az önce yenilediyse (409) çerezler zaten günceldir. */
function refreshSession(): Promise<boolean> {
  refreshing ??= (async () => {
    try {
      const res = await apiFetch("/auth/refresh", { method: "POST" });
      return res.ok || res.status === 409;
    } catch {
      return false;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

/** Bütün API çağrılarının geçtiği yer: çerezleri gönderir, CSRF başlığını ekler, süresi
 * dolmuş oturumu bir kez yenileyip isteği tekrarlar. */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const send = () => {
    const headers = new Headers(init.headers);
    // Çerezle kimlik doğrulanan isteklerde zorunlu başlık (CSRF koruması): başka bir site
    // bunu ekleyemez.
    headers.set("X-EVA-CSRF", "1");
    return fetch(`${API_URL}${path}`, { ...init, headers, credentials: "include" });
  };
  const res = await send();
  if (res.status !== 401 || path.startsWith("/auth/refresh")) return res;
  return (await refreshSession()) ? send() : res;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  const res = await apiFetch(path, { ...init, headers });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export type SignUpForm = Schemas["PasskeySignUpRequest"];
type PasskeyOptions = Schemas["PasskeyOptionsOut"];

async function finishPasskey(
  path: string,
  flow: PasskeyOptions,
  credential: Record<string, unknown>,
): Promise<User> {
  const body: Schemas["PasskeyVerifyRequest"] = { flow_id: flow.flow_id, credential };
  const out = await request<Schemas["TokenOut"]>(path, {
    method: "POST",
    body: JSON.stringify(body),
  });
  return out.user;
}

/** Hesap açar: cihaz bir passkey oluşturur, backend onu doğrular. */
export async function passkeySignUp(form: SignUpForm): Promise<User> {
  const flow = await request<PasskeyOptions>("/auth/passkey/register/options", {
    method: "POST",
    body: JSON.stringify(form),
  });
  const credential = await createPasskey(flow.options);
  return finishPasskey("/auth/passkey/register/verify", flow, credential);
}

/** Bu cihazda kayıtlı herhangi bir passkey ile giriş yapar (kullanıcı adı gerekmez). */
export async function passkeyLogin(): Promise<User> {
  const flow = await request<PasskeyOptions>("/auth/passkey/login/options", { method: "POST" });
  const credential = await getPasskey(flow.options);
  return finishPasskey("/auth/passkey/login/verify", flow, credential);
}

/*
 * E-posta + şifre: kod gönderen her adım bir "akış" (flow) döner; e-postaya gelen kod
 * girilince o akış tamamlanır.
 */

export type PasswordSignUpForm = Schemas["PasswordSignUpRequest"];
export type CodeFlow = Schemas["CodeFlowOut"];

const post = <T>(path: string, body: unknown) =>
  request<T>(path, { method: "POST", body: JSON.stringify(body) });

async function finishWithCode(path: string, flowId: string, code: string): Promise<User> {
  const out = await post<Schemas["TokenOut"]>(path, { flow_id: flowId, code });
  return out.user;
}

export const passwordSignUpStart = (form: PasswordSignUpForm) =>
  post<CodeFlow>("/auth/password/register", form);
export const passwordSignUpFinish = (flowId: string, code: string) =>
  finishWithCode("/auth/password/register/verify", flowId, code);

export const passwordLoginStart = (email: string, password: string) =>
  post<CodeFlow>("/auth/password/login", { email, password });
export const passwordLoginFinish = (flowId: string, code: string) =>
  finishWithCode("/auth/password/login/verify", flowId, code);

// --- Google ve misafir (ADR 0016) ---
export type AuthProviders = Schemas["AuthProvidersOut"];
export const authProviders = () => request<AuthProviders>("/auth/providers");

export async function googleSignIn(body: Schemas["GoogleSignInRequest"]): Promise<User> {
  return (await post<Schemas["TokenOut"]>("/auth/google", body)).user;
}

export async function guestSignIn(body: Schemas["GuestSignInRequest"]): Promise<User> {
  return (await post<Schemas["TokenOut"]>("/auth/guest", body)).user;
}

/** Bu cihazdaki oturumu kapatır; sunucuya ulaşılamasa bile token burada silinir. */
export async function logout(): Promise<void> {
  try {
    await post<void>("/auth/logout", {});
  } finally {
  }
}

export const passwordResetStart = (email: string, locale: PasswordSignUpForm["locale"]) =>
  post<CodeFlow>("/auth/password/reset", { email, locale });
export const passwordResetFinish = (flowId: string, code: string, newPassword: string) =>
  post<void>("/auth/password/reset/verify", {
    flow_id: flowId,
    code,
    new_password: newPassword,
  });

export const me = () => request<User>("/auth/me");
export const listConversations = () => request<Conversation[]>("/chat/conversations");
/** ``personaId`` boşsa EVA ile, doluysa o karakterle yeni sohbet. */
export const createConversation = (personaId?: string) =>
  request<Conversation>("/chat/conversations", {
    method: "POST",
    body: JSON.stringify(personaId ? { persona_id: personaId } : {}),
  });

export type Persona = Schemas["PersonaOut"];
export const listPersonas = () => request<Persona[]>("/personas");
export const listMessages = (conversationId: string) =>
  request<Message[]>(`/chat/conversations/${conversationId}/messages`);

export type ChatStreamEvent =
  | { type: "message_start"; data: SSEMessageStart }
  | { type: "crisis"; data: Schemas["SSECrisis"] }
  | { type: "delta"; text: string }
  | { type: "done"; data: SSEDone }
  | { type: "error"; data: SSEError };

export async function* sendMessage(
  conversationId: string,
  content: string,
  idempotencyKey: string,
  signal?: AbortSignal,
): AsyncGenerator<ChatStreamEvent> {
  const headers = new Headers({ "Content-Type": "application/json", Accept: "text/event-stream" });
  const res = await apiFetch(`/chat/conversations/${conversationId}/messages`, {
    method: "POST",
    headers,
    body: JSON.stringify({ content, idempotency_key: idempotencyKey }),
    signal,
  });
  if (!res.ok || !res.body) throw new ApiError(res.status, await res.text());

  for await (const ev of readSSE(res.body, signal)) {
    switch (ev.event) {
      case "message_start":
        yield { type: "message_start", data: JSON.parse(ev.data) as SSEMessageStart };
        break;
      case "crisis":
        yield { type: "crisis", data: JSON.parse(ev.data) as Schemas["SSECrisis"] };
        break;
      case "delta":
        yield { type: "delta", text: (JSON.parse(ev.data) as Schemas["SSEDelta"]).text };
        break;
      case "done":
        yield { type: "done", data: JSON.parse(ev.data) as SSEDone };
        break;
      case "error":
        yield { type: "error", data: JSON.parse(ev.data) as SSEError };
        break;
    }
  }
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/* Anılar ("EVA ne biliyor?" ekranı). */

export type Memory = Schemas["MemoryOut"];
export type MemoryCreate = Schemas["MemoryCreate"];
export type MemoryUpdate = Schemas["MemoryUpdate"];
export type MemoryKind = Memory["kind"];

export const listMemories = (kind?: MemoryKind) =>
  request<Memory[]>(`/memories${kind ? `?kind=${kind}` : ""}`);
export const addMemory = (body: MemoryCreate) => post<Memory>("/memories", body);
export const updateMemory = (id: string, body: MemoryUpdate) =>
  request<Memory>(`/memories/${id}`, { method: "PATCH", body: JSON.stringify(body) });
export const forgetMemory = (id: string) => request<void>(`/memories/${id}`, { method: "DELETE" });

/* Sesli / görüntülü görüşme (Faz 2). Ses bu API'den geçmez: tarayıcı LiveKit odasına bağlanır. */

export type Call = Schemas["CallOut"];
export type CallMode = Call["mode"];
export type LatencyReport = Schemas["LatencyReportOut"];

// Ses ve yüz, görüşmeden önce seçilir (/media/preferences); görüşme o anki seçimi kullanır.
export const startCall = (mode: CallMode = "voice", personaId?: string) =>
  post<Call>("/voice/calls", personaId ? { mode, persona_id: personaId } : { mode });
export const endCall = (callId: string) => post<void>(`/voice/calls/${callId}/end`, {});
// Görüşme ekranı açılınca GPU sunucusunu uyandırır (serverless soğuk açılışı gizlenir).
/** GPU'yu uyandırır; görüşmenin sesi klon sesse (kendi sesi, karakterin yüklü sesi) onu da ısıtır. */
export const warmupCall = (personaId?: string) =>
  post<void>(
    personaId ? `/voice/warmup?persona_id=${encodeURIComponent(personaId)}` : "/voice/warmup",
    {},
  );
// GPU hazır mı? Sorgu kapalı serverless GPU'yu da uyandırır.
export type GpuState = Schemas["GpuStatusOut"]["state"];
/** GPU durumu; ``personaId`` verilirse o görüşmenin klon sesi hazırlanırken de "starting" döner. */
export const gpuStatus = (personaId?: string) =>
  request<Schemas["GpuStatusOut"]>(
    personaId ? `/voice/gpu?persona_id=${encodeURIComponent(personaId)}` : "/voice/gpu",
  );
export const callStatus = (callId: string) =>
  request<Schemas["CallStatusOut"]>(`/voice/calls/${callId}`);
export const latencyReport = () => request<LatencyReport>("/voice/latency");

/*
 * EVA'nın sesi ve yüzü: hazır ses/yüz kataloğu ya da kullanıcının kendi onaylı sesi/fotoğrafı
 * ("own"). Ses ve yüz birbirinden bağımsız seçilir.
 */

export type MediaOptions = Schemas["MediaOptionsOut"];
export type MediaOption = Schemas["MediaOptionOut"];
export const OWN_MEDIA = "own";
// Karakterin kendi yüz görseli (ADR 0009).
export const PERSONA_MEDIA = "persona";

const personaQuery = (personaId?: string) =>
  personaId ? `?persona_id=${encodeURIComponent(personaId)}` : "";

export const mediaOptions = (personaId?: string) =>
  request<MediaOptions>(`/media/options${personaQuery(personaId)}`);
export const setMediaPreference = (
  choice: { voice: string | null; avatar: string | null },
  personaId?: string,
) =>
  request<MediaOptions>("/media/preferences", {
    method: "PUT",
    body: JSON.stringify({ ...choice, persona_id: personaId ?? null }),
  });

async function blobUrl(path: string, method: "GET" | "POST" = "GET"): Promise<string> {
  const headers = new Headers();
  const res = await apiFetch(path, { method, headers });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return URL.createObjectURL(await res.blob());
}

/* İlişki evresi (§5.2). */
export type Relationship = Schemas["RelationshipOut"];
export const getRelationship = (personaId: string) =>
  request<Relationship>(`/personas/${personaId}/relationship`);

/* Geçmiş sohbetler ve arama (§10). */
export type HistoryItem = Schemas["HistoryItemOut"];
export const chatHistory = (q?: string, personaId?: string) => {
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (personaId) params.set("persona_id", personaId);
  const qs = params.toString();
  return request<HistoryItem[]>(`/chat/history${qs ? `?${qs}` : ""}`);
};

/* Cihazlarım (§11.2): açık oturumlar ve uzaktan çıkış. */
export type SessionInfo = Schemas["SessionOut"];
export const listSessions = () => request<SessionInfo[]>("/auth/sessions");
export const revokeSession = (id: string) =>
  request<void>(`/auth/sessions/${id}`, { method: "DELETE" });
export const revokeOtherSessions = () => post<void>("/auth/sessions/revoke-others", {});

/* Hesap (§6.4): ikisi de adım-yukarı doğrulama ister. */

/** Kullanıcının verisi, indirilecek JSON dosyasının geçici adresi olarak. */
export const exportAccountUrl = () => blobUrl("/account/export");
/** Hesabı siler: oturum o an biter, kalan silme arka planda tamamlanır. */
export async function deleteAccount(): Promise<void> {
  await post<void>("/account/delete", { confirm: true });
}

/** Hazır bir sesi sabit bir cümleyle dinletir; çalınabilir bir adres döner. */
export const catalogVoicePreview = (key: string) =>
  blobUrl(`/media/voices/${encodeURIComponent(key)}/preview`, "POST");
/** Katalogdaki bir yüzün küçük resmi (yalnızca yerel görseli olanlarda). */
export const avatarImageUrl = (key: string) =>
  blobUrl(`/media/avatars/${encodeURIComponent(key)}/image`);

/* Karakter Stüdyosu (Faz 4, ADR 0009). */

export type Character = Schemas["CharacterOut"];
export type CharacterIn = Schemas["CharacterIn"];

export const listCharacters = (scope: "public" | "mine" = "public") =>
  request<Character[]>(`/characters?scope=${scope}`);
export const getCharacter = (id: string) =>
  request<Character>(`/characters/${encodeURIComponent(id)}`);
export const createCharacter = (body: CharacterIn) => post<Character>("/characters", body);
export const updateCharacter = (id: string, body: CharacterIn) =>
  request<Character>(`/characters/${encodeURIComponent(id)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
export const deleteCharacter = (id: string) =>
  request<void>(`/characters/${encodeURIComponent(id)}`, { method: "DELETE" });
export const removeCharacterFace = (id: string) =>
  request<Character>(`/characters/${encodeURIComponent(id)}/face`, { method: "DELETE" });
/** Karakterin yüz görselinin geçici adresi (kullanınca ``URL.revokeObjectURL``). */
export const characterFaceUrl = (id: string) =>
  blobUrl(`/characters/${encodeURIComponent(id)}/face`);

/** Yüz görselini ham gövde olarak yükler; kullanıcı hak / 18+ beyanını onaylamış olmalı. */
export async function uploadCharacterFace(id: string, file: Blob): Promise<Character> {
  const headers = new Headers({ "Content-Type": file.type || "application/octet-stream" });
  const res = await apiFetch(`/characters/${encodeURIComponent(id)}/face?rights_confirmed=true`, {
    method: "PUT",
    headers,
    body: file,
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return (await res.json()) as Character;
}

/** Karakterin sesini ham ses dosyasından oluşturur; kullanıcı hak / 18+ beyanını onaylamış olmalı. */
export async function uploadCharacterVoice(id: string, file: Blob): Promise<Character> {
  const headers = new Headers({ "Content-Type": file.type || "application/octet-stream" });
  const res = await apiFetch(`/characters/${encodeURIComponent(id)}/voice?rights_confirmed=true`, {
    method: "PUT",
    headers,
    body: file,
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return (await res.json()) as Character;
}
export const removeCharacterVoice = (id: string) =>
  request<Character>(`/characters/${encodeURIComponent(id)}/voice`, { method: "DELETE" });

/* Miras (Faz 5, ADR 0010): sahibin kişilik taslağı, yayın, anahtarlar; alıcının anahtar ekranı. */

export type LegacyPersona = Schemas["LegacyPersonaOut"];
export type LegacyDraft = Schemas["LegacyDraftIn"];
export type LegacyGrant = Schemas["LegacyGrantOut"];
export type LegacyGrantCreated = Schemas["LegacyGrantCreatedOut"];
export type SharedLegacy = Schemas["SharedLegacyOut"];
export type LegacyConsentText = Schemas["LegacyConsentTextOut"];

export const getLegacyPersona = () => request<LegacyPersona>("/legacy/persona");
export const synthesizeLegacy = () => post<LegacyPersona>("/legacy/persona/synthesize", {});
export const updateLegacyDraft = (body: LegacyDraft) =>
  request<LegacyPersona>("/legacy/persona", { method: "PUT", body: JSON.stringify(body) });
export const publishLegacy = () => post<Schemas["LegacyPublishOut"]>("/legacy/persona/publish", {});
export const legacyConsentText = () => request<LegacyConsentText>("/legacy/consent-text");
export const listLegacyGrants = () => request<LegacyGrant[]>("/legacy/grants");
export const createLegacyGrant = (recipientEmail: string, consentVersion: string) =>
  post<LegacyGrantCreated>("/legacy/grants", {
    recipient_email: recipientEmail,
    consent_accepted: true,
    consent_text_version: consentVersion,
  });
export const revokeLegacyGrant = (id: string) =>
  post<LegacyGrant>(`/legacy/grants/${encodeURIComponent(id)}/revoke`, {});
export const redeemLegacy = (key: string) =>
  post<Schemas["LegacyRedeemStartedOut"]>("/legacy/redeem", { key });
export const verifyLegacyRedeem = (flowId: string, code: string) =>
  post<Schemas["LegacyRedeemedOut"]>("/legacy/redeem/verify", { flow_id: flowId, code });
export const listSharedLegacies = () => request<SharedLegacy[]>("/legacy/shared");
export const archiveSharedLegacy = (accessId: string) =>
  post<SharedLegacy>(`/legacy/shared/${encodeURIComponent(accessId)}/archive`, {});
export const deleteSharedLegacy = (accessId: string) =>
  request<void>(`/legacy/shared/${encodeURIComponent(accessId)}`, { method: "DELETE" });
export const setMemoryLegacyScope = (id: string, scope: Memory["legacy_scope"]) =>
  updateMemory(id, { legacy_scope: scope });

/* Miras — vefat sonrası (ADR 0011). */

export type PosthumousSetup = Schemas["PosthumousSetupOut"];
export type HeirOf = Schemas["HeirOfOut"];
export type DeathReport = Schemas["DeathReportOut"];

export const getPosthumous = () => request<PosthumousSetup>("/legacy/posthumous");
export const configurePosthumous = (emails: string[], consentVersion: string) =>
  request<PosthumousSetup>("/legacy/posthumous", {
    method: "PUT",
    body: JSON.stringify({
      emails,
      consent_accepted: true,
      consent_text_version: consentVersion,
    }),
  });
export const turnOffPosthumous = () =>
  request<PosthumousSetup>("/legacy/posthumous", { method: "DELETE" });
export const listHeirOf = () => request<HeirOf[]>("/legacy/heir-of");

/** Vefat belgesini ham gövde olarak yükler (PDF ya da fotoğraf). */
export async function reportDeath(ownerId: string, file: Blob): Promise<void> {
  const headers = new Headers({ "Content-Type": file.type || "application/octet-stream" });
  const res = await apiFetch(`/legacy/heir-of/${encodeURIComponent(ownerId)}/report`, {
    method: "POST",
    headers,
    body: file,
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
}

export const startSharedDelete = (accessId: string) =>
  post<Schemas["DeleteStartedOut"]>(
    `/legacy/shared/${encodeURIComponent(accessId)}/delete/start`,
    {},
  );
export const verifySharedDelete = (accessId: string, flowId: string, code: string) =>
  post<void>(`/legacy/shared/${encodeURIComponent(accessId)}/delete/verify`, {
    flow_id: flowId,
    code,
  });

export const listDeathReports = () => request<DeathReport[]>("/admin/legacy/death-reports");
export const deathReportDocumentUrl = (id: string) =>
  blobUrl(`/admin/legacy/death-reports/${encodeURIComponent(id)}/document`);
export const decideDeathReport = (id: string, decision: "approve" | "reject") =>
  post<void>(`/admin/legacy/death-reports/${encodeURIComponent(id)}/${decision}`, {});

/** Backend hatasındaki kısa kod (ör. `{"detail": "step_up_required"}` -> "step_up_required"). */
export function errorCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null;
  try {
    const body = JSON.parse(err.message) as { detail?: unknown };
    return typeof body.detail === "string" ? body.detail : null;
  } catch {
    return null;
  }
}

/*
 * Adım-yukarı doğrulama (§11.2): hassas işlemden önce kimliği yeniden doğrula. Başarılı olunca
 * bu oturum 10 dakika boyunca hassas işlem yapabilir.
 */

export type StepUpStatus = Schemas["StepUpStatusOut"];

export const stepUpStatus = () => request<StepUpStatus>("/auth/step-up");

export async function stepUpWithPasskey(): Promise<StepUpStatus> {
  const flow = await post<PasskeyOptions>("/auth/step-up/passkey/options", {});
  const credential = await getPasskey(flow.options);
  return post<StepUpStatus>("/auth/step-up/passkey/verify", {
    flow_id: flow.flow_id,
    credential,
  });
}

export const stepUpPasswordStart = (password: string) =>
  post<CodeFlow>("/auth/step-up/password", { password });
export const stepUpPasswordFinish = (flowId: string, code: string) =>
  post<StepUpStatus>("/auth/step-up/password/verify", { flow_id: flowId, code });

/* Rızalı ses / yüz kaydı (Faz 3). */

export type Enrollment = Schemas["EnrollmentOut"];
export type EnrollmentKind = Enrollment["kind"];
export type EnrollmentFile = Schemas["EnrollmentFileOut"];
export type ConsentText = Schemas["ConsentTextOut"];
export type FileRole = EnrollmentFile["role"];

export const consentText = (kind: EnrollmentKind) =>
  request<ConsentText>(`/biometrics/consent-text?kind=${kind}`);
export const listEnrollments = () => request<Enrollment[]>("/biometrics/enrollments");
export const getEnrollment = (id: string) => request<Enrollment>(`/biometrics/enrollments/${id}`);
export const startEnrollment = (kind: EnrollmentKind, version: string) =>
  post<Enrollment>("/biometrics/enrollments", {
    kind,
    consent_text_version: version,
    consent_accepted: true,
  });
export const submitEnrollment = (id: string) =>
  post<Enrollment>(`/biometrics/enrollments/${id}/submit`, {});
export const revokeEnrollment = (id: string) =>
  post<Enrollment>(`/biometrics/enrollments/${id}/revoke`, {});
export const deleteEnrollmentFile = (id: string, fileId: string) =>
  request<void>(`/biometrics/enrollments/${id}/files/${fileId}`, { method: "DELETE" });

/** Kaydedilen dosyayı ham gövde olarak yükler (tür, dosyanın kendisinden doğrulanır). */
export async function uploadEnrollmentFile(
  id: string,
  role: FileRole,
  blob: Blob,
  durationS?: number,
): Promise<EnrollmentFile> {
  const headers = new Headers({ "Content-Type": blob.type || "application/octet-stream" });
  // Fotoğrafın süresi yok; yalnızca ses/video kayıtlarında gönderilir.
  const params = new URLSearchParams({ role });
  if (durationS !== undefined) {
    params.set("duration_s", String(Math.max(1, Math.round(durationS))));
  }
  const res = await apiFetch(`/biometrics/enrollments/${id}/files?${params}`, {
    method: "POST",
    headers,
    body: blob,
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return (await res.json()) as EnrollmentFile;
}

export const previewSentences = () => request<string[]>("/biometrics/voice/preview-sentences");

/** Kendi klon sesinle sabit bir cümle; çalınabilir bir adres döner (indirme düğmesi yok). */
export async function voicePreview(sentence: number): Promise<string> {
  const headers = new Headers({ "Content-Type": "application/json" });
  const res = await apiFetch(`/biometrics/voice/preview`, {
    method: "POST",
    headers,
    body: JSON.stringify({ sentence }),
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return URL.createObjectURL(await res.blob());
}

/* Yönetici: kayıtların elle incelenmesi. */

export type AdminEnrollment = Schemas["AdminEnrollmentOut"];
export type RejectReason = Schemas["RejectRequest"]["reason"];

export const pendingReviews = () => request<AdminEnrollment[]>("/admin/biometrics/pending");
export const approveEnrollment = (id: string) =>
  post<AdminEnrollment>(`/admin/biometrics/enrollments/${id}/approve`, {
    adult: true,
    same_person: true,
    code_matches: true,
    consent_is_clear: true,
  });
export const rejectEnrollment = (id: string, reason: RejectReason) =>
  post<AdminEnrollment>(`/admin/biometrics/enrollments/${id}/reject`, { reason });

/** İnceleme için bir dosyayı açar (her açılış denetim kaydına yazılır). */
export async function reviewFileUrl(id: string, fileId: string): Promise<string> {
  const headers = new Headers();
  const res = await apiFetch(`/admin/biometrics/enrollments/${id}/files/${fileId}`, {
    headers,
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return URL.createObjectURL(await res.blob());
}

/* Planlar, bakiye ve satın alma (ADR 0013). Plan/paket yalnızca ödeme sağlayıcısının imzalı
 * olayıyla açılır; buradaki çağrılar ödeme sayfasını açar ve sonucu sorar. */
export type BillingCatalog = Schemas["CatalogOut"];
export type BillingPlan = Schemas["PlanOut"];
export type BillingPack = Schemas["PackOut"];
export type BillingSummary = Schemas["BillingSummaryOut"];
export type Payment = Schemas["PaymentOut"];
export type Currency = Schemas["CheckoutCreate"]["currency"];

export const getBillingCatalog = () => request<BillingCatalog>("/billing/plans");
export const getBillingSummary = () => request<BillingSummary>("/billing/me");
export const startCheckout = (body: Schemas["CheckoutCreate"]) =>
  request<Schemas["CheckoutOut"]>("/billing/checkout", {
    method: "POST",
    body: JSON.stringify(body),
  });
export const getPayment = (id: string) => request<Payment>(`/billing/payments/${id}`);
export const cancelSubscription = () =>
  request<void>("/billing/subscription/cancel", { method: "POST" });
/** Yalnızca geliştirmede: sahte ödeme sayfasındaki "Öde" düğmesi. */
export const mockPay = (paymentId: string) =>
  request<void>("/billing/mock/pay", {
    method: "POST",
    body: JSON.stringify({ payment_id: paymentId }),
  });

/* Duyurular ve yönetim paneli (admin.<alan adı>). */

export type Announcement = Schemas["AnnouncementOut"];
export type AnnouncementIn = Schemas["AnnouncementIn"];
export type PanelUser = Schemas["PanelUserOut"];
export type PanelConversation = Schemas["PanelConversationOut"];
export type PanelMessage = Schemas["PanelMessageOut"];

export const activeAnnouncements = () => request<Schemas["AnnouncementsOut"]>("/announcements");

const PANEL = "/admin/panel";
export const panel = {
  overview: () => request<Schemas["OverviewOut"]>(`${PANEL}/overview`),
  characters: () => request<Character[]>(`${PANEL}/characters`),
  users: (q: string, offset: number) =>
    request<PanelUser[]>(`${PANEL}/users?offset=${offset}&q=${encodeURIComponent(q)}`),
  calls: (offset: number) => request<Schemas["PanelCallOut"][]>(`${PANEL}/calls?offset=${offset}`),
  conversations: (offset: number, userId?: string) =>
    request<PanelConversation[]>(
      `${PANEL}/conversations?offset=${offset}${userId ? `&user_id=${userId}` : ""}`,
    ),
  messages: (id: string) => request<PanelMessage[]>(`${PANEL}/conversations/${id}/messages`),
  announcements: () => request<Announcement[]>(`${PANEL}/announcements`),
  createAnnouncement: (body: AnnouncementIn) => post<Announcement>(`${PANEL}/announcements`, body),
  updateAnnouncement: (id: string, body: AnnouncementIn) =>
    request<Announcement>(`${PANEL}/announcements/${id}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteAnnouncement: (id: string) =>
    request<void>(`${PANEL}/announcements/${id}`, { method: "DELETE" }),
};
