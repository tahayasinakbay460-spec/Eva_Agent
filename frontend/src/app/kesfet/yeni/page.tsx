"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { AppShell, PageHeader } from "@/components/AppShell";
import { AuthScreen } from "@/components/auth/AuthScreen";
import { SessionFallback } from "@/components/SessionFallback";
import { CharacterForm } from "@/components/characters/CharacterForm";
import { ErrorText } from "@/components/ui";
import { useSession } from "@/hooks/useSession";
import { messages } from "@/i18n";
import { getCharacter, type Character } from "@/lib/api/client";

const t = messages().characters;

export default function NewCharacterPage() {
  const { state, signedIn, retry } = useSession();
  if (state.status === "needs_onboarding") return <AuthScreen onSignedIn={signedIn} />;
  if (state.status !== "ready") return <SessionFallback state={state} retry={retry} />;
  return (
    <AppShell user={state.user}>
      <Suspense fallback={null}>
        <CharacterEditor isAdmin={state.user.role === "admin"} />
      </Suspense>
    </AppShell>
  );
}

/** ``?id=`` varsa o karakteri düzenler, yoksa yenisini oluşturur. */
function CharacterEditor({ isAdmin }: { isAdmin: boolean }) {
  const router = useRouter();
  const id = useSearchParams().get("id");
  const [initial, setInitial] = useState<Character | null>(null);
  // Hangi karakterin bilgisi yüklendi: sayfa açıkken ?id= değişirse (ör. "Oluştur"dan
  // "Düzenle"ye geçince) form boş açılmasın, o karakterin bilgisi gelene kadar beklesin.
  const [loadedFor, setLoadedFor] = useState<string | null>(null);
  const loaded = !id || loadedFor === id;
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    getCharacter(id)
      .then((c) => {
        if (cancelled) return;
        if (!c.can_edit) setError(t.loadError);
        else setInitial(c);
        setLoadedFor(id);
      })
      .catch(() => {
        if (!cancelled) setError(t.loadError);
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  return (
    <div className="flex-1 pb-6">
      <PageHeader title={id ? t.editTitle : t.newTitle} back="/kesfet" />
      <main className="mx-auto max-w-md px-4 py-5">
        {error && <ErrorText>{error}</ErrorText>}
        {loaded && !error && (
          <CharacterForm
            key={id ?? "new"}
            initial={id ? initial : null}
            canPublish={isAdmin}
            onSaved={(c) => router.push(`/chat?karakter=${c.id}`)}
          />
        )}
      </main>
    </div>
  );
}
