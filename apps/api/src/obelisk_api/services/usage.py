"""What the coach costs, per athlete — and the limits that keep it affordable.

Every coach reply is paid for by the host. Each turn is written to ``usage_events``,
a ledger that outlives the conversation it paid for (deleting a Block or an account
does not refund it).

A turn's budget is **set aside before it starts** (``reserve``) and corrected to the
real cost when it ends (``settle``). Checking only what has already been paid would
let many requests sent at once all pass the check and overshoot the limit together;
a turn that crashes also leaves its reservation behind, so spend is never lost.

Days and months are UTC calendar periods. A limit of 0 is off.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from obelisk_api.config import get_settings
from obelisk_api.db.models import UsageEvent

_DAY_MESSAGE = (
    "You've reached today's coaching limit. It resets at midnight UTC — your plan and "
    "everything you've logged are still here."
)
_MONTH_MESSAGE = (
    "You've reached this month's coaching limit. It resets on the 1st — your plan and "
    "everything you've logged are still here."
)
_SERVICE_MESSAGE = "The coach is at capacity for today. Please try again tomorrow."
_BUSY_MESSAGE = (
    "The coach is still working on your last message. Send this again once it has answered."
)
_SERVICE_BUSY_MESSAGE = "The coach is busy right now. Please try again in a minute."
_BUSY_RETRY_S = 30
# No turn runs this long. A reservation older than this belongs to a turn that never
# finished (the server restarted under it); it stops counting, which gives up at most
# one reply's worth of accounting rather than locking the athlete out for the day.
RESERVATION_TTL = timedelta(minutes=15)

# Check-then-reserve must not interleave between requests. One process serves the API
# (see infra/Dockerfile); with several workers this narrows the race to milliseconds
# rather than closing it — move to a database lock before scaling out.
_RESERVE_LOCK = threading.Lock()


@dataclass(frozen=True)
class Spend:
    """What one turn cost."""

    kind: str  # "chat" | "block_creation"
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float


class LimitReachedError(Exception):
    """A spend limit is already used up; nothing further may be spent until it resets."""

    def __init__(self, scope: str, message: str, retry_after_s: int) -> None:
        super().__init__(message)
        self.scope = scope  # "day" | "month" | "service"
        self.message = message
        self.retry_after_s = retry_after_s


def _used(spend: Spend) -> bool:
    return spend.cost_usd > 0 or spend.tokens_in > 0 or spend.tokens_out > 0


def record(db: Session, user_id: uuid.UUID | None, spend: Spend) -> None:
    """Add a finished turn to the ledger. Turns that made no paid call are not recorded."""
    if not _used(spend):
        return
    db.add(
        UsageEvent(
            user_id=user_id,
            kind=spend.kind,
            model=spend.model,
            tokens_in=spend.tokens_in,
            tokens_out=spend.tokens_out,
            cost_usd=spend.cost_usd,
            pending=False,
            created_at=datetime.now(UTC),
        )
    )
    db.flush()


def reserve(db: Session, user_id: uuid.UUID, kind: str) -> uuid.UUID:
    """Set aside the budget for one turn, or raise ``LimitReachedError``.

    Commits, so the reservation is visible to every other request at once and survives
    whatever happens to this one. Returns the id to pass to ``settle``."""
    settings = get_settings()
    with _RESERVE_LOCK:
        check(db, user_id)
        event = UsageEvent(
            user_id=user_id,
            kind=kind,
            model=settings.obelisk_model,
            cost_usd=max(settings.max_cost_usd, 0.0),
            pending=True,
            created_at=datetime.now(UTC),
        )
        db.add(event)
        db.commit()
        return event.id


def settle(db: Session, reservation_id: uuid.UUID, spend: Spend | None) -> None:
    """Replace a reservation with what the turn really cost; a spend that made no paid
    call frees it. ``None`` means the cost is unknown: the reservation is left to
    expire, so it keeps counting for now. The caller commits."""
    event = db.get(UsageEvent, reservation_id)
    if event is None or spend is None:
        return
    if not _used(spend):
        db.delete(event)
    else:
        event.pending = False
        event.model = spend.model
        event.tokens_in = spend.tokens_in
        event.tokens_out = spend.tokens_out
        event.cost_usd = spend.cost_usd
    db.flush()


def settled_spend(db: Session, reservation_id: uuid.UUID) -> Spend | None:
    """What a reservation was settled to, or None while it is still only set aside."""
    event = db.get(UsageEvent, reservation_id)
    if event is None or event.pending:
        return None
    return Spend(event.kind, event.model, event.tokens_in, event.tokens_out, event.cost_usd)


def spent_since(
    db: Session,
    since: datetime,
    user_id: uuid.UUID | None = None,
    *,
    include_reserved: bool = True,
) -> float:
    """USD spent since ``since`` — by one athlete, or by everyone when no user is given.
    Budget set aside for turns still running counts unless ``include_reserved`` is off."""
    query = select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0)).where(
        UsageEvent.created_at >= since
    )
    if user_id is not None:
        query = query.where(UsageEvent.user_id == user_id)
    if not include_reserved:
        query = query.where(UsageEvent.pending.is_(False))
    else:
        live_since = datetime.now(UTC) - RESERVATION_TTL
        query = query.where(or_(UsageEvent.pending.is_(False), UsageEvent.created_at >= live_since))
    return float(db.scalar(query) or 0.0)


def _over(db: Session, cap: float, since: datetime, user_id: uuid.UUID | None) -> str | None:
    """ "used" when the limit is spent, "busy" when only running turns fill it, else None."""
    if cap <= 0 or spent_since(db, since, user_id) < cap:
        return None
    settled = spent_since(db, since, user_id, include_reserved=False)
    return "used" if settled >= cap else "busy"


def _periods(now: datetime) -> tuple[datetime, datetime, datetime, datetime]:
    """(start of today, start of tomorrow, start of this month, start of next month)."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    next_month = (month + timedelta(days=32)).replace(day=1)
    return day, day + timedelta(days=1), month, next_month


def check(db: Session, user_id: uuid.UUID, now: datetime | None = None) -> None:
    """Raise ``LimitReachedError`` when a limit is used up, or filled by turns that are
    still running. ``reserve`` calls this; call it directly only to ask, not to spend."""
    settings = get_settings()
    now = now or datetime.now(UTC)
    day, tomorrow, month, next_month = _periods(now)
    until_tomorrow = max(int((tomorrow - now).total_seconds()), 1)
    until_next_month = max(int((next_month - now).total_seconds()), 1)

    limits = (
        (
            "service",
            settings.service_daily_cost_cap_usd,
            day,
            None,
            _SERVICE_MESSAGE,
            until_tomorrow,
        ),
        ("day", settings.user_daily_cost_cap_usd, day, user_id, _DAY_MESSAGE, until_tomorrow),
        (
            "month",
            settings.user_monthly_cost_cap_usd,
            month,
            user_id,
            _MONTH_MESSAGE,
            until_next_month,
        ),
    )
    for scope, cap, since, who, message, retry_after in limits:
        state = _over(db, cap, since, who)
        if state == "used":
            raise LimitReachedError(scope, message, retry_after)
        if state == "busy":
            busy = _SERVICE_BUSY_MESSAGE if who is None else _BUSY_MESSAGE
            raise LimitReachedError("busy", busy, _BUSY_RETRY_S)
