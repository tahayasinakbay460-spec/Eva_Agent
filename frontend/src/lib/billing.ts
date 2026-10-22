/* Plan ekranlarının ortak biçimlendiricileri (ADR 0013). */

import { messages } from "@/i18n";
import type { Currency } from "./api/client";

const t = messages().billing;
const names: Record<string, string> = t.planNames;

/** Kuruş/sent -> "199,00 ₺" / "$9.99". */
export function formatPrice(amountMinor: number, currency: Currency): string {
  return new Intl.NumberFormat(currency === "TRY" ? "tr-TR" : "en-US", {
    style: "currency",
    currency,
  }).format(amountMinor / 100);
}

export function planName(key: string): string {
  return names[key] ?? key.charAt(0).toUpperCase() + key.slice(1);
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("tr-TR", { day: "numeric", month: "long" });
}

/** Saniye -> tam dakika (aşağı yuvarlanır: kalan dakikayı fazla göstermeyelim). */
export const minutes = (seconds: number) => Math.floor(seconds / 60);
