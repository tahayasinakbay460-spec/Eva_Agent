"use client";

/**
 * Sahte ödeme sağlayıcısının ödeme sayfası (yalnızca geliştirme, ADR 0013). Gerçek sağlayıcı
 * gelince kullanıcı onun sayfasına gider; bu sayfa hiç açılmaz. "Öde" düğmesi sunucuda imzalı
 * bir sağlayıcı olayı ürettirir; plan ya da paket o olayla açılır, bu sayfayla değil.
 */

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { CardIcon } from "@/components/icons";
import { SessionFallback } from "@/components/SessionFallback";
import { ErrorText, PrimaryButton, SecondaryButton } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { getPayment, mockPay, type Payment } from "@/lib/api/client";
import { formatPrice, planName } from "@/lib/billing";

const t = messages().billing;

export default function Page() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <Suspense fallback={null}>
        <MockCheckout />
      </Suspense>
    </AppShell>
  );
}

function MockCheckout() {
  const router = useRouter();
  const ref = useSearchParams().get("ref");
  const [payment, setPayment] = useState<Payment | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!ref) return;
    let cancelled = false;
    getPayment(ref)
      .then((p) => {
        if (!cancelled) setPayment(p);
      })
      .catch(() => {
        if (!cancelled) setError(t.mock.notFound);
      });
    return () => {
      cancelled = true;
    };
  }, [ref]);

  async function pay() {
    if (!payment) return;
    setBusy(true);
    try {
      await mockPay(payment.id);
      router.replace(`/planlar?odeme=tamam&ref=${payment.id}`);
    } catch {
      setError(t.failed);
      setBusy(false);
    }
  }

  const title =
    payment?.item_kind === "plan" ? `EVA ${planName(payment.item_key)}` : (payment?.item_key ?? "");

  return (
    <main className="mx-auto w-full max-w-md flex-1 space-y-5 px-4 pb-8 pt-10">
      <div className="flex items-center gap-3">
        <span className="rounded-full bg-surface-strong p-3 text-accent">
          <CardIcon size={24} />
        </span>
        <h1 className="font-serif text-2xl font-semibold">{t.mock.title}</h1>
      </div>
      <p className="text-sm text-muted">{t.mock.body}</p>

      {!ref && <ErrorText>{t.mock.notFound}</ErrorText>}
      {payment && (
        <section className="card space-y-3 p-5 text-sm">
          <div className="flex justify-between">
            <span className="text-muted">{t.mock.item}</span>
            <span className="font-semibold">{title}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted">{t.mock.amount}</span>
            <span className="font-semibold">
              {formatPrice(payment.amount_minor, payment.currency)}{" "}
              <span className="font-normal text-muted">
                ({payment.item_kind === "plan" ? t.mock.monthly : t.mock.once})
              </span>
            </span>
          </div>
        </section>
      )}
      {payment && payment.status !== "pending" && <p className="text-sm">{t.mock.done}</p>}
      {error && <ErrorText>{error}</ErrorText>}

      {payment?.status === "pending" && (
        <PrimaryButton disabled={busy} onClick={() => void pay()}>
          {t.mock.pay}
        </PrimaryButton>
      )}
      <SecondaryButton onClick={() => router.replace("/planlar?odeme=iptal")}>
        {t.mock.back}
      </SecondaryButton>
    </main>
  );
}
