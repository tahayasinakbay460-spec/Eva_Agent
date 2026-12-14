"use client";

import { Panel } from "@/components/admin/Panel";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";

const t = messages().panel;

export default function Page() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  if (state.user.role !== "admin") {
    return <p className="p-10 text-center text-muted">{t.notAdmin}</p>;
  }
  return <Panel myId={state.user.id} />;
}
