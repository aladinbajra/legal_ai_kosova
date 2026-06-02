import { NextRequest } from "next/server";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";

/** Generic proxy for all /admin/* endpoints. */
async function proxy(req: NextRequest, path: string) {
  const apiKey =
    req.headers.get("x-api-key") ??
    process.env.BACKEND_API_KEY ??
    "";

  const url = new URL(req.url);
  const backendUrl = `${BACKEND}/api/v1/admin/${path}${url.search}`;

  const init: RequestInit = {
    method:  req.method,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key":    apiKey,
    },
  };

  if (req.method !== "GET" && req.method !== "HEAD") {
    const body = await req.text();
    if (body) init.body = body;
  }

  try {
    const resp = await fetch(backendUrl, init);
    const data = await resp.json().catch(() => ({}));
    return new Response(JSON.stringify(data), {
      status:  resp.status,
      headers: { "Content-Type": "application/json; charset=utf-8" },
    });
  } catch {
    return new Response(
      JSON.stringify({ error: "Cannot reach backend." }),
      { status: 503, headers: { "Content-Type": "application/json" } }
    );
  }
}

export async function GET(req: NextRequest) {
  const path = req.url.split("/api/admin/")[1] ?? "";
  return proxy(req, path);
}

export async function POST(req: NextRequest) {
  const path = req.url.split("/api/admin/")[1] ?? "";
  return proxy(req, path);
}
