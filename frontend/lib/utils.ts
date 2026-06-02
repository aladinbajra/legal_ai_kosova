import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatElapsed(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

export function truncate(text: string, max: number): string {
  if (text.length <= max) return text;
  return text.slice(0, max - 1) + "…";
}

/** Extract citation chips from answer text.
 * Matches patterns like: [Neni 72, Law Y] or [Neni 72 · 03/L-212]
 */
export function extractCitationPatterns(text: string): string[] {
  const re = /\[Neni\s+\d+[^[\]]{0,80}\]/gi;
  return Array.from(new Set(text.match(re) ?? []));
}

/** Split text on [Neni X, ...] citation patterns for rendering. */
export function splitTextWithCitations(
  text: string
): Array<{ type: "text" | "citation"; content: string }> {
  // Create the regex fresh inside the function — a global regex reused across
  // calls has a stateful lastIndex that causes alternating hits and misses.
  const splitter = /(\[Neni\s+\d+[^[\]]{0,80}\])/gi;
  const tester   = /\[Neni\s+\d+/i;    // stateless — no g flag
  const parts    = text.split(splitter);

  return parts.map((part) => ({
    type:    tester.test(part) ? "citation" : "text",
    content: part,
  }));
}

export function confidenceColor(level: string | null | undefined): string {
  switch (level) {
    case "high":   return "text-emerald-400";
    case "medium": return "text-amber-400";
    case "low":    return "text-red-400";
    default:       return "text-zinc-500";
  }
}

export function confidenceBg(level: string | null | undefined): string {
  switch (level) {
    case "high":   return "bg-emerald-400/10 border-emerald-400/20";
    case "medium": return "bg-amber-400/10 border-amber-400/20";
    case "low":    return "bg-red-400/10 border-red-400/20";
    default:       return "bg-zinc-400/10 border-zinc-400/20";
  }
}
