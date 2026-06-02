import { NextRequest } from "next/server";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";

/** Proxy for the synchronous legal query endpoint. */
export async function POST(req: NextRequest) {
  const body = await req.json();
  const apiKey =
    req.headers.get("x-api-key") ||
    process.env.BACKEND_API_KEY ||
    "";

  let backendResp: Response;
  try {
    backendResp = await fetch(`${BACKEND}/api/v1/query`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key":    apiKey,
      },
      body: JSON.stringify(body),
    });
  } catch {
    return new Response(
      JSON.stringify({ error: "Cannot reach backend." }),
      { status: 503, headers: { "Content-Type": "application/json" } }
    );
  }

  const data = await backendResp.json().catch(() => ({}));
  return new Response(JSON.stringify(data), {
    status: backendResp.status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}
