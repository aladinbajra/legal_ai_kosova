"use client";

import { useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { ArrowUp, Loader2, Square } from "lucide-react";
import { cn } from "@/lib/utils";

interface QueryInputProps {
  onSubmit:    (query: string) => void;
  onCancel:    () => void;
  isStreaming: boolean;
  disabled?:   boolean;
}

const MAX_CHARS = 2000;
const PLACEHOLDER_TEXTS = [
  "Cilat janë të drejtat e punëtorit pas ndërprerjes së kontratës?",
  "What does Kosovo law say about commercial contracts?",
  "Cilat janë penalitetet për evazion fiskal sipas Kodit Penal?",
  "Kush ka të drejtë të trashëgojë pronën sipas ligjit familjar?",
];

export function QueryInput({
  onSubmit,
  onCancel,
  isStreaming,
  disabled,
}: QueryInputProps) {
  const [value,          setValue]   = useState("");
  const [isFocused,      setFocused] = useState(false);
  const [placeholderIdx, setPlaceholderIdx] = useState(0);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // Rotate placeholder text every 4s
  useEffect(() => {
    const timer = setInterval(() => {
      setPlaceholderIdx((i) => (i + 1) % PLACEHOLDER_TEXTS.length);
    }, 4000);
    return () => clearInterval(timer);
  }, []);

  // Auto-resize textarea
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 200) + "px";
  }, [value]);

  // Focus on mount
  useEffect(() => {
    if (!isStreaming) textareaRef.current?.focus();
  }, [isStreaming]);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      handleSubmit();
    }
    if (e.key === "Escape" && isStreaming) {
      onCancel();
    }
  };

  const handleSubmit = () => {
    const q = value.trim();
    if (!q || isStreaming || disabled) return;
    onSubmit(q);
    setValue("");
    // Reset textarea height
    if (textareaRef.current) textareaRef.current.style.height = "auto";
  };

  const charsLeft    = MAX_CHARS - value.length;
  const nearLimit    = charsLeft < 200;
  const canSubmit    = value.trim().length >= 5 && !isStreaming && !disabled;

  return (
    <div className="relative w-full">
      {/* Outer glow ring on focus */}
      <div className={cn(
        "relative rounded-2xl transition-all duration-300",
        isFocused
          ? "shadow-[0_0_0_1px_rgba(99,102,241,0.5),0_0_20px_rgba(99,102,241,0.12)]"
          : "shadow-[0_0_0_1px_rgba(39,39,42,0.8)]"
      )}>
        <div className={cn(
          "flex flex-col rounded-2xl overflow-hidden",
          "bg-[#111113] border border-zinc-800/80",
          isFocused && "border-indigo-500/40"
        )}>
          {/* Textarea */}
          <textarea
            ref={textareaRef}
            value={value}
            onChange={(e) => setValue(e.target.value.slice(0, MAX_CHARS))}
            onKeyDown={handleKeyDown}
            onFocus={() => setFocused(true)}
            onBlur={() => setFocused(false)}
            disabled={isStreaming || disabled}
            rows={1}
            className={cn(
              "w-full px-5 pt-4 pb-2 resize-none bg-transparent",
              "text-sm text-zinc-100 placeholder-zinc-600",
              "focus:outline-none leading-relaxed",
              "disabled:opacity-50 disabled:cursor-not-allowed"
            )}
            placeholder={PLACEHOLDER_TEXTS[placeholderIdx]}
          />

          {/* Bottom toolbar */}
          <div className="flex items-center justify-between px-4 pb-3 pt-1">
            {/* Left: char counter + shortcut */}
            <div className="flex items-center gap-3">
              <AnimatePresence>
                {nearLimit && (
                  <motion.span
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    className={cn(
                      "text-xs tabular-nums",
                      charsLeft < 50 ? "text-red-400" : "text-amber-400"
                    )}
                  >
                    {charsLeft} left
                  </motion.span>
                )}
              </AnimatePresence>

              <span className="text-xs text-zinc-700 hidden sm:block">
                <kbd className="px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-500 font-mono text-[10px] border border-zinc-700">
                  ⌘
                </kbd>
                {" + "}
                <kbd className="px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-500 font-mono text-[10px] border border-zinc-700">
                  ↵
                </kbd>
                <span className="ml-1.5 text-zinc-700">to send</span>
              </span>
            </div>

            {/* Right: action button */}
            <div className="flex items-center gap-2">
              {/* Cancel button (visible during streaming) */}
              <AnimatePresence>
                {isStreaming && (
                  <motion.button
                    initial={{ opacity: 0, scale: 0.8 }}
                    animate={{ opacity: 1, scale: 1 }}
                    exit={{ opacity: 0, scale: 0.8 }}
                    onClick={onCancel}
                    className={cn(
                      "flex items-center gap-1.5 px-3 py-1.5 rounded-xl",
                      "text-xs text-zinc-400 bg-zinc-800 border border-zinc-700",
                      "hover:text-zinc-200 hover:border-zinc-600 transition-colors"
                    )}
                  >
                    <Square className="w-3 h-3" />
                    Stop
                  </motion.button>
                )}
              </AnimatePresence>

              {/* Submit button */}
              <motion.button
                whileTap={{ scale: 0.93 }}
                onClick={handleSubmit}
                disabled={!canSubmit}
                className={cn(
                  "flex items-center justify-center w-9 h-9 rounded-xl transition-all duration-200",
                  canSubmit
                    ? "bg-indigo-600 hover:bg-indigo-500 text-white shadow-[0_0_12px_rgba(99,102,241,0.35)]"
                    : "bg-zinc-800 text-zinc-600 cursor-not-allowed",
                )}
              >
                {isStreaming ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <ArrowUp className="w-4 h-4" />
                )}
              </motion.button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
