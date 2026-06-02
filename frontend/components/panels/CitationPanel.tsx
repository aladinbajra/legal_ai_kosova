"use client";

import { motion, AnimatePresence } from "framer-motion";
import {
  BookOpen,
  ExternalLink,
  FileText,
  Hash,
  Scale,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type { Citation } from "@/lib/types";

interface CitationPanelProps {
  citation: Citation | null;
  isOpen:   boolean;
  onClose:  () => void;
}

function ScoreBar({ score }: { score: number }) {
  const pct = Math.round(score * 100);
  const color =
    pct >= 75 ? "bg-emerald-500"
    : pct >= 50 ? "bg-indigo-500"
    : "bg-amber-500";

  return (
    <div>
      <div className="flex justify-between items-center mb-2">
        <span className="text-xs text-zinc-500">Relevance Score</span>
        <span className={cn(
          "text-sm font-semibold tabular-nums",
          pct >= 75 ? "text-emerald-400" : pct >= 50 ? "text-indigo-400" : "text-amber-400"
        )}>
          {pct}%
        </span>
      </div>
      <div className="w-full h-1.5 rounded-full bg-zinc-800 overflow-hidden">
        <motion.div
          initial={{ width: 0 }}
          animate={{ width: `${pct}%` }}
          transition={{ duration: 0.6, ease: "easeOut", delay: 0.15 }}
          className={cn("h-full rounded-full", color)}
        />
      </div>
    </div>
  );
}

function MetaRow({
  icon: Icon,
  label,
  value,
}: {
  icon: React.ElementType;
  label: string;
  value: string | null | undefined;
}) {
  if (!value) return null;
  return (
    <div className="flex items-start gap-3">
      <Icon className="w-3.5 h-3.5 text-zinc-600 flex-shrink-0 mt-0.5" />
      <div className="min-w-0">
        <p className="text-xs text-zinc-600 mb-0.5">{label}</p>
        <p className="text-sm text-zinc-300 break-words">{value}</p>
      </div>
    </div>
  );
}

export function CitationPanel({ citation, isOpen, onClose }: CitationPanelProps) {
  return (
    <AnimatePresence>
      {isOpen && citation && (
        <>
          {/* Backdrop (mobile) */}
          <motion.div
            key="backdrop"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-black/40 backdrop-blur-sm z-40 lg:hidden"
          />

          {/* Panel */}
          <motion.aside
            key="panel"
            initial={{ x: "100%", opacity: 0 }}
            animate={{ x: 0,      opacity: 1 }}
            exit={{ x: "100%",    opacity: 0 }}
            transition={{ type: "spring", stiffness: 380, damping: 38 }}
            className={cn(
              "fixed right-0 top-0 bottom-0 w-full sm:w-[400px] z-50",
              "flex flex-col",
              "bg-[#111113] border-l border-zinc-800",
              "shadow-[-20px_0_60px_rgba(0,0,0,0.6)]"
            )}
          >
            {/* Header */}
            <div className="flex items-start justify-between px-6 pt-6 pb-4 border-b border-zinc-800/80">
              <div className="flex items-center gap-2.5">
                <div className={cn(
                  "w-8 h-8 rounded-xl flex items-center justify-center",
                  "bg-indigo-500/10 border border-indigo-500/20"
                )}>
                  <Scale className="w-4 h-4 text-indigo-400" />
                </div>
                <div>
                  <p className="text-xs text-zinc-500 uppercase tracking-widest mb-0.5">
                    Legal Citation
                  </p>
                  <h2 className="text-base font-semibold text-zinc-100 leading-tight">
                    {citation.article_number
                      ? `Neni ${citation.article_number}`
                      : citation.law_name}
                  </h2>
                </div>
              </div>
              <button
                onClick={onClose}
                className={cn(
                  "flex items-center justify-center w-8 h-8 rounded-lg mt-0.5",
                  "text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800",
                  "transition-colors"
                )}
                aria-label="Close citation panel"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Body */}
            <div className="flex-1 overflow-y-auto px-6 py-5 space-y-5">
              {/* Article title */}
              {citation.article_title && (
                <motion.div
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.05 }}
                >
                  <p className="text-lg font-medium text-zinc-100 leading-snug">
                    {citation.article_title}
                  </p>
                </motion.div>
              )}

              {/* Metadata rows */}
              <motion.div
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.08 }}
                className="space-y-3.5 p-4 rounded-xl bg-zinc-900/60 border border-zinc-800/80"
              >
                <MetaRow icon={BookOpen} label="Law"         value={citation.law_name} />
                <MetaRow icon={Hash}     label="Law Number"  value={citation.law_number} />
                <MetaRow icon={FileText} label="Chapter"     value={citation.chapter} />
                <MetaRow icon={FileText} label="Enacted"     value={citation.date_enacted} />
                <MetaRow icon={FileText} label="GZK Reference" value={citation.gazette_ref} />
              </motion.div>

              {/* Amendment status */}
              <motion.div
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.1 }}
              >
                <span className={cn(
                  "inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium",
                  citation.amendment_status === "current"
                    ? "bg-emerald-500/10 border border-emerald-500/20 text-emerald-400"
                    : citation.amendment_status === "amended"
                    ? "bg-amber-500/10 border border-amber-500/20 text-amber-400"
                    : "bg-red-500/10 border border-red-500/20 text-red-400"
                )}>
                  <span className="w-1.5 h-1.5 rounded-full bg-current" />
                  {citation.amendment_status === "current"  ? "Currently in Force"
                  : citation.amendment_status === "amended" ? "Amended"
                  : "Repealed"}
                </span>
              </motion.div>

              {/* Relevance score */}
              {citation.relevance_score !== undefined && (
                <motion.div
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.12 }}
                  className="p-4 rounded-xl bg-zinc-900/60 border border-zinc-800/80"
                >
                  <ScoreBar score={citation.relevance_score} />
                </motion.div>
              )}

              {/* Text excerpt */}
              {citation.text_excerpt && (
                <motion.div
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.14 }}
                  className="p-4 rounded-xl bg-indigo-500/5 border border-indigo-500/15"
                >
                  <p className="text-xs text-zinc-500 mb-2.5 uppercase tracking-wider">
                    Source Excerpt
                  </p>
                  <blockquote className="text-sm text-zinc-300 leading-relaxed italic border-l-2 border-indigo-500/40 pl-3">
                    &ldquo;{citation.text_excerpt}&rdquo;
                  </blockquote>
                </motion.div>
              )}
            </div>

            {/* Footer */}
            {citation.source_url && (
              <div className="px-6 py-4 border-t border-zinc-800/80">
                <a
                  href={citation.source_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={cn(
                    "flex items-center justify-center gap-2 w-full px-4 py-2.5 rounded-xl",
                    "text-sm font-medium text-indigo-400",
                    "bg-indigo-500/8 border border-indigo-500/20",
                    "hover:bg-indigo-500/15 hover:border-indigo-500/35",
                    "transition-all duration-200"
                  )}
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                  View in Official Gazette
                </a>
              </div>
            )}
          </motion.aside>
        </>
      )}
    </AnimatePresence>
  );
}
