# Backlog — tracked follow-ups

Known limitations and deferred work, captured so they aren't lost. Each item notes
the root cause and what "done" looks like. Promote to an issue/PR when picked up.

---

## BL-001 — Plan duration is template-intrinsic, not a requested parameter

**Severity:** Medium · **Surfaced:** 2026-06-09 (Phase 1 testing) · **Status:** Open

**Symptom.** An athlete asked for a *"12-week strength + aerobic base"* block and got a
**16-week** plan. The free-text "12-week" in the goal was not honored as a constraint.

**Root cause.** In the migrated POC planner, each program builder has a **hard-coded
length**, and the agent picks a *model*, not a duration:

| `program_model` | Builder | Length |
|---|---|---|
| `hybrid_531` | `build_default_plan` | 12 wk (3 waves) |
| `linear_novice` | `build_linear_novice_plan` | 16 wk (4 waves) |
| `marathon_block` | `build_endurance_block_plan` | 16 wk (4 waves) |

`draft_cycle_plan` has no `weeks`/`duration` argument, and the builders
(`apps/api/src/obelisk_api/services/planbuilder.py`) don't accept one. So a requested
duration only "works" when it happens to match the chosen template's fixed length.

> Note: the *immediate* report was compounded by onboarding not collecting 1RMs (fixed
> 2026-06-09 — the New-Block wizard now has an optional "Tested lifts" step, so a
> strength athlete with 1RMs routes to the 12-week `hybrid_531`). This BL item is the
> *remaining* structural limitation: arbitrary durations still aren't supported.

**Done looks like.**
- `draft_cycle_plan` accepts an optional `target_weeks` (validated range, e.g. 8–20).
- Each builder parameterizes wave count / phase lengths from `target_weeks` instead of a
  constant, preserving the validated loading schemes (deload cadence, taper, etc.).
- The agent honors an explicit duration in the athlete's request, or explains why it
  can't (e.g. "a marathon base needs ≥16 wk").
- Tests: a parametrized planbuilder test asserting wave/week counts for a few durations,
  per program model. Update `docs/poc_handoff.md` if validated numbers shift.

**Why deferred.** Touches the validated numeric core (the 271/276 byte-identical
reproduction); wants careful, separately-tested work rather than a Phase-1 bolt-on.

---

## BL-002 — Gaps left after "plans fit the athlete" (2026-12-29)

**Severity:** Medium · **Status:** Open

The builders now follow the athlete's days/week, equipment tier, injuries, tested lifts
and running mileage (`services/plan_*.py`, `tests/test_plan_fit.py`). Still open:

- **Units.** Loads and distances are lb / miles only; no kg / km option.
- **Experienced lifter without a barbell.** `hybrid_531` refuses without a barbell and
  `linear_novice` is too easy; there is no intermediate dumbbell / bodyweight model. The
  agent is told to say so rather than force a model.
- **Edits after drafting are not re-checked against injuries.** `override_week`,
  `set_day_across_weeks` and `swap_lift` write whatever the agent passes; movement
  restrictions are only enforced by `draft_cycle_plan`. Done looks like: persist the
  restriction list on the plan and re-apply it when a change is staged.
- **Negated goals.** Goal matching is keyword-based ("no running please" still reads as
  an endurance goal). Low impact; the agent can correct it in chat.
- **No live agent eval of the new arguments.** The builders are tested deterministically;
  whether the model passes `days_per_week`, `restrictions`, `current_weekly_mileage` etc.
  correctly has not been measured against the real API.

## BL-003 — Gaps left after "core flows work" (2026-12-31)

Found while fixing chat streaming, the approval gate, the Plan tab and error reporting.
None blocks the five-person beta; each is real.

- **iOS does not use the new server truth.** The iPhone app does not read
  `block.pending_edit`, has no week view, and still pages messages from the start. Its
  stream reader is line-based, so the framing change does not affect it. Not built or run
  since these changes (needs a Mac).
- **Replies are not streamed as they are written.** The server sends the text in chunks
  after the whole turn has finished, so the athlete waits with no progress. Done looks
  like: forward the model's deltas as they arrive.
- **No timeout or cancel on a chat turn.** If a request never settles, that Block shows
  "replying…" until the app is reloaded (`apps/desktop/src/lib/chat-turns.ts`).
- **Accept pressed while the coach is mid-reply.** The accepted change is kept, but if
  that reply stacked a further edit on the old proposal, the coach says a change is
  staged that is already void. Done looks like: re-base the stacked edit, or have the
  coach told it was dropped.
- **Chat history shows the newest 100 messages only.** There is no "load earlier".
- **Approval notices are per pane, not per change.** An undismissed "that didn't go
  through" notice can sit above a later, different proposal.
- **The desktop app has not been exercised on screen.** Sign-in goes through Clerk's
  hosted page, so the screens are covered by component tests and a client-to-server
  end-to-end test (`apps/desktop/src/lib/live-api.e2e.test.ts` against
  `apps/api/e2e/serve_fake.py`), not by a person clicking through it.

## BL-004 — What the first live coach test showed (2026-12-31)

`apps/api/e2e/live_coach.py` runs the real model against four made-up athletes. First
run: 19 of 23 checks passed for about $0.38, then the Anthropic account ran out of
credit, so the decline-in-chat path has **never been run against the real model**.

- **Worked with the real model:** model choice (hybrid / novice / marathon), injury
  restrictions (a back injury removed squat and deadlift loading), training days,
  mileage passed through, the marathon peak-mileage guard (refused 45, the coach retried
  within range), propose → unrelated question → "yes" commits.
- **The coach invented a max.** Asked to swap to trap bar, it wrote "My deadlift 1RM for
  the trap bar is 315 lb" itself and built the swap on it. `swap_lift` now refuses
  `new_est_1rm` unless the athlete's profile or typed messages contain a load. The
  guard is tested with a scripted coach only — re-run the live test to confirm the real
  model recovers sensibly from the refusal.
- **Minor:** the novice plan's goal text said "learn barbell … patterns" for an athlete
  with no barbell; the exercises themselves were all dumbbell/bodyweight.
- Two of the four failures were checks that were too strict (the coach may omit
  `days_per_week`, the server reads it from the profile); the script has been corrected.

**Second run, same day, after credit was added (about $0.51 in total):**

- Three drafting scenarios: 10 of 10 checks passed.
- Approval scenario, first attempt: the coach did **not** invent a number this time. It
  asked "have you tested a trap bar max?" before staging anything, and held that line
  across turns. Several checks failed only because the script assumed the swap would be
  staged on the first message.
- Approval scenario, re-run with unambiguous requests: **13 of 13** — propose, hold while
  answering an unrelated question, commit on "yes", propose a second change, **discard on
  "no"** (the path that had never been exercised), plan unchanged after declining.
- Still unverified live: the `swap_lift` refusal itself (the model behaved, so the guard
  never fired).

## BL-005 — Gaps left after "safe to share", part 1 (2026-12-31)

Spend limits, logging and input limits are in (ADR-015). Not yet done or deliberately
left:

- **Account deletion** (endpoint + Settings button + deleting the sign-in account).
- **Privacy policy, terms and health disclaimer** pages.
- **Production sign-in instance** (needs a domain and dashboard access).
- **One worker only.** Reservation lock and rate-limit storage are in-process
  (ADR-015). Fix before scaling out.
- **No conversation trimming.** Every turn re-sends the whole conversation.
- **Error text can still quote data.** Database errors no longer print their values,
  and error reports exclude request bodies and local variables — but a validation
  error raised deep in the planner can quote a fragment of the value it rejected, and
  Postgres can quote a row in its own error detail. Both reach only the server log.
- **A 422 for an over-long field shows a generic message** in the desktop app; the
  inputs now stop typing at the limit, so this needs a hand-made request to see.
- **`swap_lift`'s "did the athlete give a number" check is coarse** — any plausible
  weight typed in the conversation satisfies it. The approval summary still shows the
  number before anything is applied.
- **A request dropped before the reply begins leaves its budget set aside for 15
  minutes** (nothing is spent). Doing that twice in a row shows the athlete "still
  working on your last message" until it expires. Only self-inflicted.
- **iOS profile screen is incomplete**: it has no injuries or running-volume fields and
  hides save errors (`try?`). The server no longer erases what it does not send, but
  the screen needs finishing before iOS joins a beta.

