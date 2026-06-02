/**
 * Buffered SSE (Server-Sent Events) parser for the Fetch API ReadableStream.
 *
 * The EventSource API only supports GET requests; our streaming endpoint is
 * POST. We use fetch() with a ReadableStream reader instead, which means we
 * receive raw bytes that we must parse into SSE events ourselves.
 *
 * BUFFERING REQUIREMENT
 * ─────────────────────
 * A single read() call from the ReadableStream may deliver:
 *   • Part of one event           (split mid-data-line)
 *   • Exactly one event
 *   • Multiple complete events
 *   • Multiple events + a partial final event
 *
 * The buffer accumulates raw text between calls so that events split across
 * reads are reassembled correctly.
 *
 * SSE WIRE FORMAT (RFC 8895)
 * ──────────────────────────
 * event: agent_start\n
 * data: {"event_type":"agent_start","agent_name":"analyzer",...}\n
 * id: 1\n
 * \n                        ← blank line terminates each event
 */

export interface ParsedSSEEvent {
  event: string;   // event type (defaults to "message")
  data:  string;   // raw data line (JSON string from FastAPI)
  id?:   string;
}

export class SSEParser {
  private buffer = "";

  /** Feed a raw decoded chunk; returns zero or more complete events. */
  push(chunk: string): ParsedSSEEvent[] {
    this.buffer += chunk;
    const events: ParsedSSEEvent[] = [];

    // Events are separated by a blank line. The SSE spec (RFC 8895) requires LF (\n)
    // but sse-starlette (FastAPI) sends CRLF (\r\n) for both line endings and event
    // separators — so the actual separator on the wire is \r\n\r\n, not \n\n.
    // Using a regex that matches both avoids a blank-answer bug where the entire
    // stream accumulated in the buffer and flush() returned nothing.
    const blocks = this.buffer.split(/\r?\n\r?\n/);
    this.buffer = blocks.pop() ?? ""; // Retain the trailing incomplete block

    for (const block of blocks) {
      const parsed = this.parseBlock(block.trim());
      if (parsed) events.push(parsed);
    }

    return events;
  }

  /** Force-flush any remaining incomplete content in the buffer. */
  flush(): ParsedSSEEvent[] {
    const block = this.buffer.trim();
    this.buffer = "";
    if (!block) return [];
    const parsed = this.parseBlock(block);
    return parsed ? [parsed] : [];
  }

  private parseBlock(block: string): ParsedSSEEvent | null {
    if (!block) return null;

    let event = "message";
    let data  = "";
    let id: string | undefined;

    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) {
        event = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        // Multiple data: lines are concatenated with "\n" per RFC
        data += (data ? "\n" : "") + line.slice(5).trim();
      } else if (line.startsWith("id:")) {
        id = line.slice(3).trim();
      }
      // "retry:" lines are ignored — we don't implement auto-reconnect here
    }

    if (!data) return null; // Empty events are meaningless
    return { event, data, id };
  }

  reset(): void {
    this.buffer = "";
  }
}

/** Safely parse a JSON string without throwing. */
export function safeJson<T = Record<string, unknown>>(
  raw: string
): T | null {
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}
