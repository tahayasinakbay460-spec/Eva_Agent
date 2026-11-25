import { messages } from "@/i18n";
import { ApiError } from "@/lib/api/client";
import { PasskeyError } from "@/lib/webauthn";

const t = messages();

/** Hatanın nerede olduğu, genel bir 400 hatasının kullanıcıya hangi mesajla gösterileceğini belirler. */
export type ErrorContext = "passkey" | "credentials" | "code" | "form" | "google" | "guest";

export function errorText(err: unknown, context: ErrorContext): string {
  const e = t.auth.errors;
  if (err instanceof PasskeyError) return e[err.reason];
  if (!(err instanceof ApiError)) return e.network;
  if (err.status === 429) return context === "guest" ? e.guestTooMany : e.tooMany;
  if (err.message.includes("declarations_required")) return e.declarationsRequired;
  if (err.message.includes("email_in_use")) return e.emailInUse;
  if (err.status === 422) {
    return err.message.includes("Weak password") ? e.weakPassword : e.invalidEmail;
  }
  if (err.status === 400) {
    if (context === "credentials") return e.wrongCredentials;
    if (context === "code") return e.wrongCode;
  }
  return e.failed;
}
