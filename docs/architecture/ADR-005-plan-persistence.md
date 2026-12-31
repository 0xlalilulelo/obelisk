# ADR-005: Plan persistence & event-sourced edits

**Status:** Accepted · **Date:** 2026-06-09

## Context

The POC stored a Block as JSON files under `runs/<id>/` and kept the canonical plan
at the *template* level (`CyclePlan`). Two OOD bugs (4 & 5) came from edits clobbering
each other and from losing the staged-vs-committed distinction. Phase 1 moves to
Postgres while preserving the validated diff-then-commit flow.

## Decision

- **`blocks.plan_json` (JSONB)** holds the canonical `CyclePlan`, mutated only by tools.
- **`plan_edits`** is an append-only, event-sourced log: each targeted edit
  (`swap_lift` / `override_week` / `set_day_across_weeks`) is a row with `staged=true`
  and the *minimal* mutation payload. `commit` flips `staged=false`, stamps
  `committed_at`, and applies the mutation to `plan_json`. Rejection deletes/voids the
  staged row. This is the durable form of the POC's `pending_plan`.
- The agent loop still operates on an in-memory `Block` (`agent/block.py`); a repository
  hydrates it from Postgres before a turn and persists `plan_json` + new `plan_edits` +
  `messages` after. Staged edits accumulate from `pending_plan` first (the bug-4/5 fix),
  exactly as validated.
- `messages` rows record `tokens_in/out`, `cost_usd`, `latency_ms` per the cost tracker.

## Consequences

- The diff timeline is queryable (`plan_edits(block_id, created_at)`); "show me the last
  change" is a row read, not a re-diff.
- `plan_json` stays compact (template-level), keeping agent token cost low as validated.
- Trade-off: applying a committed edit mutates `plan_json` in place, so the edit log is
  the audit trail, not a full plan-version history. Full versioned snapshots deferred.

## Amendment — 2026-12-31: the approval gate spans chat turns

The in-memory `Block` is rebuilt on every request, and the staged change was not being
restored into it. A change proposed in one message was therefore invisible to the next:
"yes, go ahead" in chat reached `commit_plan_update` with nothing to commit, and only the
app's Accept button worked.

- `services/plan_edits.py` restores the newest staged `plan_edits` row into
  `pending_plan` before a turn and reconciles after it: committed in chat → the row is
  resolved with `committed_at`; declined (`discard_plan_update`) or replaced by a further
  edit → resolved without it; untouched → left staged.
- **At most one staged edit per Block.** A follow-up edit stacks on the staged plan and
  replaces the row, so there is exactly one thing to approve.
- **A staged edit is only valid for the plan it was built on.** Each row stores `base`,
  a fingerprint of the committed plan at staging time. If `plan_json` has changed since,
  or the row predates fingerprints, or its plan cannot be read back, it is void: never
  offered in `pending_edit`, never restored to the coach, and refused with 409 by the
  commit/reject endpoints. This is what stops a leftover row from overwriting a newer plan.
- **Nothing invalid can be staged.** Tools mutate the plan object in place, which skips
  validation, so `_stage` re-validates the result as it will be stored and refuses it
  otherwise; `swap_lift` only accepts lifts the plan model can track.
- **The log records what really happened.** The agent's Block notes each commit, discard
  and redraft in order, so "yes, and also…" (commit, then a new proposal in one reply) is
  recorded as one committed edit and one staged edit.
- **A turn that only talks does not write `plan_json`,** so it cannot undo a change
  accepted in the app while it was running.
- `GET /v1/blocks/{id}` returns `pending_edit` (`edit_id`, `diff`) so a client can show
  the approval panel after a reload or on another device.
- The coach is told the gate's state each turn through a short, uncached second system
  block (staged + diff, or nothing staged), so a change accepted with the button is not
  mistaken for one still pending.
- The diff (`services/diff.py`) is written for the athlete — "Weeks 1-4 · Fri: Deadlift →
  Trap Bar Deadlift" — rather than as paths into `plan_json`.
