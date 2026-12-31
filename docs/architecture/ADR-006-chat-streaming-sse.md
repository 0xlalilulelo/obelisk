# ADR-006: Chat streaming over SSE

**Status:** Accepted · **Date:** 2026-06-09

## Context

`POST /v1/blocks/{id}/chat` runs the agent's tool loop, which can take seconds and
several tool round-trips. The POC's "What surprised me" notes flagged latency tracking
output length and recommended streaming. Both desktop and iOS must consume the stream.

## Decision

- Stream responses via **Server-Sent Events** (`text/event-stream`), not WebSockets —
  the channel is one-directional (server → client) per turn, and SSE is trivial to
  consume from both `EventSource`-style clients and a Swift `URLSession.bytes` reader.
- Event protocol (named events, JSON data):
  - `token` — incremental assistant text deltas.
  - `tool_use` — a tool was invoked (name only; for the "thinking" UI).
  - `plan_edit` — a staged edit was produced; carries `edit_id` + the diff, so the
    desktop right-pane can swap to the Diff viewer.
  - `done` — final turn metadata: `message_id`, `cost_usd`, `tokens_in/out`, `latency_ms`.
  - `error` — terminal error with a user-safe message.
- The endpoint persists the user message, runs the loop, emits events as blocks arrive,
  and writes the assistant `Message` row (with cost) before `done`.

## Consequences

- Clients render tokens as they arrive; the largest call no longer blocks the UI.
- No background job system needed — the request is held open for the turn (locked
  decision: chat is synchronous request/response, no Celery/SQS in MVP).
- Reconnect/resume is out of scope for Phase 1; a dropped stream re-fetches via
  `GET /v1/blocks/{id}/messages`.

## Amendment — 2026-12-31

- **Framing is LF.** `sse-starlette` defaults to CRLF line endings; the desktop client
  split frames on `"\n\n"` and therefore never saw an event. The endpoint now sets
  `sep="\n"`, and the shared client parser (`packages/api-client/src/sse.ts`) accepts LF,
  CRLF and lone CR with arbitrary chunk boundaries, so a proxy that rewrites line
  endings cannot break it again.
- **A stream that ends without `done` or `error` is a failure.** The client rejects with
  `StreamInterruptedError` instead of ending silently.
- **`error` carries a fixed, user-safe message.** The cause is logged server-side and the
  database transaction is rolled back, so a failed turn leaves nothing half-written.
- **`plan_edit` is a hint, not the source of truth.** The change awaiting approval is
  `block.pending_edit` (see ADR-005 amendment); clients read it from `GET /v1/blocks/{id}`.
- **`done` means saved.** The turn is committed before any event after `open` is sent, so
  the refetch a client does on `done` cannot read the state from before the turn.
- **`GET /v1/blocks/{id}/messages?latest=true`** returns the newest page (oldest first).
  A chat view wants the end of the conversation; the default (from `offset`) is unchanged.
- Tokens are still emitted after the turn completes (chunked-after-compute), not as the
  model produces them. True incremental streaming remains open.
