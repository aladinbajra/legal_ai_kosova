"use client";

/**
 * StreamingChatConsole — the primary interface for Kosovo Legal AI.
 *
 * LAYOUT
 * ──────
 *  ┌─ Header ──────────────────────────────────────────────────────┐
 *  │  ⚖ Kosovo Legal AI      [session] [settings] [admin]         │
 *  ├─ Chat Area (scrollable) ──────────────────────────────────────┤
 *  │                                                               │
 *  │  [User message bubble]                                        │
 *  │                                                               │
 *  │  [Assistant bubble]                                           │
 *  │    Agent Timeline (during streaming)                          │
 *  │    Final answer with citation chips                           │
 *  │                                                               │
 *  ├─ Input Area (fixed) ──────────────────────────────────────────┤
 *  │  [ Query textarea                          [Submit ⌘↵] ]     │
 *  │  10 queries remaining · GPT-4o · Kosovo Law Corpus            │
 *  └───────────────────────────────────────────────────────────────┘
 *
 *  [Citation Panel slides in from right when a citation is clicked]
 *
 * SSE FLOW
 * ────────
 *  useLegalStream → submit() → fetch POST /backend/api/v1/query/stream
 *    ↓ SSE events arrive
 *    ↓ useLegalStream updates messages[], timeline[], currentAgent
 *    ↓ StreamingChatConsole re-renders
 *    ↓ AgentTimeline animates steps
 *    ↓ MessageBubble shows final answer with CitationChip elements
 *    ↓ CitationPanel slides in on chip click
 */

import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  ExternalLink,
  Key,
  RotateCcw,
  Scale,
  Settings,
  Sparkles,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useLegalStream } from "@/hooks/useLegalStream";
import { useApiKey }      from "@/hooks/useApiKey";
import { useCitationPanel } from "@/hooks/useCitationPanel";
import { MessageBubble }   from "./MessageBubble";
import { QueryInput }      from "./QueryInput";
import { CitationPanel }   from "@/components/panels/CitationPanel";
import type { Citation }   from "@/lib/types";

// ── API key setup modal ───────────────────────────────────────────────────────

function ApiKeyModal({
  onSave,
}: {
  onSave: (key: string) => void;
}) {
  const [draft, setDraft] = useState("");

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm">
      <motion.div
        initial={{ opacity: 0, scale: 0.95, y: 8 }}
        animate={{ opacity: 1, scale: 1,    y: 0 }}
        className={cn(
          "w-full max-w-md mx-4 rounded-2xl p-6",
          "bg-[#111113] border border-zinc-800 shadow-2xl"
        )}
      >
        <div className="flex items-center gap-3 mb-5">
          <div className="w-9 h-9 rounded-xl flex items-center justify-center bg-indigo-500/10 border border-indigo-500/20">
            <Key className="w-4 h-4 text-indigo-400" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-zinc-100">API Key Required</h2>
            <p className="text-xs text-zinc-500">Stored in session only — cleared on tab close</p>
          </div>
        </div>

        <input
          type="password"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && draft.trim() && onSave(draft.trim())}
          placeholder="sk-legal-ai-xxxxxxxxxxxxxxxx"
          className={cn(
            "w-full px-4 py-3 rounded-xl text-sm",
            "bg-zinc-900 border border-zinc-800 text-zinc-100",
            "placeholder-zinc-600 focus:outline-none",
            "focus:border-indigo-500/50 focus:shadow-[0_0_0_3px_rgba(99,102,241,0.1)]",
            "transition-all"
          )}
          autoFocus
        />

        <button
          onClick={() => draft.trim() && onSave(draft.trim())}
          disabled={!draft.trim()}
          className={cn(
            "mt-4 w-full py-2.5 rounded-xl text-sm font-medium transition-all",
            draft.trim()
              ? "bg-indigo-600 hover:bg-indigo-500 text-white"
              : "bg-zinc-800 text-zinc-600 cursor-not-allowed"
          )}
        >
          Continue
        </button>
      </motion.div>
    </div>
  );
}

// ── Empty state ────────────────────────────────────────────────────────────────

function EmptyState({ onQuerySelect }: { onQuerySelect: (q: string) => unknown }) {
  const EXAMPLES = [
    "Cilat janë të drejtat e punëtorit pas ndërprerjes së kontratës?",
    "What are the penalties for tax evasion under Kosovo criminal law?",
    "Kush mund të trashëgojë pronën sipas ligjit familjar kosovar?",
    "Cilat janë kërkesat për regjistrim të biznesit në Kosovë?",
  ];

  return (
    <div className="flex flex-col items-center justify-center h-full py-16 px-4">
      {/* Logo mark */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.5 }}
        className="mb-8"
      >
        <div className={cn(
          "w-16 h-16 rounded-2xl flex items-center justify-center",
          "bg-gradient-to-br from-indigo-600/30 to-indigo-400/10",
          "border border-indigo-500/20 shadow-[0_0_30px_rgba(99,102,241,0.15)]"
        )}>
          <Scale className="w-8 h-8 text-indigo-400" />
        </div>
      </motion.div>

      <motion.div
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ delay: 0.1 }}
        className="text-center mb-10"
      >
        <h1 className="text-2xl font-semibold text-zinc-100 mb-2">
          Kosovo Legal AI
        </h1>
        <p className="text-sm text-zinc-500 max-w-xs leading-relaxed">
          Multi-agent legal research over the complete Kosovo Official Gazette corpus.
          Ask in Albanian, Serbian, or English.
        </p>
      </motion.div>

      {/* Example queries */}
      <motion.div
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ delay: 0.2 }}
        className="w-full max-w-xl grid grid-cols-1 sm:grid-cols-2 gap-2"
      >
        {EXAMPLES.map((ex, i) => (
          <button
            key={i}
            onClick={() => onQuerySelect(ex)}
            className={cn(
              "text-left px-4 py-3 rounded-xl text-sm",
              "text-zinc-400 bg-zinc-900/60 border border-zinc-800",
              "hover:text-zinc-200 hover:border-indigo-500/30 hover:bg-zinc-900",
              "transition-all duration-200 leading-snug"
            )}
          >
            <Sparkles className="w-3.5 h-3.5 text-indigo-500/60 inline mr-1.5 -mt-0.5" />
            {ex}
          </button>
        ))}
      </motion.div>

      {/* Corpus stats */}
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ delay: 0.35 }}
        className="mt-10 flex items-center gap-6 text-xs text-zinc-600"
      >
        <span>1,040 laws indexed</span>
        <span className="w-px h-3 bg-zinc-800" />
        <span>2002 – 2026</span>
        <span className="w-px h-3 bg-zinc-800" />
        <span>GPT-4o · Qdrant hybrid search</span>
      </motion.div>
    </div>
  );
}

// ── Header ─────────────────────────────────────────────────────────────────────

function Header({
  onReset,
  onSettings,
  messageCount,
}: {
  onReset:      () => void;
  onSettings:   () => void;
  messageCount: number;
}) {
  return (
    <header className="flex items-center justify-between px-5 py-3.5 border-b border-zinc-800/80 flex-shrink-0">
      <div className="flex items-center gap-2.5">
        <Scale className="w-4.5 h-4.5 text-indigo-400" />
        <span className="text-sm font-semibold text-zinc-100">Kosovo Legal AI</span>
        {messageCount > 0 && (
          <span className="px-1.5 py-0.5 rounded-md bg-zinc-800 text-xs text-zinc-500 tabular-nums">
            {Math.floor(messageCount / 2)} q
          </span>
        )}
      </div>

      <div className="flex items-center gap-1.5">
        {messageCount > 0 && (
          <button
            onClick={onReset}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
          >
            <RotateCcw className="w-3 h-3" />
            New chat
          </button>
        )}
        <button
          onClick={onSettings}
          className="flex items-center justify-center w-7 h-7 rounded-lg text-zinc-600 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
          aria-label="Settings"
        >
          <Settings className="w-3.5 h-3.5" />
        </button>
        <a
          href="/admin"
          className="flex items-center justify-center w-7 h-7 rounded-lg text-zinc-600 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
          aria-label="Admin dashboard"
        >
          <ExternalLink className="w-3.5 h-3.5" />
        </a>
      </div>
    </header>
  );
}

// ── Footer status bar ──────────────────────────────────────────────────────────

function StatusBar({
  isStreaming,
  error,
}: {
  isStreaming: boolean;
  error: string | null;
}) {
  return (
    <div className="px-5 pb-3 pt-2 flex items-center justify-between flex-shrink-0">
      <div className="flex items-center gap-1.5 text-xs text-zinc-600">
        <span className={cn(
          "w-1.5 h-1.5 rounded-full",
          isStreaming ? "bg-indigo-500 animate-pulse-dot" : "bg-emerald-500/60"
        )} />
        {isStreaming ? "Processing…" : "Ready"}
      </div>

      <AnimatePresence>
        {error && (
          <motion.div
            initial={{ opacity: 0, x: 8 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0 }}
            className="flex items-center gap-1.5 text-xs text-red-400"
          >
            <AlertTriangle className="w-3 h-3" />
            {error.length > 60 ? error.slice(0, 57) + "…" : error}
          </motion.div>
        )}
      </AnimatePresence>

      <div className="text-xs text-zinc-700">
        GPT-4o · 1,040 laws
      </div>
    </div>
  );
}

// ── Main exported component ───────────────────────────────────────────────────

export function StreamingChatConsole() {
  const { isSet, setApiKey } = useApiKey();
  const [showApiModal, setShowApiModal] = useState(false);

  const {
    submit,
    cancel,
    reset,
    messages,
    timeline,
    currentAgent,
    error,
    isStreaming,
  } = useLegalStream();

  const citationPanel = useCitationPanel();
  const chatEndRef    = useRef<HTMLDivElement>(null);

  // Show API key modal if key is not set
  useEffect(() => {
    if (!isSet) setShowApiModal(true);
  }, [isSet]);

  // Auto-scroll to bottom as new content arrives
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, timeline]);

  const handleCitationClick = (citation: Citation) => {
    citationPanel.toggle(citation);
  };

  return (
    <>
      {/* API key setup modal */}
      {showApiModal && (
        <ApiKeyModal
          onSave={(key) => {
            setApiKey(key);
            setShowApiModal(false);
          }}
        />
      )}

      {/* Citation slide-in panel */}
      <CitationPanel
        citation={citationPanel.activeCitation}
        isOpen={citationPanel.isOpen}
        onClose={citationPanel.close}
      />

      {/* Main console shell */}
      <div className={cn(
        "flex flex-col h-screen max-h-screen",
        "bg-[var(--bg-base)] overflow-hidden",
        // Shrink main content when citation panel is open on desktop
        citationPanel.isOpen ? "lg:pr-[400px]" : ""
      )}>
        {/* Header */}
        <Header
          onReset={reset}
          onSettings={() => setShowApiModal(true)}
          messageCount={messages.length}
        />

        {/* Chat area */}
        <div className="flex-1 overflow-y-auto px-4 sm:px-8 lg:px-16 pt-6">
          <div className="max-w-3xl mx-auto">
            {messages.length === 0 ? (
              <EmptyState onQuerySelect={submit} />
            ) : (
              <>
                <AnimatePresence initial={false}>
                  {messages.map((msg) => {
                    // The assistant's last message gets the live timeline
                    const isLastAssistant =
                      msg.role === "assistant" &&
                      msg.id === messages.filter((m) => m.role === "assistant").at(-1)?.id;

                    return (
                      <MessageBubble
                        key={msg.id}
                        message={msg}
                        timeline={isLastAssistant ? timeline : undefined}
                        currentAgent={isLastAssistant ? currentAgent : undefined}
                        activeCitationId={citationPanel.activeCitation?.id}
                        onCitationClick={handleCitationClick}
                      />
                    );
                  })}
                </AnimatePresence>

                {/* Invisible anchor for auto-scroll */}
                <div ref={chatEndRef} className="h-4" />
              </>
            )}
          </div>
        </div>

        {/* Input area */}
        <div className="flex-shrink-0 border-t border-zinc-800/60 bg-gradient-to-b from-transparent to-[var(--bg-base)]">
          <div className="max-w-3xl mx-auto px-4 sm:px-8 lg:px-16 pt-4 pb-2">
            <QueryInput
              onSubmit={submit}
              onCancel={cancel}
              isStreaming={isStreaming}
              disabled={!isSet}
            />
          </div>
          <StatusBar isStreaming={isStreaming} error={error} />
        </div>
      </div>
    </>
  );
}
