import Link from "next/link";
import { messages } from "@/i18n";

const t = messages().offline;

export default function NotFound() {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
      <div className="wordmark text-4xl">EVA</div>
      <p className="font-semibold">{t.notFoundTitle}</p>
      <p className="max-w-xs text-sm text-muted">{t.notFoundBody}</p>
      <Link href="/" className="btn-primary rounded-xl px-6 py-2.5 text-sm font-semibold">
        {t.home}
      </Link>
    </main>
  );
}
