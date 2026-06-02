"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  AlertCircle,
  CheckCircle2,
  ChevronRight,
  Clock,
  Loader2,
  RefreshCw,
  Zap,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { api, ApiError } from "@/lib/api";
import type { SyncRun } from "@/lib/types";

// ── Progress bar ───────────────────────────────────────────────────────────────

function ProgressBar({
  value,
  max,
  color = "bg-indigo-500",
}: {
  value: number;
  max:   number;
  color?: string;
}) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  return (
    <div className="w-full h-1.5 rounded-full bg-zinc-800 overflow-hidden">
      <motion.div
        initial={{ width: 0 }}
        animate={{ width: `${pct}%` }}
        transition={{ duration: 0.4, ease: "easeOut" }}
        className={cn("h-full rounded-full", color)}
      />
    </div>
  );
}

// ── Stat pill ──────────────────────────────────────────────────────────────────

function StatPill({
  label,
  value,
  color = "text-zinc-300",
}: {
  label: string;
  value: number;
  color?: string;
}) {
  return (
    <div className="flex flex-col items-center px-4 py-2.5 rounded-xl bg-zinc-900/60 border border-zinc-800/80 min-w-[80px]">
      <span className={cn("text-xl font-bold tabular-nums", color)}>{value}</span>
      <span className="text-xs text-zinc-600 mt-0.5">{label}</span>
    </div>
  );
}

// ── Elapsed timer ──────────────────────────────────────────────────────────────

function ElapsedTimer({ startedAt }: { startedAt: string }) {
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    const start = new Date(startedAt).getTime();
    const tick  = () => setElapsed(Math.floor((Date.now() - start) / 1000));
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [startedAt]);

  const mins = Math.floor(elapsed / 60);
  const secs = elapsed % 60;
  return (
    <span className="tabular-nums text-zinc-500 text-xs">
      {mins > 0 ? `${mins}m ` : ""}{secs}s elapsed
    </span>
  );
}

// ── Run status display ─────────────────────────────────────────────────────────

function RunStatus({ run }: { run: SyncRun }) {
  const total     = run.total_discovered;
  const processed = run.already_processed + run.successfully_ingested + run.failed;
  const progress  = total > 0 ? processed : 0;

  const isRunning   = run.status === "started";
  const isCompleted = run.status === "completed";
  const isFailed    = run.status === "failed";

  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      className={cn(
        "p-5 rounded-xl border",
        isRunning   ? "border-indigo-500/20 bg-indigo-500/4"
        : isCompleted ? "border-emerald-500/20 bg-emerald-500/4"
        :               "border-red-500/20 bg-red-500/4"
      )}
    >
      {/* Status header */}
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-2.5">
          {isRunning && (
            <Loader2 className="w-4 h-4 text-indigo-400 animate-spin" />
          )}
          {isCompleted && (
            <CheckCircle2 className="w-4 h-4 text-emerald-400" />
          )}
          {isFailed && (
            <AlertCircle className="w-4 h-4 text-red-400" />
          )}
          <span className="text-sm font-semibold text-zinc-100">
            {isRunning ? "Ingestion Running" : isCompleted ? "Ingestion Complete" : "Ingestion Failed"}
          </span>
        </div>

        <div className="flex items-center gap-2">
          {isRunning && <ElapsedTimer startedAt={run.started_at} />}
          {run.completed_at && (
            <span className="text-xs text-zinc-600">
              {new Date(run.completed_at).toLocaleTimeString()}
            </span>
          )}
        </div>
      </div>

      {/* Progress bar */}
      {total > 0 && (
        <div className="mb-4">
          <div className="flex justify-between text-xs text-zinc-500 mb-1.5">
            <span>
              {processed.toLocaleString()} / {total.toLocaleString()} documents
            </span>
            <span>{total > 0 ? Math.round((processed / total) * 100) : 0}%</span>
          </div>
          <ProgressBar
            value={progress}
            max={total}
            color={isRunning ? "bg-indigo-500" : isCompleted ? "bg-emerald-500" : "bg-red-500"}
          />
        </div>
      )}

      {/* Stat grid */}
      <div className="flex flex-wrap gap-2">
        <StatPill label="Discovered" value={run.total_discovered} />
        <StatPill label="Skipped"    value={run.already_processed} color="text-zinc-400" />
        <StatPill label="Ingested"   value={run.successfully_ingested} color="text-emerald-400" />
        <StatPill label="Failed"     value={run.failed} color={run.failed > 0 ? "text-red-400" : "text-zinc-400"} />
      </div>

      {/* Errors */}
      {run.errors.length > 0 && (
        <div className="mt-4 space-y-1">
          <p className="text-xs text-red-400 font-medium">Errors:</p>
          {run.errors.slice(0, 3).map((err, i) => (
            <p key={i} className="text-xs text-zinc-500 font-mono truncate">
              {err}
            </p>
          ))}
          {run.errors.length > 3 && (
            <p className="text-xs text-zinc-600">
              + {run.errors.length - 3} more errors
            </p>
          )}
        </div>
      )}
    </motion.div>
  );
}

// ── Main component ─────────────────────────────────────────────────────────────

export function SyncController() {
  const [sinceDate,      setSinceDate]      = useState("");
  const [forceReprocess, setForceReprocess] = useState(false);
  const [triggering,     setTriggering]     = useState(false);
  const [currentRun,     setCurrentRun]     = useState<SyncRun | null>(null);
  const [error,          setError]          = useState<string | null>(null);

  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const pollStatus = useCallback(async (runId: string) => {
    try {
      const run = await api.getSyncStatus(runId);
      setCurrentRun(run);
      if (run.status !== "started") {
        stopPolling();
      }
    } catch {
      stopPolling();
    }
  }, [stopPolling]);

  const handleTrigger = useCallback(async () => {
    setTriggering(true);
    setError(null);
    stopPolling();

    try {
      const run = await api.triggerSync({
        since_date:      sinceDate || undefined,
        force_reprocess: forceReprocess,
      });
      setCurrentRun(run);

      // Poll every 2 seconds until complete
      pollRef.current = setInterval(() => {
        pollStatus(run.run_id);
      }, 2_000);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to trigger sync");
    } finally {
      setTriggering(false);
    }
  }, [sinceDate, forceReprocess, pollStatus, stopPolling]);

  // Cleanup on unmount
  useEffect(() => () => stopPolling(), [stopPolling]);

  const isRunning = currentRun?.status === "started";

  return (
    <section>
      <div className="flex items-center gap-2 mb-4">
        <Zap className="w-4 h-4 text-indigo-400" />
        <h2 className="text-sm font-semibold text-zinc-200 uppercase tracking-widest">
          Synchronization
        </h2>
      </div>

      <div className={cn(
        "p-5 rounded-xl border",
        "bg-zinc-900/40 border-zinc-800/80"
      )}>
        {/* Controls */}
        <div className="flex flex-col sm:flex-row gap-3 mb-4">
          {/* Since date */}
          <div className="flex-1">
            <label className="block text-xs text-zinc-500 mb-1.5">
              <Clock className="w-3 h-3 inline mr-1" />
              Since Date (optional)
            </label>
            <input
              type="date"
              value={sinceDate}
              onChange={(e) => setSinceDate(e.target.value)}
              disabled={isRunning || triggering}
              className={cn(
                "w-full px-3 py-2 rounded-lg text-sm",
                "bg-zinc-900 border border-zinc-700 text-zinc-300",
                "focus:outline-none focus:border-indigo-500/50",
                "disabled:opacity-40 disabled:cursor-not-allowed",
                "transition-colors [color-scheme:dark]"
              )}
            />
          </div>

          {/* Force reprocess toggle */}
          <div className="flex items-end">
            <label className={cn(
              "flex items-center gap-2.5 px-4 py-2 rounded-lg cursor-pointer",
              "border text-sm transition-colors select-none",
              forceReprocess
                ? "bg-amber-500/10 border-amber-500/30 text-amber-400"
                : "bg-zinc-900 border-zinc-700 text-zinc-500 hover:border-zinc-600"
            )}>
              <input
                type="checkbox"
                checked={forceReprocess}
                onChange={(e) => setForceReprocess(e.target.checked)}
                disabled={isRunning || triggering}
                className="w-3.5 h-3.5 accent-amber-500"
              />
              Force reprocess
            </label>
          </div>

          {/* Trigger button */}
          <div className="flex items-end">
            <motion.button
              whileTap={{ scale: 0.96 }}
              onClick={handleTrigger}
              disabled={isRunning || triggering}
              className={cn(
                "flex items-center gap-2 px-5 py-2 rounded-lg text-sm font-medium",
                "transition-all duration-200 whitespace-nowrap",
                isRunning || triggering
                  ? "bg-zinc-800 text-zinc-500 cursor-not-allowed"
                  : "bg-indigo-600 hover:bg-indigo-500 text-white shadow-[0_0_12px_rgba(99,102,241,0.3)]"
              )}
            >
              {triggering ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <RefreshCw className="w-3.5 h-3.5" />
              )}
              {isRunning ? "Running…" : "Run Sync"}
              {!isRunning && !triggering && (
                <ChevronRight className="w-3.5 h-3.5" />
              )}
            </motion.button>
          </div>
        </div>

        {/* Force reprocess warning */}
        <AnimatePresence>
          {forceReprocess && (
            <motion.p
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              className="text-xs text-amber-400/80 mb-4 flex items-center gap-1.5"
            >
              <AlertCircle className="w-3 h-3 flex-shrink-0" />
              Force reprocess will re-embed all documents, ignoring existing hashes.
              This may take a long time and will incur OpenAI API costs.
            </motion.p>
          )}
        </AnimatePresence>

        {/* Error */}
        <AnimatePresence>
          {error && (
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              className="mb-4 px-4 py-3 rounded-xl bg-red-500/8 border border-red-500/20 text-sm text-red-400"
            >
              {error}
            </motion.div>
          )}
        </AnimatePresence>

        {/* Run status */}
        <AnimatePresence>
          {currentRun && (
            <motion.div
              key={currentRun.run_id}
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
            >
              <RunStatus run={currentRun} />
            </motion.div>
          )}
        </AnimatePresence>

        {/* Empty state */}
        {!currentRun && !error && (
          <p className="text-sm text-zinc-600 text-center py-4">
            No sync run started yet. Configure options above and click Run Sync.
          </p>
        )}
      </div>
    </section>
  );
}
