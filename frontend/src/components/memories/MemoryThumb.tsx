import type { Memory } from "@/lib/api/client";
import { HeartIcon } from "../icons";

// Her duyguya yumuşak bir renk geçişi; fotoğraf olmadığı için anıyı rengiyle tanırsın.
const TONES: Record<string, string> = {
  happy: "from-amber-300 to-orange-400",
  excited: "from-pink-400 to-orange-300",
  proud: "from-yellow-300 to-amber-500",
  grateful: "from-emerald-300 to-teal-500",
  calm: "from-sky-300 to-indigo-400",
  nostalgic: "from-orange-300 to-purple-500",
  sad: "from-slate-400 to-indigo-500",
  anxious: "from-violet-400 to-slate-500",
  angry: "from-rose-400 to-red-600",
};

export function MemoryThumb({
  memory,
  className = "h-14 w-14 rounded-xl",
}: {
  memory: Pick<Memory, "emotion">;
  className?: string;
}) {
  const tone = (memory.emotion && TONES[memory.emotion]) || "from-indigo-400 to-purple-500";
  return (
    <span
      className={`flex shrink-0 items-center justify-center bg-gradient-to-br text-white/90 ${tone} ${className}`}
    >
      <HeartIcon size={20} />
    </span>
  );
}
