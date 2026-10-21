import { messages } from "@/i18n";
import { PhoneIcon } from "./icons";

const t = messages();

/** Kriz anında görünen, kapatılamayan yardım bandı (§11.6). Persona ne derse desin ürün
 * katmanı gerçek yardımı gösterir; numara ülkeye göre i18n'den gelir. Sohbet ve görüşme
 * ekranları kullanır. */
export function CrisisBanner({ className = "" }: { className?: string }) {
  return (
    <div
      role="alert"
      className={`flex items-center gap-3 border-b border-danger/30 bg-surface px-4 py-3 lg:px-6 ${className}`}
    >
      <span className="min-w-0 flex-1 text-sm leading-snug">
        <span className="block font-semibold">{t.crisis.title}</span>
        <span className="block text-muted">{t.crisis.body}</span>
      </span>
      <a
        href={`tel:${t.crisis.number}`}
        className="flex shrink-0 items-center gap-2 rounded-full bg-danger px-4 py-2 text-sm font-semibold text-white"
      >
        <PhoneIcon size={16} /> {t.crisis.call}
      </a>
    </div>
  );
}
