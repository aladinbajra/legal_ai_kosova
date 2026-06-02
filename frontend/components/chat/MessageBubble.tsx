"use client";

import { motion } from "framer-motion";
import { AlertCircle, Scale } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { cn, confidenceBg, confidenceColor } from "@/lib/utils";
import { CitationChip } from "./CitationChip";
import { AgentTimeline } from "./AgentTimeline";
import type { Citation, ConversationMessage, TimelineStep } from "@/lib/types";

interface MessageBubbleProps {
  message:        ConversationMessage;
  timeline?:      TimelineStep[];
  currentAgent?:  string | null;
  activeCitationId?: string | null;
  onCitationClick: (citation: Citation) => void;
}

// ── User message ───────────────────────────────────────────────────────────────

function UserBubble({ message }: { message: ConversationMessage }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.25 }}
      className="flex justify-end mb-6"
    >
      <div className={cn(
        "max-w-[72%] px-5 py-3.5 rounded-2xl rounded-br-sm",
        "bg-zinc-800 border border-zinc-700/50",
        "text-sm text-zinc-100 leading-relaxed"
      )}>
        {message.content}
      </div>
    </motion.div>
  );
}

// ── Assistant message ──────────────────────────────────────────────────────────

function AssistantBubble({
  message,
  timeline,
  currentAgent,
  activeCitationId,
  onCitationClick,
}: MessageBubbleProps) {
  const isStreaming = message.status === "streaming";
  const hasAnswer   = Boolean(message.content);
  const hasError    = message.status === "error";

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="flex gap-3.5 mb-8"
    >
      {/* Avatar */}
      <div className={cn(
        "flex-shrink-0 w-8 h-8 rounded-xl flex items-center justify-center mt-0.5",
        "bg-gradient-to-br from-indigo-600/30 to-indigo-500/10",
        "border border-indigo-500/20"
      )}>
        <Scale className="w-4 h-4 text-indigo-400" />
      </div>

      {/* Content card */}
      <div className="flex-1 min-w-0">
        {/* Label */}
        <div className="flex items-center gap-2 mb-3">
          <span className="text-xs font-semibold text-zinc-500 uppercase tracking-widest">
            Kosovo Legal AI
          </span>
          {message.confidence && (
            <span className={cn(
              "text-xs px-2 py-0.5 rounded-full border font-medium",
              confidenceBg(message.confidence),
              confidenceColor(message.confidence)
            )}>
              {message.confidence.toUpperCase()}
            </span>
          )}
          {isStreaming && (
            <span className="flex items-center gap-1.5 text-xs text-indigo-400">
              <span className="w-1.5 h-1.5 rounded-full bg-indigo-500 animate-pulse-dot" />
              Thinking
            </span>
          )}
        </div>

        {/* Agent timeline (shown while streaming + until complete) */}
        {(timeline && timeline.length > 0 && (isStreaming || !hasAnswer)) && (
          <AgentTimeline steps={timeline} currentAgent={currentAgent ?? null} />
        )}

        {/* Error state */}
        {hasError && (
          <div className={cn(
            "flex items-start gap-3 p-4 rounded-xl",
            "bg-red-500/8 border border-red-500/20"
          )}>
            <AlertCircle className="w-4 h-4 text-red-400 flex-shrink-0 mt-0.5" />
            <p className="text-sm text-red-300 leading-relaxed">
              {message.error ?? "An error occurred."}
            </p>
          </div>
        )}

        {/* Answer text */}
        {hasAnswer && !hasError && (
          <motion.div
            initial={{ opacity: 0, filter: "blur(4px)" }}
            animate={{ opacity: 1, filter: "blur(0px)" }}
            transition={{ duration: 0.4 }}
          >
            <LegalAnswerText
              content={message.content}
              citations={message.citations ?? []}
              activeCitationId={activeCitationId}
              onCitationClick={onCitationClick}
            />
          </motion.div>
        )}

        {/* Disclaimer badge */}
        {message.hasDisclaimer && hasAnswer && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ delay: 0.3 }}
            className={cn(
              "mt-4 flex items-start gap-2.5 px-4 py-3 rounded-xl",
              "bg-amber-500/8 border border-amber-500/20"
            )}
          >
            <AlertCircle className="w-3.5 h-3.5 text-amber-400 flex-shrink-0 mt-0.5" />
            <p className="text-xs text-amber-300/80 leading-relaxed">
              This response exceeded the automated review cycles. Independently verify
              all citations against the official Kosovo Official Gazette before relying
              on this analysis.
            </p>
          </motion.div>
        )}

        {/* Citation list (shown after streaming) */}
        {!isStreaming && (message.citations?.length ?? 0) > 0 && (
          <div className="mt-4 flex flex-wrap gap-2">
            <span className="text-xs text-zinc-600 self-center">Sources:</span>
            {message.citations!.map((cit) => (
              <CitationChip
                key={cit.id}
                citation={cit}
                isActive={activeCitationId === cit.id}
                onClick={onCitationClick}
              />
            ))}
          </div>
        )}
      </div>
    </motion.div>
  );
}

// ── Legal answer text with inline citation chips ───────────────────────────────

function LegalAnswerText({
  content,
  citations,
  activeCitationId,
  onCitationClick,
}: {
  content:          string;
  citations:        Citation[];
  activeCitationId?: string | null;
  onCitationClick:  (c: Citation) => void;
}) {
  // Split text on [Neni X, ...] patterns and interleave citation chips
  const segments = splitOnCitations(content, citations);

  return (
    <div className="legal-prose">
      {segments.map((seg, i) => {
        if (seg.type === "text") {
          return (
            <ReactMarkdown
              key={i}
              remarkPlugins={[remarkGfm]}
              components={{
                // Override paragraph to avoid nested <p> issues
                p: ({ children }) => <span>{children} </span>,
              }}
            >
              {seg.content}
            </ReactMarkdown>
          );
        }
        // Citation segment
        const cit = seg.citation;
        if (!cit) return <span key={i}>{seg.content}</span>;
        return (
          <CitationChip
            key={i}
            citation={cit}
            isActive={activeCitationId === cit.id}
            onClick={onCitationClick}
          />
        );
      })}
    </div>
  );
}

/** Split content text into text and citation segments for rendering. */
function splitOnCitations(
  text: string,
  citations: Citation[]
): Array<{ type: "text" | "citation"; content: string; citation?: Citation }> {
  const pattern = /(\[Neni\s+\d+[^\]]{0,80}\])/gi;
  const tester  = /\[Neni\s+(\d+)/i;
  const parts   = text.split(pattern);

  return parts.map((part) => {
    const artMatch = part.match(tester);
    if (!artMatch) return { type: "text" as const, content: part };

    const artNum = artMatch[1];
    const found  = citations.find((c) => c.article_number === artNum);

    return {
      type:     "citation" as const,
      content:  part,
      citation: found,
    };
  });
}

// ── Export ────────────────────────────────────────────────────────────────────

export function MessageBubble(props: MessageBubbleProps) {
  if (props.message.role === "user") {
    return <UserBubble message={props.message} />;
  }
  return <AssistantBubble {...props} />;
}
