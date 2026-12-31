"""Block routes: create (planner), read, plan, chat (SSE), messages, edits, artifact."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

from anthropic import Anthropic
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse
from starlette.concurrency import run_in_threadpool

from obelisk_api.auth.clerk import require_user
from obelisk_api.config import get_settings
from obelisk_api.db.base import get_db
from obelisk_api.db.models import (
    AthleteProfile,
    Block,
    Message,
    PlanEdit,
    User,
)
from obelisk_api.deps import get_anthropic_client
from obelisk_api.domain.models import CyclePlan
from obelisk_api.domain.schemas import (
    ArtifactUrlOut,
    BlockCreateIn,
    BlockOut,
    BlockSummaryOut,
    ChatIn,
    LoggedSetOut,
    MessageOut,
    MessagePage,
    PlanEditOut,
    PlanOut,
    PrescribedExerciseOut,
    PrescribedSetOut,
    SessionOut,
    WeekDayOut,
    WeekOut,
)
from obelisk_api.ratelimit import limiter
from obelisk_api.services import analytics, orchestrator, plan_edits, storage, usage
from obelisk_api.services.logbook import prior_actuals
from obelisk_api.services.session import PrescribedExercise, expand_session, expand_week
from obelisk_api.tools.registry import _plan_summary

router = APIRouter(prefix="/blocks", tags=["blocks"])
logger = logging.getLogger(__name__)

_TURN_FAILED = (
    "The coach couldn't finish that reply, so nothing was changed. Please try again in a " "moment."
)


def _profile_or_404(db: Session, user: User) -> AthleteProfile:
    profile = db.scalar(select(AthleteProfile).where(AthleteProfile.user_id == user.id))
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Create an athlete profile before creating a Block.",
        )
    return profile


def _owned_block(db: Session, user: User, block_id: uuid.UUID) -> Block:
    block = db.scalar(
        select(Block)
        .join(AthleteProfile, Block.athlete_id == AthleteProfile.id)
        .where(Block.id == block_id, AthleteProfile.user_id == user.id)
    )
    if block is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Block not found")
    return block


def _reserve_turn(db: Session, user: User, kind: str) -> uuid.UUID:
    """Set aside the budget for one coach turn, or refuse (429) before anything is spent."""
    try:
        return usage.reserve(db, user.id, kind)
    except usage.LimitReachedError as limit:
        logger.warning("spend limit reached scope=%s user=%s", limit.scope, user.id)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=limit.message,
            headers={"Retry-After": str(limit.retry_after_s)},
        ) from limit


def _settle_failed_turn(db: Session, reservation_id: uuid.UUID, spend: usage.Spend | None) -> None:
    """After rolling back a failed turn: charge what it really spent, or free the
    budget if no paid call was made. ``None`` (cost unknown) leaves the reservation
    counting until it expires. If even this fails the reservation simply stays, which
    over-counts rather than loses the spend."""
    try:
        usage.settle(db, reservation_id, spend)
        db.commit()
    except Exception:
        logger.exception("could not settle the cost of a failed turn (%s)", reservation_id)
        db.rollback()


def _spend_of(exc: BaseException, kind: str) -> usage.Spend:
    """What a failed turn cost: carried by ``TurnFailedError``; anything raised before
    the coach was set up made no paid call."""
    if isinstance(exc, orchestrator.TurnFailedError):
        return exc.spend
    return usage.Spend(kind=kind, model="", tokens_in=0, tokens_out=0, cost_usd=0.0)


@router.post("", response_model=BlockOut, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/hour")
def create_block(
    request: Request,
    payload: BlockCreateIn,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
    client: Anthropic = Depends(get_anthropic_client),
) -> Block:
    profile = _profile_or_404(db, user)
    if profile.bodyweight_lb is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Profile needs a bodyweight before the coach can plan.",
        )
    user_id = user.id
    reservation = _reserve_turn(db, user, "block_creation")
    paid: usage.Spend | None = None
    try:
        block = orchestrator.create_block(
            db, profile, payload.name, payload.goal, client, payload.program_model, reservation
        )
        paid = usage.settled_spend(db, reservation)
        db.commit()  # here, not at the end of the request: a failure must still be charged
    except Exception as exc:
        logger.exception("block creation failed for user %s", user_id)
        db.rollback()
        spent = exc.spend if isinstance(exc, orchestrator.TurnFailedError) else paid
        _settle_failed_turn(db, reservation, spent)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_TURN_FAILED
        ) from exc
    analytics.capture(
        str(user.id),
        "block_created",
        {"program_model": block.program_model, "goal_text_length": len(payload.goal)},
    )
    return block


@router.get("", response_model=list[BlockSummaryOut])
def list_blocks(
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> list[Block]:
    rows = db.scalars(
        select(Block)
        .join(AthleteProfile, Block.athlete_id == AthleteProfile.id)
        .where(AthleteProfile.user_id == user.id)
        .order_by(Block.created_at.desc())
    ).all()
    return list(rows)


@router.get("/{block_id}", response_model=BlockOut)
def get_block(
    block_id: uuid.UUID,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> Block:
    return _owned_block(db, user, block_id)


@router.get("/{block_id}/plan", response_model=PlanOut)
def get_plan(
    block_id: uuid.UUID,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> PlanOut:
    block = _owned_block(db, user, block_id)
    if not block.plan_json:
        return PlanOut(plan=None, summary="No plan yet.")
    plan = CyclePlan.model_validate(block.plan_json)
    return PlanOut(plan=block.plan_json, summary=_plan_summary(plan))


def _exercise_out(
    ex: PrescribedExercise, prior: list[dict[str, Any]] | None = None
) -> PrescribedExerciseOut:
    return PrescribedExerciseOut(
        label=ex.label,
        kind=ex.kind,
        lift_key=ex.lift_key,
        note=ex.note,
        rest_default_sec=ex.rest_default_sec,
        sets=[
            PrescribedSetOut(
                set_index=s.set_index, pct=s.pct, reps=s.reps, amrap=s.amrap, weight_lb=s.weight_lb
            )
            for s in ex.sets
        ],
        prior_sets=[LoggedSetOut(**p) for p in (prior or [])],
    )


@router.get("/{block_id}/weeks/{global_week}", response_model=WeekOut)
@limiter.limit("120/minute")
def get_week(
    request: Request,
    block_id: uuid.UUID,
    global_week: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> WeekOut:
    """One week of the plan, every day expanded to concrete sets, reps and weights."""
    block = _owned_block(db, user, block_id)
    if not block.plan_json:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Block has no plan yet")
    plan = CyclePlan.model_validate(block.plan_json)
    try:
        week = expand_week(plan, global_week)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return WeekOut(
        block_id=block.id,
        global_week=week.global_week,
        total_weeks=week.total_weeks,
        week_in_wave=week.week_in_wave,
        wave_num=week.wave_num,
        phase=week.phase,
        label=week.label,
        is_deload=week.is_deload,
        days=[
            WeekDayOut(
                day=day.day,
                session_title=day.session_title,
                is_rest_day=day.is_rest_day,
                exercises=[_exercise_out(ex) for ex in day.exercises],
            )
            for day in week.days
        ],
    )


@router.get("/{block_id}/sessions/{session_date}", response_model=SessionOut)
@limiter.limit("120/minute")
def get_session(
    request: Request,
    block_id: uuid.UUID,
    session_date: date,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> SessionOut:
    """The prescribed session for a calendar date, with each exercise's prior
    actuals attached for one-tap pre-fill (PRD §2.1)."""
    block = _owned_block(db, user, block_id)
    if not block.plan_json:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Block has no plan yet")
    if block.start_date is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Block has no start date")
    plan = CyclePlan.model_validate(block.plan_json)
    session = expand_session(plan, str(block.id), block.start_date, session_date)

    exercises_out = [
        _exercise_out(
            ex,
            (
                prior_actuals(db, block.athlete_id, ex.lift_key, ex.label, session_date)
                if ex.sets
                else []
            ),
        )
        for ex in session.exercises
    ]

    return SessionOut(
        block_id=block.id,
        date=session.date,
        global_week=session.global_week,
        week_in_wave=session.week_in_wave,
        wave_num=session.wave_num,
        day=session.day,
        session_title=session.session_title,
        is_rest_day=session.is_rest_day,
        exercises=exercises_out,
    )


@router.get("/{block_id}/messages", response_model=MessagePage)
def get_messages(
    block_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    latest: bool = Query(
        default=False,
        description="Return the newest `limit` messages (oldest first) instead of a page "
        "from `offset`. What a chat view wants: the end of the conversation.",
    ),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> MessagePage:
    block = _owned_block(db, user, block_id)
    if block.conversation is None:
        return MessagePage(messages=[], total=0, limit=limit, offset=offset)
    conv_id = block.conversation.id
    total = db.scalar(
        select(func.count()).select_from(Message).where(Message.conversation_id == conv_id)
    )
    if latest:
        offset = max((total or 0) - limit, 0)
    rows = db.scalars(
        select(Message)
        .where(Message.conversation_id == conv_id)
        .order_by(Message.created_at.asc())
        .offset(offset)
        .limit(limit)
    ).all()
    return MessagePage(
        messages=[MessageOut.model_validate(r) for r in rows],
        total=total or 0,
        limit=limit,
        offset=offset,
    )


def _chunk_text(text: str, words_per_chunk: int = 6) -> list[str]:
    """Split assistant text into chunks for a token-stream feel (ADR-006)."""
    words = text.split(" ")
    return [
        " ".join(words[i : i + words_per_chunk]) + (" " if i + words_per_chunk < len(words) else "")
        for i in range(0, len(words), words_per_chunk)
    ]


@router.post("/{block_id}/chat")
@limiter.limit("20/minute")
async def chat(
    request: Request,
    block_id: uuid.UUID,
    payload: ChatIn,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
    client: Anthropic = Depends(get_anthropic_client),
) -> EventSourceResponse:
    """Append a user message, run the agent loop, stream the response over SSE."""
    block = _owned_block(db, user, block_id)
    reservation = _reserve_turn(db, user, "chat")
    _adapt_words = ("swap", "change", "adapt", "replace", "adjust", "lighter", "heavier")
    analytics.capture(
        str(user.id),
        "chat_message_sent",
        {
            "is_adapt_request": any(w in payload.message.lower() for w in _adapt_words),
            "tokens_in_estimate": len(payload.message) // 4,
        },
    )

    async def event_gen() -> AsyncIterator[dict[str, Any]]:
        try:
            yield {"event": "open", "data": json.dumps({"block_id": str(block_id)})}
        except BaseException as gone:
            # The client left before the turn started: nothing was spent, free the budget.
            _settle_failed_turn(db, reservation, _spend_of(gone, "chat"))
            raise
        try:
            result = await run_in_threadpool(
                orchestrator.run_turn, db, block, payload.message, client, "chat", reservation
            )
        except Exception as exc:
            # Keep the cause in the server log; the athlete gets a plain message. Roll
            # back so a failed turn leaves nothing half-written.
            logger.exception("chat turn failed for block %s", block_id)
            db.rollback()
            _settle_failed_turn(db, reservation, _spend_of(exc, "chat"))
            yield {"event": "error", "data": json.dumps({"message": _TURN_FAILED})}
            return
        # Make the turn durable BEFORE telling the client anything, so the refetch it
        # does on `done` can never read the state from before this turn.
        try:
            db.commit()
        except Exception:
            logger.exception("could not save chat turn for block %s", block_id)
            db.rollback()
            # The reply was paid for even though it could not be saved.
            paid = usage.Spend(
                kind="chat",
                model=get_settings().obelisk_model,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cost_usd=result.cost_usd,
            )
            _settle_failed_turn(db, reservation, paid)
            yield {"event": "error", "data": json.dumps({"message": _TURN_FAILED})}
            return
        for name in result.tool_names:
            yield {"event": "tool_use", "data": json.dumps({"name": name})}
        for chunk in _chunk_text(result.final_text):
            yield {"event": "token", "data": json.dumps({"text": chunk})}
        if result.staged_edit_id is not None:
            yield {
                "event": "plan_edit",
                "data": json.dumps(
                    {"edit_id": str(result.staged_edit_id), "diff": result.diff_text}
                ),
            }
        yield {
            "event": "done",
            "data": json.dumps(
                {
                    "message_id": (
                        str(result.assistant_message_id) if result.assistant_message_id else None
                    ),
                    "cost_usd": result.cost_usd,
                    "tokens_in": result.tokens_in,
                    "tokens_out": result.tokens_out,
                    "latency_ms": result.latency_ms,
                }
            ),
        }

    # LF framing: the simplest thing for every client to parse (the spec allows it).
    return EventSourceResponse(event_gen(), sep="\n")


_EDIT_GONE = (
    "That change is no longer waiting for approval — it was already accepted, declined or "
    "replaced. Your plan was not changed just now."
)


def _current_edit_or_409(db: Session, block: Block, edit_id: uuid.UUID) -> PlanEdit:
    """The edit the athlete is answering, only if it is THE change awaiting approval
    for the plan as it stands. Anything stale is voided and refused."""
    edit = db.scalar(select(PlanEdit).where(PlanEdit.id == edit_id, PlanEdit.block_id == block.id))
    if edit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Edit not found")
    current = plan_edits.current_edit(db, block)
    if current is None or current.id != edit.id:
        db.commit()  # keep the stale rows voided even though this request is refused
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_EDIT_GONE)
    return current


@router.post("/{block_id}/edits/{edit_id}/commit", response_model=BlockOut)
def commit_edit(
    block_id: uuid.UUID,
    edit_id: uuid.UUID,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> Block:
    block = _owned_block(db, user, block_id)
    edit = _current_edit_or_409(db, block, edit_id)
    pending = edit.payload["pending_plan"]
    block.plan_json = pending
    block.program_model = CyclePlan.model_validate(pending).program_model
    plan_edits.resolve(edit, committed=True)
    db.flush()
    return block


@router.post("/{block_id}/edits/{edit_id}/reject", response_model=PlanEditOut)
def reject_edit(
    block_id: uuid.UUID,
    edit_id: uuid.UUID,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> PlanEdit:
    block = _owned_block(db, user, block_id)
    edit = _current_edit_or_409(db, block, edit_id)
    plan_edits.resolve(edit, committed=False)  # plan_json unchanged
    db.flush()
    return edit


@router.get("/{block_id}/artifact/{kind}", response_model=ArtifactUrlOut)
def get_artifact(
    block_id: uuid.UUID,
    kind: str,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
) -> ArtifactUrlOut:
    block = _owned_block(db, user, block_id)
    if not block.plan_json:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No artifact yet")
    return ArtifactUrlOut(
        kind=kind, url=storage.presigned_artifact_url(str(block.id), kind), version=1
    )
