/**
 * Typed API client for Kosovo Legal AI backend.
 *
 * All requests go through /backend/* which Next.js rewrites to the FastAPI
 * server.  The X-API-Key is read from sessionStorage and attached to every
 * request.  On 401/403, the caller receives a typed ApiError with the status
 * code so the UI can route to the correct error state.
 */

import type {
  HealthStatus,
  IngestionRecord,
  SyncRun,
} from "./types";

const BASE = "/backend/api/v1";

// ── Typed error ───────────────────────────────────────────────────────────────

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly detail?: string
  ) {
    super(message);
    this.name = "ApiError";
  }
}

// ── Internal helpers ──────────────────────────────────────────────────────────

function getApiKey(): string {
  if (typeof window === "undefined") return "";
  return sessionStorage.getItem("legal_ai_api_key") ?? "";
}

async function apiFetch<T>(
  path: string,
  init: RequestInit = {}
): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": getApiKey(),
      ...(init.headers ?? {}),
    },
  });

  if (!resp.ok) {
    let detail: string | undefined;
    try {
      const body = await resp.json();
      detail = body?.detail;
    } catch {}

    throw new ApiError(
      detail ?? `HTTP ${resp.status}`,
      resp.status,
      detail
    );
  }

  return resp.json() as Promise<T>;
}

// ── Admin endpoints ────────────────────────────────────────────────────────────

export interface SyncRequest {
  since_date?:      string;   // ISO "YYYY-MM-DD"
  specific_url?:   string;
  force_reprocess: boolean;
}

export const api = {
  /** GET /admin/health */
  getHealth(): Promise<HealthStatus> {
    return apiFetch("/admin/health");
  },

  /** POST /admin/sync */
  triggerSync(request: SyncRequest): Promise<SyncRun> {
    return apiFetch("/admin/sync", {
      method: "POST",
      body:   JSON.stringify(request),
    });
  },

  /** GET /admin/sync/{runId} */
  getSyncStatus(runId: string): Promise<SyncRun> {
    return apiFetch(`/admin/sync/${runId}`);
  },

  /** GET /admin/ingestion-records?limit=N */
  getIngestionRecords(limit = 50): Promise<IngestionRecord[]> {
    return apiFetch(`/admin/ingestion-records?limit=${limit}`);
  },
};
