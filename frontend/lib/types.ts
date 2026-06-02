// ── Core domain types for Kosovo Legal AI frontend ────────────────────────────

export type StreamStatus = "idle" | "streaming" | "complete" | "error";

export type TimelineStepStatus = "pending" | "active" | "done" | "warning" | "error";

export interface TimelineStep {
  agent:   string;
  label:   string;
  status:  TimelineStepStatus;
  message?: string;
  meta?:   Record<string, unknown>;
  elapsed?: number;
}

// Raw SSE event from the FastAPI backend
export interface AgentEvent {
  event_type:  string;   // "agent_start" | "retrieval_result" | "final_response" | ...
  agent_name:  string;
  message:     string;
  data:        AgentEventData;
  timestamp:   string;
}

export interface AgentEventData {
  // retrieval_result
  count?:   number;
  laws?:    string[];
  scores?:  number[];

  // critique_result
  verdict?:            "approved" | "rejected";
  unverified_count?:   number;
  hallucination_count?: number;
  retry_count?:        number;

  // draft_complete
  confidence?:       "high" | "medium" | "low";
  citations_count?:  number;

  // final_response — ALWAYS present in final event (after our backend fix)
  answer?:       string;
  citations?:    RawCitation[];
  has_disclaimer?: boolean;

  // generic passthrough
  [key: string]: unknown;
}

export interface RawCitation {
  law_name?:      string;
  law_number?:    string;
  article_number?: string;
  quote?:         string;
}

// Fully-resolved citation (enriched from retrieved_chunks)
export interface Citation {
  id:               string;   // generated client-side for keying
  law_name:         string;
  law_number:       string | null;
  article_number:   string | null;
  article_title?:   string | null;
  chapter?:         string | null;
  date_enacted?:    string | null;
  gazette_ref?:     string | null;
  amendment_status: string;
  source_url?:      string | null;
  relevance_score?: number;
  text_excerpt?:    string;
}

export type MessageRole = "user" | "assistant";
export type MessageStatus = "streaming" | "complete" | "error";

export interface ConversationMessage {
  id:          string;
  role:        MessageRole;
  content:     string;
  sessionId:   string;
  timestamp:   Date;

  // Assistant-only fields
  citations?:   Citation[];
  timeline?:    TimelineStep[];
  confidence?:  "high" | "medium" | "low" | null;
  hasDisclaimer?: boolean;
  status?:      MessageStatus;
  error?:       string;
}

// Admin types
export interface HealthStatus {
  status:   "healthy" | "degraded" | "unhealthy";
  services: Record<string, string>;
  version:  string;
  timestamp: string;
}

export interface SyncRun {
  run_id:               string;
  status:               "started" | "completed" | "failed";
  total_discovered:     number;
  already_processed:    number;
  successfully_ingested: number;
  failed:               number;
  errors:               string[];
  started_at:           string;
  completed_at:         string | null;
}

export interface IngestionRecord {
  id:           number;
  document_hash: string;
  source_url:   string;
  law_name:     string | null;
  status:       "pending" | "processing" | "completed" | "failed";
  created_at:   string;
  updated_at:   string;
}
