"""Bridge between Postgres persistence and the validated in-memory agent (ADR-005).

Hydrate an agent ``Block`` from DB rows → run the validated tool-use loop → persist
the new messages (with per-turn cost), the updated ``plan_json``, and any staged
``PlanEdit``. The agent loop itself is untouched; this module is the only new seam.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from anthropic import Anthropic
from sqlalchemy.orm import Session

from obelisk_api.agent.block import Block as AgentBlock
from obelisk_api.agent.cost_tracker import CostTracker
from obelisk_api.agent.loop import BlockCoach
from obelisk_api.agent.system_prompt import build_system_prompt
from obelisk_api.config import get_settings
from obelisk_api.db import models as orm
from obelisk_api.domain.models import Athlete, CyclePlan, EstimatedOneRepMax
from obelisk_api.services import plan_edits, usage

logger = logging.getLogger(__name__)

_NEW_BLOCK_PROMPT = (
    "Create my training cycle. Goal: {goal}\n\n"
    "Choose the program model that fits me, draft the plan with the tool, then explain "
    "— concisely — the structure. For each major decision cite both the Advisor Brief "
    "principle and the specific baseline number of mine that drives it."
)

_CEILING_HINT = (
    "This reply reached the usage limit for a single message, so I stopped there. "
    "Send another message to continue."
)

_1RM_FIELDS = set(EstimatedOneRepMax.model_fields)


@dataclass
class TurnResult:
    final_text: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int
    tool_names: list[str] = field(default_factory=list)
    assistant_message_id: Any = None
    staged_edit_id: Any = None
    diff_text: str | None = None


def profile_to_athlete(profile: orm.AthleteProfile) -> Athlete:
    """Map a persisted profile into the agent's domain ``Athlete``."""
    rm = {k: v for k, v in (profile.estimated_1rm or {}).items() if k in _1RM_FIELDS}
    data: dict[str, Any] = {
        "name": profile.name,
        "age": profile.age,
        "bodyweight_lb": profile.bodyweight_lb if profile.bodyweight_lb is not None else 0.0,
        "height_in": profile.height_in,
        "resting_hr_bpm": profile.resting_hr_bpm,
        "sex": profile.sex,
        "estimated_1rm": EstimatedOneRepMax(**rm) if rm else None,
        "rep_max_known": profile.rep_max_known,
        "primary_goals": list(profile.primary_goals or []),
        "equipment": profile.equipment,
        "days_per_week": profile.days_per_week,
        "injuries": [
            (inj.get("description") if isinstance(inj, dict) else str(inj))
            for inj in (profile.injuries or [])
        ],
    }
    if profile.maf_data:
        data.update(profile.maf_data)
    return Athlete.model_validate(data)


def _ensure_conversation(db: Session, db_block: orm.Block) -> orm.Conversation:
    if db_block.conversation is None:
        conv = orm.Conversation(block_id=db_block.id)
        db.add(conv)
        db.flush()
        db_block.conversation = conv
    return db_block.conversation


def _prior_messages(conv: orm.Conversation) -> list[dict[str, Any]]:
    ordered = sorted(conv.messages, key=lambda m: m.created_at)
    return [{"role": m.role, "content": m.content} for m in ordered]


def _as_utc(stamp: datetime) -> datetime:
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _persist_messages(
    db: Session,
    conv: orm.Conversation,
    new_messages: list[dict[str, Any]],
    *,
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    latency_ms: int,
) -> Any:
    """Persist a turn's messages in order; attach cost to the final assistant row."""
    # Strictly after everything already saved: a coarse clock (Windows ticks ~15 ms)
    # must never interleave two turns' messages.
    earlier = [_as_utc(m.created_at) for m in conv.messages if m.created_at is not None]
    base = max([datetime.now(UTC), *(stamp + timedelta(microseconds=1) for stamp in earlier)])
    last_assistant_idx = max(
        (i for i, m in enumerate(new_messages) if m.get("role") == "assistant"),
        default=len(new_messages) - 1,
    )
    assistant_id = None
    for i, msg in enumerate(new_messages):
        is_cost_row = i == last_assistant_idx
        row = orm.Message(
            conversation_id=conv.id,
            role=str(msg.get("role", "assistant")),
            content=msg.get("content"),
            tokens_in=tokens_in if is_cost_row else None,
            tokens_out=tokens_out if is_cost_row else None,
            cost_usd=cost_usd if is_cost_row else None,
            latency_ms=latency_ms if is_cost_row else None,
            created_at=base + timedelta(microseconds=i),
        )
        db.add(row)
        db.flush()
        if is_cost_row:
            assistant_id = row.id
    return assistant_id


def _tool_names(new_messages: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for msg in new_messages:
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    names.append(str(block.get("name")))
    return names


class TurnFailedError(Exception):
    """A turn failed — possibly after paid model calls. ``spend`` is what it cost, so
    the caller can still charge it to the athlete's limits after rolling back."""

    def __init__(self, spend: usage.Spend) -> None:
        super().__init__("coach turn failed")
        self.spend = spend


def _spend(coach: BlockCoach, kind: str, model: str) -> usage.Spend:
    return usage.Spend(
        kind=kind,
        model=model,
        tokens_in=coach.tracker.total_input_tokens,
        tokens_out=coach.tracker.total_output_tokens,
        cost_usd=coach.tracker.total_usd,
    )


def run_turn(
    db: Session,
    db_block: orm.Block,
    user_text: str,
    client: Anthropic,
    kind: str = "chat",
    reservation_id: uuid.UUID | None = None,
) -> TurnResult:
    """Run one agent turn against a Block, persisting messages + plan + staged edits.

    Raises ``TurnFailedError`` carrying what the turn spent (nothing, if it failed
    before the coach was set up). A successful turn goes into the usage ledger here: it settles
    ``reservation_id`` when the caller set budget aside, else it is simply recorded."""
    settings = get_settings()
    started = _Started()
    try:
        result = _run_turn(db, db_block, user_text, client, reservation_id, kind, started)
    except Exception as exc:
        # Before the coach exists nothing has been paid for; after, charge what it used.
        spent = (
            _spend(started.coach, kind, settings.obelisk_model)
            if started.coach is not None
            else usage.Spend(kind, settings.obelisk_model, 0, 0, 0.0)
        )
        raise TurnFailedError(spent) from exc
    # Sizes and costs only — never what was said.
    logger.info(
        "coach turn kind=%s user=%s block=%s cost_usd=%.4f tokens_in=%d tokens_out=%d "
        "latency_ms=%d tools=%s",
        kind,
        db_block.athlete.user_id,
        db_block.id,
        result.cost_usd,
        result.tokens_in,
        result.tokens_out,
        result.latency_ms,
        ",".join(result.tool_names) or "-",
    )
    return result


@dataclass
class _Started:
    """Lets ``run_turn`` see the coach (and so the spend) of a turn that then failed."""

    coach: BlockCoach | None = None


def _run_turn(
    db: Session,
    db_block: orm.Block,
    user_text: str,
    client: Anthropic,
    reservation_id: uuid.UUID | None,
    kind: str,
    started: _Started,
) -> TurnResult:
    settings = get_settings()
    athlete = profile_to_athlete(db_block.athlete)
    conv = _ensure_conversation(db, db_block)
    prior = _prior_messages(conv)

    current_plan = CyclePlan.model_validate(db_block.plan_json) if db_block.plan_json else None
    agent_block = AgentBlock(
        block_id=str(db_block.id),
        model=settings.obelisk_model,
        athlete=athlete,
        name=db_block.name,
        current_plan=current_plan,
        messages=list(prior),
    )
    # In the API we persist to Postgres, not JSON files — neutralize file writes.
    agent_block.save = lambda: None  # type: ignore[method-assign]
    # A change staged in an earlier turn is still waiting: hand it back to the agent.
    previous_edit = plan_edits.current_edit(db, db_block)
    plan_edits.restore_pending(agent_block, previous_edit)

    coach = started.coach = BlockCoach(
        block=agent_block,
        client=client,
        system_prompt=build_system_prompt(athlete),
        tracker=CostTracker(model=settings.obelisk_model),
        max_cost_usd=settings.max_cost_usd,
        context_note=plan_edits.state_note(agent_block),
        ceiling_hint=_CEILING_HINT,
    )
    result = _complete_turn(db, db_block, conv, coach, current_plan, previous_edit, user_text)
    spend = _spend(coach, kind, settings.obelisk_model)
    if reservation_id is not None:
        usage.settle(db, reservation_id, spend)
    else:
        usage.record(db, db_block.athlete.user_id, spend)
    return result


def _complete_turn(
    db: Session,
    db_block: orm.Block,
    conv: orm.Conversation,
    coach: BlockCoach,
    current_plan: CyclePlan | None,
    previous_edit: orm.PlanEdit | None,
    user_text: str,
) -> TurnResult:
    """Talk to the model, then save what the turn produced."""
    agent_block = coach.block
    prior_len = len(agent_block.messages)
    final_text = coach.send(user_text)
    new_messages = agent_block.messages[prior_len:]

    tokens_in = coach.tracker.total_input_tokens
    tokens_out = coach.tracker.total_output_tokens
    cost_usd = coach.tracker.total_usd
    latency_ms = int(coach.tracker.max_latency_s * 1000)

    assistant_id = _persist_messages(
        db,
        conv,
        new_messages,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
    )

    # Write the plan only when the agent actually changed it, so a turn that merely
    # talks can never overwrite a change accepted in the app while it was running.
    if agent_block.current_plan is not None and agent_block.current_plan != current_plan:
        db_block.plan_json = agent_block.current_plan.model_dump(mode="json")
        db_block.program_model = agent_block.current_plan.program_model

    # Carry the approval gate across turns: resolve what the agent committed or
    # discarded, and record anything newly staged as an event-sourced PlanEdit row.
    new_edit = plan_edits.reconcile(db, db_block.id, previous_edit, agent_block)
    return TurnResult(
        final_text=final_text,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        tool_names=_tool_names(new_messages),
        assistant_message_id=assistant_id,
        staged_edit_id=new_edit.id if new_edit is not None else None,
        diff_text=new_edit.payload["diff"] if new_edit is not None else None,
    )


def create_block(
    db: Session,
    profile: orm.AthleteProfile,
    name: str,
    goal: str,
    client: Anthropic,
    program_model: str | None = None,
    reservation_id: uuid.UUID | None = None,
) -> orm.Block:
    """Create a Block and run the planner turn so plan_json is populated."""
    db_block = orm.Block(
        athlete_id=profile.id,
        name=name,
        goal=goal,
        program_model=program_model or "hybrid_531",
        phase="active",
        start_date=date.today(),
    )
    db.add(db_block)
    db.flush()
    db_block.athlete = profile

    run_turn(
        db,
        db_block,
        _NEW_BLOCK_PROMPT.format(goal=goal),
        client,
        kind="block_creation",
        reservation_id=reservation_id,
    )

    # Derive end_date from the drafted plan's length (waves × 4 weeks).
    if db_block.plan_json:
        plan = CyclePlan.model_validate(db_block.plan_json)
        total_weeks = max(len(plan.waves) * 4, 1)
        db_block.end_date = date.today() + timedelta(weeks=total_weeks)
    return db_block
