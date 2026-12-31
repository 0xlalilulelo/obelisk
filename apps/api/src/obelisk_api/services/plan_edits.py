"""The approval gate's memory: the one plan change awaiting the athlete's answer.

The agent's in-memory ``Block`` is rebuilt on every request, so a change staged in
one chat turn has to be carried to the next through the ``plan_edits`` table.
This module loads that staged change before a turn and reconciles it afterwards.

Two invariants keep an unapproved or outdated change from ever reaching the plan:

* **At most one staged edit per Block.** Anything else is resolved as superseded.
* **A staged edit is only valid for the plan it was built on.** Each edit records a
  fingerprint of that plan (``base``); if the stored plan has changed since, or the
  edit predates fingerprints, it is void — never offered, restored or applied.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from obelisk_api.agent.block import Block as AgentBlock
from obelisk_api.db import models as orm
from obelisk_api.domain.models import CyclePlan
from obelisk_api.services.diff import compute_plan_diff, format_diff

_NOTHING_STAGED = (
    "PLAN STATE (from the app, authoritative): No change is staged. The stored plan is "
    "the committed one — any earlier proposal has already been accepted or rejected in "
    "the app. Call get_plan_json if you need to see the current plan."
)


def _read(plan: CyclePlan | dict[str, Any] | None) -> CyclePlan | None:
    """The plan as a model, or None when it is missing or cannot be read."""
    if plan is None or isinstance(plan, CyclePlan):
        return plan
    try:
        return CyclePlan.model_validate(plan)
    except ValidationError:
        return None


def fingerprint(plan: CyclePlan | dict[str, Any] | None) -> str | None:
    """Stable identity of a plan's content, independent of how it was stored.
    None for a missing or unreadable plan, which therefore matches nothing."""
    model = _read(plan)
    if model is None:
        return None
    canonical = json.dumps(model.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_valid_for(edit: orm.PlanEdit, plan_fingerprint: str | None) -> bool:
    """True when ``edit`` is still staged, was built on the plan with this fingerprint,
    and holds a plan that can actually be applied."""
    payload = edit.payload or {}
    return bool(
        edit.staged
        and plan_fingerprint is not None
        and payload.get("base") == plan_fingerprint
        and _read(payload.get("pending_plan")) is not None
    )


def resolve(edit: orm.PlanEdit, *, committed: bool) -> None:
    edit.staged = False
    if committed:
        edit.committed_at = datetime.now(UTC)


def _staged_rows(db: Session, block_id: object) -> list[orm.PlanEdit]:
    rows = db.scalars(
        select(orm.PlanEdit).where(orm.PlanEdit.block_id == block_id, orm.PlanEdit.staged)
    ).all()
    return sorted(rows, key=lambda edit: edit.created_at, reverse=True)


def current_edit(db: Session, db_block: orm.Block) -> orm.PlanEdit | None:
    """The single change awaiting approval, after voiding every stale staged row
    (superseded, built on an older plan, or left over from before fingerprints)."""
    base = fingerprint(db_block.plan_json)
    current: orm.PlanEdit | None = None
    for edit in _staged_rows(db, db_block.id):
        if current is None and is_valid_for(edit, base):
            current = edit
        else:
            resolve(edit, committed=False)
    return current


def restore_pending(agent_block: AgentBlock, edit: orm.PlanEdit | None) -> None:
    """Give the agent back the change it staged in an earlier turn."""
    if edit is None or agent_block.current_plan is None:
        return
    pending = CyclePlan.model_validate(edit.payload["pending_plan"])
    agent_block.pending_plan = pending
    agent_block.last_diff = compute_plan_diff(agent_block.current_plan, pending)


def state_note(agent_block: AgentBlock) -> str | None:
    """What the coach must know about the approval gate before it answers."""
    if agent_block.current_plan is None:
        return None
    if agent_block.pending_plan is None or agent_block.last_diff is None:
        return _NOTHING_STAGED
    return (
        "PLAN STATE (from the app, authoritative): a change is staged and awaiting the "
        "athlete's approval. It is NOT in the plan yet.\n"
        f"{format_diff(agent_block.last_diff)}\n"
        "If the athlete approves it in this message, call commit_plan_update. If they "
        "decline, call discard_plan_update. Further edits stack on top of the staged change."
    )


def reconcile(
    db: Session, block_id: object, previous: orm.PlanEdit | None, agent_block: AgentBlock
) -> orm.PlanEdit | None:
    """Bring the edit log in line with what the agent did this turn.

    ``agent_block.gate_events`` lists, in order, each time the agent committed,
    discarded or redrafted. The earlier staged change reached the plan only if the
    first of those was a commit (later edits stack on it, so a commit includes it).

    Returns the newly staged edit when this turn produced or changed one, else
    ``None`` (nothing staged, or the earlier staged change is still waiting).
    """
    events = agent_block.gate_events
    pending = agent_block.pending_plan

    untouched = (
        previous is not None
        and not events
        and pending is not None
        and CyclePlan.model_validate(previous.payload["pending_plan"]) == pending
    )
    if untouched:
        return None  # still awaiting an answer
    if previous is not None:
        resolve(previous, committed=events[:1] == ["commit"])
    if pending is None or agent_block.last_diff is None or agent_block.current_plan is None:
        return None

    diff = agent_block.last_diff
    new_edit = orm.PlanEdit(
        block_id=block_id,
        edit_type=diff.summary[:120],
        payload={
            "diff": format_diff(diff),
            "pending_plan": pending.model_dump(mode="json"),
            "base": fingerprint(agent_block.current_plan),
        },
        staged=True,
    )
    db.add(new_edit)
    db.flush()
    return new_edit
