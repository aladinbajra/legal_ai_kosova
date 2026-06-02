"use client";

/**
 * useLegalStream — the core SSE streaming hook for Kosovo Legal AI.
 *
 * OVERVIEW
 * ────────
 * Connects to POST /backend/api/v1/query/stream via the Fetch ReadableStream API
 * (not EventSource, which only supports GET). Parses the chunked SSE wire format
 * using SSEParser, dispatches typed events to update React state, and surfaces
 * a clean, typed API to the StreamingChatConsole component.
 *
 * STATE MACHINE
 * ─────────────
 *   idle  ──submit()──▶  streaming  ──done/error──▶  complete | error
 *   idle  ◀──cancel()──  streaming
 *   *     ◀──reset()──   *
 *
 * EVENT FLOW (from FastAPI backend)
 * ──────────────────────────────────
 *   session       → store session_id
 *   agent_start   → mark timeline step ACTIVE
 *   agent_complete → mark timeline step DONE
 *   retrieval_result → mark retriever DONE + store retrieved_laws metadata
 *   draft_complete  → mark drafter DONE + store confidence
 *   critique_result → mark critic DONE | WARNING
 *   final_response  → extract answer text + citations → complete message
 *   done            → transition to 'complete' status
 *   error           → transition to 'error' status
 *
 * ABORT HANDLING
 * ──────────────
 * An AbortController is created for each submit() call.
 * cancel() calls abort() on the current controller.
 * On unmount, the controller is also aborted (via cleanup in the component).
 */

import { useCallback, useRef, useState } from "react";
import type {
  AgentEvent,
  Citation,
  ConversationMessage,
  RawCitation,
  StreamStatus,
  TimelineStep,
  TimelineStepStatus,
} from "@/lib/types";
import { SSEParser, safeJson } from "@/lib/sse-parser";
import { useApiKey } from "./useApiKey";

// ── Constants ─────────────────────────────────────────────────────────────────

// Uses a Next.js Route Handler (/app/api/query/stream/route.ts) instead of
// a rewrite — rewrites buffer SSE responses, breaking real-time streaming.
const STREAM_URL = "/api/query/stream";

/** Human-readable labels and icons for each agent. */
const AGENT_META: Record<string, { label: string; icon: string }> = {
  analyzer:       { label: "Analyzing Query",       icon: "search"      },
  retriever:      { label: "Searching Database",    icon: "database"    },
  drafter:        { label: "Drafting Response",     icon: "pen-line"    },
  critic:         { label: "Verifying Citations",   icon: "shield-check" },
  finalizer:      { label: "Finalizing Answer",     icon: "check-circle" },
  force_finalizer:{ label: "Finalizing (Review)",   icon: "alert-circle" },
  system:         { label: "System",                icon: "cpu"          },
};

// ── Hook return type ──────────────────────────────────────────────────────────

export interface UseLegalStreamReturn {
  // Actions
  submit:  (query: string) => Promise<void>;
  cancel:  () => void;
  reset:   () => void;

  // Reactive state
  status:       StreamStatus;
  messages:     ConversationMessage[];
  timeline:     TimelineStep[];
  currentAgent: string | null;
  sessionId:    string | null;
  error:        string | null;

  // Derived
  isStreaming: boolean;
  isIdle:      boolean;
}

// ── Hook implementation ───────────────────────────────────────────────────────

export function useLegalStream(): UseLegalStreamReturn {
  const { apiKey } = useApiKey();

  const abortRef   = useRef<AbortController | null>(null);
  const parserRef  = useRef<SSEParser>(new SSEParser());

  const [status,       setStatus]       = useState<StreamStatus>("idle");
  const [messages,     setMessages]     = useState<ConversationMessage[]>([]);
  const [timeline,     setTimeline]     = useState<TimelineStep[]>([]);
  const [currentAgent, setCurrentAgent] = useState<string | null>(null);
  const [sessionId,    setSessionId]    = useState<string | null>(null);
  const [error,        setError]        = useState<string | null>(null);

  // Pending assistant message ID (stable ref avoids stale closure captures)
  const pendingIdRef = useRef<string | null>(null);

  // ── Helpers ────────────────────────────────────────────────────────────────

  /** Upsert a timeline step by agent name. */
  const upsertTimeline = useCallback(
    (
      agent: string,
      stepStatus: TimelineStepStatus,
      meta?: Record<string, unknown>
    ) => {
      const meta_entry = AGENT_META[agent];
      setTimeline((prev) => {
        const idx = prev.findIndex((s) => s.agent === agent);
        const step: TimelineStep = {
          agent,
          label:  meta_entry?.label ?? agent,
          status: stepStatus,
          meta,
        };
        if (idx === -1) return [...prev, step];
        const next = [...prev];
        next[idx] = { ...next[idx], ...step };
        return next;
      });
    },
    []
  );

  /** Patch the pending assistant message in the messages array. */
  const patchPending = useCallback(
    (patch: Partial<ConversationMessage>) => {
      const id = pendingIdRef.current;
      if (!id) return;
      setMessages((prev) =>
        prev.map((m) => (m.id === id ? { ...m, ...patch } : m))
      );
    },
    []
  );

  /** Normalise raw drafter citations into typed Citation objects. */
  const normaliseCitations = (raws: RawCitation[]): Citation[] =>
    raws.map((r, i) => ({
      id:               `cit-${i}-${r.article_number ?? "x"}`,
      law_name:         r.law_name   ?? "Unknown Law",
      law_number:       r.law_number ?? null,
      article_number:   r.article_number ?? null,
      amendment_status: "current",
    }));

  // ── cancel ─────────────────────────────────────────────────────────────────

  const cancel = useCallback(() => {
    abortRef.current?.abort();
    patchPending({ status: "complete" });
    setStatus("idle");
    setCurrentAgent(null);
  }, [patchPending]);

  // ── reset ──────────────────────────────────────────────────────────────────

  const reset = useCallback(() => {
    abortRef.current?.abort();
    setStatus("idle");
    setMessages([]);
    setTimeline([]);
    setCurrentAgent(null);
    setSessionId(null);
    setError(null);
    pendingIdRef.current = null;
    parserRef.current.reset();
  }, []);

  // ── submit ─────────────────────────────────────────────────────────────────

  const submit = useCallback(
    async (query: string) => {
      if (status === "streaming") return;
      const q = query.trim();
      if (!q) return;

      // Build the new conversation turn
      const newSid      = crypto.randomUUID();
      const userId      = crypto.randomUUID();
      const assistantId = crypto.randomUUID();

      const userMsg: ConversationMessage = {
        id:        userId,
        role:      "user",
        content:   q,
        sessionId: newSid,
        timestamp: new Date(),
      };

      const assistantMsg: ConversationMessage = {
        id:         assistantId,
        role:       "assistant",
        content:    "",
        sessionId:  newSid,
        timestamp:  new Date(),
        citations:  [],
        confidence: null,
        status:     "streaming",
      };

      pendingIdRef.current = assistantId;
      parserRef.current.reset();

      setSessionId(newSid);
      setTimeline([]);
      setCurrentAgent(null);
      setError(null);
      setStatus("streaming");
      setMessages((prev) => [...prev, userMsg, assistantMsg]);

      const ctrl = new AbortController();
      abortRef.current = ctrl;

      try {
        // ── Open SSE stream ────────────────────────────────────────────────
        const resp = await fetch(STREAM_URL, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept:         "text/event-stream",
            "X-API-Key":    apiKey ?? "",
            "Cache-Control": "no-cache",
          },
          body:   JSON.stringify({ query: q, session_id: newSid }),
          signal: ctrl.signal,
        });

        // ── HTTP-level error handling ────────────────────────────────────
        if (!resp.ok) {
          const msg = httpErrorMessage(resp.status);
          throw new StreamError(msg, resp.status);
        }

        if (!resp.body) throw new StreamError("No response body received.", 0);

        const reader  = resp.body.getReader();
        const decoder = new TextDecoder("utf-8");
        const parser  = parserRef.current;

        // ── Read loop ──────────────────────────────────────────────────
        outer: while (true) {
          const { done, value } = await reader.read();

          if (done) {
            // Flush any remaining partial data in the parser buffer
            for (const evt of parser.flush()) {
              const stop = handleSSEEvent(evt.event, evt.data);
              if (stop) break outer;
            }
            break;
          }

          const chunk  = decoder.decode(value, { stream: true });
          const events = parser.push(chunk);

          for (const evt of events) {
            const stop = handleSSEEvent(evt.event, evt.data);
            if (stop) break outer;
          }
        }

      } catch (err: unknown) {
        if (isAbortError(err)) {
          // User cancelled — leave status as-is (cancel() sets it to 'idle')
          return;
        }

        const msg = err instanceof StreamError
          ? err.message
          : "Connection error. Please check your network.";

        setError(msg);
        setStatus("error");
        patchPending({ status: "error", error: msg });
      } finally {
        pendingIdRef.current = null;
      }

      function handleSSEEvent(evtName: string, data: string): boolean {
        if (evtName === "done" || evtName === "session_end") {
          setStatus("complete");
          setCurrentAgent(null);
          patchPending({ status: "complete" });
          return true;
        }

        if (evtName === "error") {
          const payload = safeJson<{ error: string }>(data);
          const msg = payload?.error ?? "Stream error from server.";
          setError(msg);
          setStatus("error");
          patchPending({ status: "error", error: msg });
          return true;
        }

        // ── Informational events ─────────────────────────────────────────
        if (evtName === "session") {
          // No-op: session_id already generated client-side
          return false;
        }

        // ── Agent events ─────────────────────────────────────────────────
        const payload = safeJson<AgentEvent>(data);
        if (!payload) return false;

        const agent    = payload.agent_name;
        const evtData  = payload.data ?? {};
        const evtType  = payload.event_type ?? evtName;
        const msg      = payload.message;

        switch (evtType) {
          case "agent_start":
            setCurrentAgent(agent);
            upsertTimeline(agent, "active", { message: msg });
            break;

          case "agent_complete":
            upsertTimeline(agent, "done");
            break;

          case "retrieval_result": {
            upsertTimeline(agent, "done", {
              count: evtData.count,
              laws:  evtData.laws,
            });
            break;
          }

          case "draft_complete":
            upsertTimeline(agent, "done", {
              confidence:      evtData.confidence,
              citations_count: evtData.citations_count,
            });
            break;

          case "critique_result": {
            const verdict = evtData.verdict;
            upsertTimeline(agent, verdict === "approved" ? "done" : "warning", {
              verdict,
              unverified:     evtData.unverified_count,
              hallucinations: evtData.hallucination_count,
            });
            break;
          }

          case "final_response": {
            // The answer text and citations are embedded in the event data
            const answer     = (evtData.answer as string) ?? "";
            const rawCits    = (evtData.citations as RawCitation[]) ?? [];
            const disclaimer = Boolean(evtData.has_disclaimer);
            const citations  = normaliseCitations(rawCits);

            upsertTimeline(agent, "done");
            setCurrentAgent(null);

            patchPending({
              content:      answer,
              citations,
              hasDisclaimer: disclaimer,
              status:       "complete",
            });
            break;
          }
        }

        return false;
      }
    },
    [status, apiKey, upsertTimeline, patchPending]
  );

  // ── Public interface ───────────────────────────────────────────────────────

  return {
    submit,
    cancel,
    reset,
    status,
    messages,
    timeline,
    currentAgent,
    sessionId,
    error,
    isStreaming: status === "streaming",
    isIdle:      status === "idle",
  };
}

// ── Error types ───────────────────────────────────────────────────────────────

class StreamError extends Error {
  constructor(
    message: string,
    public readonly statusCode: number
  ) {
    super(message);
    this.name = "StreamError";
  }
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

function httpErrorMessage(status: number): string {
  switch (status) {
    case 401: return "Unauthorized — your API key is missing or invalid. Open Settings to update it.";
    case 403: return "Forbidden — this API key does not have permission for this operation.";
    case 429: return "Rate limit exceeded. You can send up to 10 queries per minute. Please wait.";
    case 500: return "The server encountered an error. Please try again in a moment.";
    case 503: return "Service temporarily unavailable. The AI system may be starting up.";
    default:  return `Request failed (HTTP ${status}). Please try again.`;
  }
}
