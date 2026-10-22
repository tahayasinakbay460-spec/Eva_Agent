"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { CheckIcon } from "@/components/icons";
import { SessionFallback } from "@/components/SessionFallback";
import { ErrorText, Heading } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import {
  ApiError,
  cancelSubscription,
  getBillingCatalog,
  getBillingSummary,
  getPayment,
  startCheckout,
  type BillingCatalog,
  type BillingPack,
  type BillingPlan,
  type BillingSummary,
  type Currency,
} from "@/lib/api/client";
import { formatDate, formatPrice, minutes, planName } from "@/lib/billing";

const t = messages().billing;

export default function Page() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <Suspense fallback={null}>
        <Plans />
      </Suspense>
    </AppShell>
  );
}

function Plans() {
  const params = useSearchParams();
  const [catalog, setCatalog] = useState<BillingCatalog | null>(null);
  const [summary, setSummary] = useState<BillingSummary | null>(null);
  const [currency, setCurrency] = useState<Currency>("TRY");
  const [error, setError] = useState<string | null>(null);
  const [paid, setPaid] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => Promise.all([getBillingCatalog(), getBillingSummary()]), []);
  const reload = useCallback(async () => {
    try {
      const [c, s] = await load();
      setCatalog(c);
      setSummary(s);
    } catch {
      setError(t.loadFailed);
    }
  }, [load]);

  useEffect(() => {
    let cancelled = false;
    load()
      .then(([c, s]) => {
        if (cancelled) return;
        setCatalog(c);
        setSummary(s);
      })
      .catch(() => {
        if (!cancelled) setError(t.loadFailed);
      });
    return () => {
      cancelled = true;
    };
  }, [load]);

  // Ödeme sağlayıcısından dönüş: sonucu sağlayıcının olayı belirler, biz yalnızca soruyoruz.
  const result = params.get("odeme");
  const ref = params.get("ref");
  useEffect(() => {
    if (result !== "tamam" || !ref) return;
    let cancelled = false;
    void (async () => {
      for (let i = 0; i < 10 && !cancelled; i++) {
        const payment = await getPayment(ref).catch(() => null);
        if (payment?.status === "paid") {
          if (cancelled) return;
          setPaid(true);
          await reload();
          return;
        }
        await new Promise((r) => setTimeout(r, 1500));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [result, ref, reload]);

  const notice =
    result === "iptal"
      ? { kind: "info", text: t.checkoutCanceled }
      : result === "tamam"
        ? paid
          ? { kind: "ok", text: t.paid }
          : { kind: "info", text: t.processing }
        : null;

  async function buy(kind: "plan" | "pack", key: string) {
    setBusy(`${kind}:${key}`);
    setError(null);
    try {
      const { url } = await startCheckout({ item_kind: kind, item_key: key, currency });
      window.location.assign(url);
    } catch (err) {
      setError(err instanceof ApiError && err.status === 409 ? t.alreadySubscribed : t.failed);
      setBusy(null);
    }
  }

  const currencies = catalog
    ? (["TRY", "USD"] as const).filter((c) =>
        [...catalog.plans, ...catalog.packs].some((item) => item.prices[c] !== undefined),
      )
    : [];

  return (
    <main className="flex-1 space-y-6 px-4 pb-8 pt-6 lg:px-6">
      <Heading title={t.title} body={t.subtitle} />

      {notice && (
        <p
          role="status"
          className={`card p-4 text-sm ${notice.kind === "ok" ? "text-accent" : "text-muted"}`}
        >
          {notice.text}
        </p>
      )}
      {error && <ErrorText>{error}</ErrorText>}

      {summary && <CurrentPlan summary={summary} onChanged={reload} />}

      {catalog && (
        <>
          {currencies.length > 1 && (
            <div
              role="radiogroup"
              aria-label={t.currencyLabel}
              className="inline-flex rounded-full border border-border p-1 text-sm"
            >
              {currencies.map((c) => (
                <button
                  key={c}
                  type="button"
                  role="radio"
                  aria-checked={currency === c}
                  onClick={() => setCurrency(c)}
                  className={`rounded-full px-4 py-1.5 ${
                    currency === c ? "bg-surface-strong font-semibold" : "text-muted"
                  }`}
                >
                  {c === "TRY" ? "₺ TL" : "$ USD"}
                </button>
              ))}
            </div>
          )}

          <section className="grid gap-3 md:grid-cols-3">
            {catalog.plans.map((plan) => (
              <PlanCard
                key={plan.key}
                plan={plan}
                currency={currency}
                current={summary?.plan_key === plan.key}
                subscribed={summary?.status != null}
                busy={busy === `plan:${plan.key}`}
                onBuy={() => void buy("plan", plan.key)}
              />
            ))}
          </section>

          {catalog.packs.length > 0 && (
            <section>
              <h2 className="font-serif text-xl font-semibold">{t.packsTitle}</h2>
              <p className="mb-3 text-sm text-muted">{t.packsBody}</p>
              <div className="card divide-y divide-border overflow-hidden">
                {catalog.packs.map((pack) => (
                  <PackRow
                    key={pack.key}
                    pack={pack}
                    currency={currency}
                    busy={busy === `pack:${pack.key}`}
                    onBuy={() => void buy("pack", pack.key)}
                  />
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </main>
  );
}

function CurrentPlan({
  summary,
  onChanged,
}: {
  summary: BillingSummary;
  onChanged: () => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function cancel() {
    if (!confirming) {
      setConfirming(true);
      return;
    }
    try {
      await cancelSubscription();
      await onChanged();
    } catch {
      setError(t.failed);
    } finally {
      setConfirming(false);
    }
  }

  const period =
    summary.status === "active" ? t.renews : summary.status === "canceled" ? t.endsOn : t.resets;

  return (
    <section className="card space-y-4 p-5">
      <div className="flex items-baseline justify-between gap-3">
        <p className="font-serif text-xl font-semibold">{planName(summary.plan_key)}</p>
        <p className="text-xs text-muted">
          {period.replace("{date}", formatDate(summary.period_end))}
        </p>
      </div>
      {summary.unlimited && <p className="text-sm text-accent">{t.unlimited}</p>}

      <Meter label={t.video} balance={summary.video} unlimited={summary.unlimited} />
      <Meter label={t.voice} balance={summary.voice} unlimited={summary.unlimited} />
      <div className="flex justify-between text-sm">
        <span>{t.messages}</span>
        <span className="text-muted">
          {summary.unlimited || summary.chat_messages_per_day == null
            ? t.unlimitedShort
            : `${summary.messages_today} / ${summary.chat_messages_per_day}`}
        </span>
      </div>

      {summary.packs.length > 0 && (
        <div className="space-y-1 border-t border-border pt-3 text-sm">
          <p className="font-semibold">{t.myPacks}</p>
          {summary.packs.map((pack, i) => (
            <p key={i} className="text-muted">
              {pack.kind === "video" ? t.video : t.voice}
              {" · "}
              {t.packLeft
                .replace("{left}", String(minutes(pack.remaining_s)))
                .replace("{date}", formatDate(pack.expires_at))}
            </p>
          ))}
        </div>
      )}

      {summary.status === "active" && (
        <button
          type="button"
          onClick={() => void cancel()}
          className="text-sm text-danger underline-offset-4 hover:underline"
        >
          {confirming ? t.cancelConfirm : t.cancel}
        </button>
      )}
      {error && <ErrorText>{error}</ErrorText>}
    </section>
  );
}

function Meter({
  label,
  balance,
  unlimited,
}: {
  label: string;
  balance: BillingSummary["video"];
  unlimited: boolean;
}) {
  const total = balance.allowance_s;
  const left = Math.max(0, total - balance.plan_used_s);
  const pct = total > 0 ? Math.round((left / total) * 100) : 0;
  return (
    <div className="space-y-1 text-sm">
      <div className="flex justify-between">
        <span>{label}</span>
        <span className="text-muted">
          {unlimited
            ? t.unlimitedShort
            : t.minutesLeft
                .replace("{left}", String(minutes(left)))
                .replace("{total}", String(minutes(total)))}
        </span>
      </div>
      {!unlimited && (
        <div
          className="h-2 overflow-hidden rounded-full bg-surface-strong"
          role="progressbar"
          aria-label={label}
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="btn-primary h-full rounded-full" style={{ width: `${pct}%` }} />
        </div>
      )}
      {!unlimited && balance.packs_remaining_s > 0 && (
        <p className="text-xs text-muted">
          {t.packExtra.replace("{minutes}", String(minutes(balance.packs_remaining_s)))}
        </p>
      )}
    </div>
  );
}

function PlanCard({
  plan,
  currency,
  current,
  subscribed,
  busy,
  onBuy,
}: {
  plan: BillingPlan;
  currency: Currency;
  current: boolean;
  subscribed: boolean;
  busy: boolean;
  onBuy: () => void;
}) {
  const price = plan.prices[currency];
  const features = [
    plan.video_minutes > 0
      ? t.features.video.replace("{n}", String(plan.video_minutes))
      : t.features.noVideo,
    t.features.voice.replace("{n}", String(plan.voice_minutes)),
    plan.chat_messages_per_day == null
      ? t.features.chatUnlimited
      : t.features.chat.replace("{n}", String(plan.chat_messages_per_day)),
  ];
  return (
    <div className={`card flex flex-col gap-4 p-5 ${current ? "ring-2 ring-accent" : ""}`}>
      <div>
        <p className="font-serif text-xl font-semibold">{planName(plan.key)}</p>
        <p className="mt-1 text-2xl font-semibold">
          {formatPrice(price ?? 0, currency)}
          {price !== undefined && <span className="text-sm text-muted"> {t.perMonth}</span>}
        </p>
      </div>
      <ul className="flex-1 space-y-2 text-sm">
        {features.map((f) => (
          <li key={f} className="flex items-start gap-2">
            <CheckIcon size={16} className="mt-0.5 shrink-0 text-accent" />
            {f}
          </li>
        ))}
      </ul>
      {current ? (
        <p className="text-center text-sm font-semibold text-muted">{t.currentBadge}</p>
      ) : (
        price !== undefined && (
          <button
            type="button"
            disabled={busy || subscribed}
            onClick={onBuy}
            className="btn-primary rounded-xl py-2.5 font-semibold disabled:opacity-50"
          >
            {t.choose}
          </button>
        )
      )}
    </div>
  );
}

function PackRow({
  pack,
  currency,
  busy,
  onBuy,
}: {
  pack: BillingPack;
  currency: Currency;
  busy: boolean;
  onBuy: () => void;
}) {
  const price = pack.prices[currency];
  if (price === undefined) return null;
  return (
    <div className="flex items-center gap-3 p-4">
      <span className="min-w-0 flex-1">
        <span className="block font-semibold">
          {t.packTitle
            .replace("{minutes}", String(pack.minutes))
            .replace("{kind}", t.packKinds[pack.kind])}
        </span>
        <span className="block text-xs text-muted">
          {t.validDays.replace("{days}", String(pack.valid_days))}
        </span>
      </span>
      <button
        type="button"
        disabled={busy}
        onClick={onBuy}
        className="rounded-full border border-border px-4 py-1.5 text-sm font-semibold disabled:opacity-50"
      >
        {formatPrice(price, currency)} · {t.buy}
      </button>
    </div>
  );
}
