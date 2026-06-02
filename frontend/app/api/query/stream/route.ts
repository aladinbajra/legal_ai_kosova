import { NextRequest } from "next/server";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";

/**
 * SSE Streaming proxy.
 *
 * Why a Route Handler instead of next.config rewrite?
 * Next.js rewrites buffer the response before forwarding it, which
 * breaks Server-Sent Events — the client only receives all events at
 * once after the stream closes instead of in real time.
 *
 * This handler pipes the raw ReadableStream from FastAPI directly to
 * the browser with no buffering, preserving the SSE wire format.
 */
export async function POST(req: NextRequest) {
  const body = await req.json();
  // Use || (not ??) so an empty string from the browser also falls back to the
  // server-side key. ?? only falls back on null/undefined, not empty string.
  const apiKey =
    req.headers.get("x-api-key") ||
    process.env.BACKEND_API_KEY ||
    "";

  let backendResp: Response;
  try {
    backendResp = await fetch(`${BACKEND}/api/v1/query/stream`, {
      method: "POST",
      headers: {
        "Content-Type":  "application/json",
        "Accept":        "text/event-stream",
        "X-API-Key":     apiKey,
        "Cache-Control": "no-cache",
      },
      body: JSON.stringify(body),
    });
  } catch {
    return new Response(
      JSON.stringify({ error: "Cannot reach backend. Is it running on port 8000?" }),
      { status: 503, headers: { "Content-Type": "application/json" } }
    );
  }

  if (!backendResp.ok) {
    const text = await backendResp.text().catch(() => "");
    return new Response(text || JSON.stringify({ error: `Backend error ${backendResp.status}` }), {
      status: backendResp.status,
      headers: { "Content-Type": "application/json" },
    });
  }

  // Pipe the SSE stream straight to the browser — zero buffering
  return new Response(backendResp.body, {
    status: 200,
    headers: {
      "Content-Type":      "text/event-stream",
      "Cache-Control":     "no-cache, no-transform",
      "Connection":        "keep-alive",
      "X-Accel-Buffering": "no",
    },
  });
}
