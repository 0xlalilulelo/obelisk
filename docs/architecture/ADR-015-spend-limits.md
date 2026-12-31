# ADR-015 — Spend limits and the usage ledger

**Status:** accepted (2026-12-31)

## Context

The host pays for every coach reply. Before this, nothing stopped one signed-in
person from running up the bill: chat and plan creation had no rate limit, no size
limit, and no record of what each athlete had cost.

## Decision

1. **Ledger.** Every coach turn writes a row to `usage_events` (who, what kind, model,
   tokens, cost). It outlives the conversation: deleting a Block or an account does not
   erase what it cost.
2. **Three limits**, all in USD, all configurable, 0 = off, UTC calendar periods:
   per athlete per day (`USER_DAILY_COST_CAP_USD`, default 2), per athlete per month
   (`USER_MONTHLY_COST_CAP_USD`, 15), and everyone together per day
   (`SERVICE_DAILY_COST_CAP_USD`, 25). A reply already has its own ceiling
   (`MAX_COST_USD`, 1.50).
3. **Reserve, then settle.** A turn sets its budget aside *before* it starts
   (`usage.reserve`, committed at once) and the row is corrected to the real cost when it
   ends (`usage.settle`). Checking only settled spend let twenty simultaneous requests
   all pass the same check. With reservations the most that can be in flight is the
   limit plus one reply.
   - A turn that fails after paid calls is charged what it spent; one that made no paid
     call is freed.
   - A reply that was paid for but could not be saved is charged its real cost.
   - A reservation older than 15 minutes belongs to a turn that never finished (a
     restart mid-reply, or a client that vanished before the response began). It stops
     counting. This gives up at most one reply of accounting in exchange for not
     locking an athlete out for a day.
4. **Refusals are plain.** HTTP 429 with `Retry-After` and a sentence the app shows
   as-is ("You've reached today's coaching limit…"). No dollar amounts are shown to
   athletes.
5. **Rate limits** on chat (20/minute) and new plans (10/hour), one bucket per athlete
   and endpoint — not per URL, which let another Block or a respelled id start afresh.
6. **Size limits** on everything an athlete sends (chat 4,000 characters, goal 1,000,
   profile fields bounded) plus a 4 MB request ceiling, because stored text is re-sent to
   the model on every later turn.

## Consequences and known limits

- Reservation uses an in-process lock. It is correct for the single worker the
  Dockerfile runs. **Before running more than one worker or replica**, replace it with a
  database lock (e.g. `pg_advisory_xact_lock` per athlete) and move slowapi to shared
  storage; until then each extra process multiplies the limits.
- The per-reply ceiling is checked before each model call, so one reply can exceed it by
  the cost of its last call. Worst case for an athlete is therefore roughly their limit
  plus one reply, not exactly the limit.
- Conversations are sent in full on every turn; a very long conversation costs more per
  reply. There is no trimming yet (see backlog BL-005).
