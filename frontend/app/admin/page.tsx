"use client";

import { useState } from "react";
import { motion } from "framer-motion";
import { ArrowLeft, Key, Scale, Settings } from "lucide-react";
import Link from "next/link";
import { cn } from "@/lib/utils";
import { useApiKey } from "@/hooks/useApiKey";
import { HealthGrid }     from "@/components/admin/HealthGrid";
import { SyncController } from "@/components/admin/SyncController";
import { IngestionTable } from "@/components/admin/IngestionTable";

// ── API key setup modal (reused from main chat, inlined here) ──────────────────

function ApiKeyBar({ apiKey, onClear }: { apiKey: string | null; onClear: () => void }) {
  return (
    <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-zinc-900/60 border border-zinc-800 text-xs">
      <Key className="w-3 h-3 text-zinc-600" />
      {apiKey ? (
        <>
          <span className="text-zinc-500 font-mono">
            {apiKey.slice(0, 8)}•••{apiKey.slice(-4)}
          </span>
          <button
            onClick={onClear}
            className="ml-1 text-zinc-700 hover:text-red-400 transition-colors"
          >
            Clear
          </button>
        </>
      ) : (
        <span className="text-red-400">No API key — requests will fail</span>
      )}
    </div>
  );
}

// ── Section wrapper ────────────────────────────────────────────────────────────

function Section({ children, delay = 0 }: { children: React.ReactNode; delay?: number }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3, delay }}
    >
      {children}
    </motion.div>
  );
}

// ── Page ──────────────────────────────────────────────────────────────────────

export default function AdminPage() {
  const { apiKey, isSet, clearKey } = useApiKey();
  const [showKeyInput, setShowKeyInput] = useState(!isSet);
  const [keyDraft,     setKeyDraft]     = useState("");
  const { setApiKey } = useApiKey();

  const handleSaveKey = () => {
    if (keyDraft.trim()) {
      setApiKey(keyDraft.trim());
      setShowKeyInput(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#09090b] text-zinc-100">
      {/* Header */}
      <header className={cn(
        "sticky top-0 z-20 flex items-center justify-between",
        "px-6 py-4 border-b border-zinc-800/80",
        "bg-[#09090b]/90 backdrop-blur-xl"
      )}>
        <div className="flex items-center gap-4">
          <Link
            href="/"
            className="flex items-center gap-1.5 text-sm text-zinc-500 hover:text-zinc-200 transition-colors"
          >
            <ArrowLeft className="w-4 h-4" />
            Chat
          </Link>

          <div className="w-px h-4 bg-zinc-800" />

          <div className="flex items-center gap-2">
            <Scale className="w-4 h-4 text-indigo-400" />
            <span className="text-sm font-semibold text-zinc-100">Operations</span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <ApiKeyBar
            apiKey={apiKey}
            onClear={() => { clearKey(); setShowKeyInput(true); }}
          />
          <button
            onClick={() => setShowKeyInput(true)}
            className="flex items-center justify-center w-7 h-7 rounded-lg text-zinc-600 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
          >
            <Settings className="w-3.5 h-3.5" />
          </button>
        </div>
      </header>

      {/* API key setup inline */}
      {showKeyInput && (
        <motion.div
          initial={{ height: 0, opacity: 0 }}
          animate={{ height: "auto", opacity: 1 }}
          className="px-6 py-4 bg-indigo-500/4 border-b border-indigo-500/20"
        >
          <div className="max-w-2xl mx-auto flex items-center gap-3">
            <Key className="w-4 h-4 text-indigo-400 flex-shrink-0" />
            <input
              type="password"
              value={keyDraft}
              onChange={(e) => setKeyDraft(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleSaveKey()}
              placeholder="Enter X-API-Key…"
              className={cn(
                "flex-1 px-3 py-1.5 rounded-lg text-sm",
                "bg-zinc-900 border border-zinc-700 text-zinc-100",
                "placeholder-zinc-600 focus:outline-none focus:border-indigo-500/50",
                "transition-colors"
              )}
              autoFocus
            />
            <button
              onClick={handleSaveKey}
              disabled={!keyDraft.trim()}
              className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm disabled:opacity-40 transition-colors"
            >
              Save
            </button>
            <button
              onClick={() => setShowKeyInput(false)}
              className="text-zinc-600 hover:text-zinc-300 text-sm transition-colors"
            >
              Cancel
            </button>
          </div>
        </motion.div>
      )}

      {/* Content */}
      <main className="max-w-6xl mx-auto px-6 py-8 space-y-10">
        <Section delay={0}>
          <HealthGrid />
        </Section>

        <div className="w-full h-px bg-zinc-800/60" />

        <Section delay={0.08}>
          <SyncController />
        </Section>

        <div className="w-full h-px bg-zinc-800/60" />

        <Section delay={0.16}>
          <IngestionTable />
        </Section>

        {/* Footer */}
        <motion.p
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ delay: 0.4 }}
          className="text-center text-xs text-zinc-700 pb-4"
        >
          Kosovo Legal AI · Operations Dashboard · Data reloads automatically
        </motion.p>
      </main>
    </div>
  );
}
