"use client";

import { AnimatePresence, motion } from "framer-motion";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Database,
  Loader2,
  PenLine,
  Search,
  ShieldCheck,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type { TimelineStep, TimelineStepStatus } from "@/lib/types";

interface AgentTimelineProps {
  steps:        TimelineStep[];
  currentAgent: string | null;
}

const ICONS: Record<string, React.ElementType> = {
  analyzer:        Search,
  retriever:       Database,
  drafter:         PenLine,
  critic:          ShieldCheck,
  finalizer:       CheckCircle2,
  force_finalizer: AlertCircle,
};

const STATUS_DOT: Record<TimelineStepStatus, string> = {
  pending: "bg-zinc-700",
  active:  "bg-indigo-500",
  done:    "bg-emerald-500",
  warning: "bg-amber-500",
  error:   "bg-red-500",
};

const STATUS_LABEL: Record<TimelineStepStatus, string> = {
  pending: "text-zinc-600",
  active:  "text-indigo-300 shimmer-text",
  done:    "text-zinc-300",
  warning: "text-amber-400",
  error:   "text-red-400",
};

function StepMeta({ step }: { step: TimelineStep }) {
  const { meta, status } = step;
  if (status === "pending" || !meta) return null;

  if (step.agent === "retriever" && meta.count !== undefined) {
    const laws = (meta.laws as string[])?.slice(0, 2) ?? [];
    return (
      <span className="text-xs text-zinc-500 mt-0.5 block">
        {meta.count as number} provisions
        {laws.length > 0 && (
          <> · <span className="text-zinc-400">{laws.join(", ")}</span></>
        )}
      </span>
    );
  }

  if (step.agent === "drafter" && meta.confidence) {
    const conf = meta.confidence as string;
    const color = conf === "high" ? "text-emerald-400" : conf === "medium" ? "text-amber-400" : "text-red-400";
    return (
      <span className={cn("text-xs mt-0.5 block", color)}>
        Confidence: {conf.toUpperCase()}
        {meta.citations_count !== undefined && (
          <> · {meta.citations_count as number} citations</>
        )}
      </span>
    );
  }

  if (step.agent === "critic" && meta.verdict) {
    return (
      <span className={cn(
        "text-xs mt-0.5 block",
        meta.verdict === "approved" ? "text-emerald-400" : "text-amber-400"
      )}>
        {meta.verdict === "approved" ? "All citations verified ✓" : "Issues found — retrying"}
      </span>
    );
  }

  return null;
}

export function AgentTimeline({ steps, currentAgent }: AgentTimelineProps) {
  return (
    <div className="w-full mb-5">
      {/* Header */}
      <div className="flex items-center gap-2 mb-3">
        <Loader2 className="w-3.5 h-3.5 text-indigo-400 animate-spin" />
        <span className="text-xs font-medium text-zinc-500 uppercase tracking-widest">
          Agent Pipeline
        </span>
      </div>

      {/* Steps */}
      <div className="flex flex-col gap-0">
        <AnimatePresence initial={false}>
          {steps.map((step, i) => {
            const Icon      = ICONS[step.agent] ?? Clock;
            const isActive  = step.status === "active";
            const isDone    = step.status === "done";
            const isLast    = i === steps.length - 1;

            return (
              <motion.div
                key={step.agent}
                initial={{ opacity: 0, x: -8 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ duration: 0.25, delay: i * 0.04 }}
                className="flex gap-3"
              >
                {/* Vertical connector + dot */}
                <div className="flex flex-col items-center">
                  {/* Dot */}
                  <div className={cn(
                    "relative w-2 h-2 rounded-full mt-2 flex-shrink-0 transition-colors duration-500",
                    STATUS_DOT[step.status]
                  )}>
                    {isActive && (
                      <span className="absolute inset-0 rounded-full bg-indigo-500 animate-ping opacity-75" />
                    )}
                  </div>
                  {/* Connector line */}
                  {!isLast && (
                    <div className={cn(
                      "w-px flex-1 my-1 transition-colors duration-700",
                      isDone ? "bg-emerald-500/30" : "bg-zinc-800"
                    )} />
                  )}
                </div>

                {/* Content */}
                <div className="pb-3 min-w-0">
                  <div className="flex items-center gap-2">
                    <Icon className={cn(
                      "w-3.5 h-3.5 flex-shrink-0 transition-colors duration-500",
                      isActive ? "text-indigo-400" : isDone ? "text-zinc-400" : "text-zinc-700"
                    )} />
                    <span className={cn(
                      "text-sm font-medium transition-colors duration-300",
                      STATUS_LABEL[step.status]
                    )}>
                      {step.label}
                    </span>
                  </div>
                  <StepMeta step={step} />
                </div>
              </motion.div>
            );
          })}
        </AnimatePresence>
      </div>
    </div>
  );
}
