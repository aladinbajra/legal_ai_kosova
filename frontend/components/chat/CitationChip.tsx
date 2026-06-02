"use client";

import { motion } from "framer-motion";
import { BookOpen } from "lucide-react";
import { cn } from "@/lib/utils";
import type { Citation } from "@/lib/types";

interface CitationChipProps {
  citation:  Citation;
  isActive?: boolean;
  onClick:   (citation: Citation) => void;
}

/**
 * Inline clickable chip rendered inside legal answer text.
 * Example: [Neni 72 · 03/L-212]
 *
 * When active (citation panel open for this citation), glows indigo.
 */
export function CitationChip({ citation, isActive, onClick }: CitationChipProps) {
  const label = [
    citation.article_number ? `Neni ${citation.article_number}` : null,
    citation.law_number ?? null,
  ]
    .filter(Boolean)
    .join(" · ") || citation.law_name;

  return (
    <motion.button
      whileHover={{ scale: 1.02 }}
      whileTap={{ scale: 0.97 }}
      onClick={() => onClick(citation)}
      className={cn(
        "inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-medium",
        "border transition-all duration-200 cursor-pointer",
        "leading-none align-baseline mx-0.5",
        isActive
          ? "bg-indigo-500/20 border-indigo-500/50 text-indigo-300 shadow-[0_0_12px_rgba(99,102,241,0.25)]"
          : "bg-indigo-500/8 border-indigo-500/20 text-indigo-400 hover:bg-indigo-500/15 hover:border-indigo-500/40 hover:text-indigo-300"
      )}
    >
      <BookOpen className="w-2.5 h-2.5" />
      {label}
    </motion.button>
  );
}
