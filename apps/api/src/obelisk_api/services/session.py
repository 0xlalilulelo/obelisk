"""Expand a stored :class:`CyclePlan` into a single day's *prescribed* session.

The plan is stored at the template level (waves carry training maxes, the loading
scheme carries per-week percentages). To drive the iOS In-Session screen we need
the concrete sets for one calendar date: weight = round_to_5(training_max × pct),
the same deterministic math the xlsx renderer uses. This module is the pure,
openpyxl-free version of that expansion so the `/v1/blocks/{id}/sessions/{date}`
endpoint can reuse it without dragging in the workbook builder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from obelisk_api.domain.models import (
    CyclePlan,
    TrainingBlock,
    TrainingDay,
    Wave,
    WeekScheme,
    WorkSet,
)
from obelisk_api.tools.deterministic import round_to_5

# Plans label days with the 3-letter English abbreviation (see planbuilder).
_WEEKDAY_ABBR = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# Default rest between sets (PRD §2.1): compounds get a full 3 min, accessories 90s.
REST_DEFAULT_COMPOUND_SEC = 180
REST_DEFAULT_ACCESSORY_SEC = 90


@dataclass
class PrescribedSet:
    set_index: int
    pct: float
    reps: int
    amrap: bool
    weight_lb: int | None  # None for note blocks / bodyweight work


@dataclass
class PrescribedExercise:
    label: str
    kind: str  # "main" | "accessory" | "note"
    lift_key: str | None
    note: str | None
    rest_default_sec: int
    sets: list[PrescribedSet] = field(default_factory=list)

    @property
    def match_key(self) -> str:
        """Stable identity used to line up this exercise with prior actuals and to
        tag logged sets. Prefer the canonical lift key; fall back to the label."""
        return self.lift_key or self.label


@dataclass
class PrescribedSession:
    block_id: str
    date: date
    global_week: int
    week_in_wave: int
    wave_num: int
    day: str
    session_title: str
    is_rest_day: bool
    exercises: list[PrescribedExercise] = field(default_factory=list)


def resolve_global_week(start_date: date, target: date) -> int:
    """1-based cycle week that ``target`` falls in, given the block's start date.

    Day-aligned to the start date: the start day and the next six days are week 1.
    Dates before the start resolve to week 1 (the plan hasn't begun); the caller
    decides whether that's a rest/empty day.
    """
    delta_days = (target - start_date).days
    if delta_days < 0:
        return 1
    return delta_days // 7 + 1


def _day_for_date(plan: CyclePlan, global_week: int, target: date) -> TrainingDay | None:
    abbr = _WEEKDAY_ABBR[target.weekday()]
    for day in plan.days_for_week(global_week):
        if day.day == abbr:
            return day
    return None


@dataclass
class PrescribedDay:
    day: str
    session_title: str
    is_rest_day: bool
    exercises: list[PrescribedExercise] = field(default_factory=list)


@dataclass
class PrescribedWeek:
    global_week: int
    total_weeks: int
    week_in_wave: int
    wave_num: int
    phase: str | None
    label: str | None
    is_deload: bool
    days: list[PrescribedDay] = field(default_factory=list)


def _wave_and_scheme(plan: CyclePlan, global_week: int) -> tuple[Wave | None, WeekScheme | None]:
    wave_index = (global_week - 1) // 4
    week_in_wave = (global_week - 1) % 4
    wave = plan.waves[wave_index] if 0 <= wave_index < len(plan.waves) else None
    scheme = plan.loading_scheme[week_in_wave] if week_in_wave < len(plan.loading_scheme) else None
    return wave, scheme


def _sets(work_sets: list[WorkSet], training_max: float) -> list[PrescribedSet]:
    return [
        PrescribedSet(
            set_index=i,
            pct=s.pct,
            reps=s.reps,
            amrap=s.amrap,
            weight_lb=round_to_5(training_max * s.pct) if training_max else None,
        )
        for i, s in enumerate(work_sets, start=1)
    ]


def _expand_block(
    block: TrainingBlock, training_maxes: dict[str, int], scheme: WeekScheme | None
) -> PrescribedExercise:
    tm = training_maxes.get(block.lift_key, 0) if block.lift_key else 0
    if block.kind == "main" and block.lift_key and scheme and scheme.main_sets:
        return PrescribedExercise(
            label=block.label,
            kind="main",
            lift_key=block.lift_key,
            note=None,
            rest_default_sec=REST_DEFAULT_COMPOUND_SEC,
            sets=_sets(scheme.main_sets, tm),
        )
    if block.kind == "accessory" and block.lift_key and block.accessory_sets:
        return PrescribedExercise(
            label=block.label,
            kind="accessory",
            lift_key=block.lift_key,
            note=None,
            rest_default_sec=REST_DEFAULT_ACCESSORY_SEC,
            sets=_sets(block.accessory_sets, tm),
        )
    # Note block: free-text prescription (carries, conditioning, pull-ups).
    return PrescribedExercise(
        label=block.label,
        kind="note",
        lift_key=block.lift_key,
        note=block.note,
        rest_default_sec=REST_DEFAULT_ACCESSORY_SEC,
        sets=[],
    )


def _expand_day(plan: CyclePlan, global_week: int, day: TrainingDay) -> list[PrescribedExercise]:
    wave, scheme = _wave_and_scheme(plan, global_week)
    training_maxes = wave.training_maxes if wave else {}
    return [_expand_block(block, training_maxes, scheme) for block in day.blocks]


def _nothing_to_do(exercises: list[PrescribedExercise]) -> bool:
    """A template day that expanded to nothing loggable is effectively a rest day."""
    return not any(ex.sets for ex in exercises) and all(
        ex.kind == "note" and not ex.note for ex in exercises
    )


def total_weeks(plan: CyclePlan) -> int:
    return len(plan.waves) * 4


def expand_week(plan: CyclePlan, global_week: int) -> PrescribedWeek:
    """All seven days of one plan week with concrete sets, reps and weights.

    Raises ``ValueError`` when the week is outside the plan."""
    weeks = total_weeks(plan)
    if not 1 <= global_week <= weeks:
        raise ValueError(f"Week {global_week} is outside this plan (1-{weeks}).")
    wave, scheme = _wave_and_scheme(plan, global_week)
    week_in_wave = (global_week - 1) % 4 + 1
    labels = wave.week_labels if wave and wave.week_labels else []
    label = labels[week_in_wave - 1] if len(labels) >= week_in_wave else None
    week = PrescribedWeek(
        global_week=global_week,
        total_weeks=weeks,
        week_in_wave=week_in_wave,
        wave_num=wave.wave_num if wave else 0,
        phase=wave.phase if wave else None,
        label=label or (scheme.label if scheme else None),
        is_deload=bool(scheme.is_deload) if scheme else False,
    )
    for day in plan.days_for_week(global_week):
        exercises = _expand_day(plan, global_week, day)
        is_rest = day.session.strip().lower().startswith("rest") or _nothing_to_do(exercises)
        week.days.append(
            PrescribedDay(
                day=day.day, session_title=day.session, is_rest_day=is_rest, exercises=exercises
            )
        )
    return week


def expand_session(
    plan: CyclePlan, block_id: str, start_date: date, target: date
) -> PrescribedSession:
    """Concrete prescribed session for ``target``. An off day (no matching template
    day, or a day with no work) comes back with ``is_rest_day=True`` and no
    exercises."""
    global_week = resolve_global_week(start_date, target)
    wave, _ = _wave_and_scheme(plan, global_week)
    day = _day_for_date(plan, global_week, target)
    session = PrescribedSession(
        block_id=block_id,
        date=target,
        global_week=global_week,
        week_in_wave=(global_week - 1) % 4 + 1,
        wave_num=wave.wave_num if wave else 0,
        day=_WEEKDAY_ABBR[target.weekday()],
        session_title=day.session if day else "Rest",
        is_rest_day=day is None,
    )
    if day is None:
        return session
    session.exercises = _expand_day(plan, global_week, day)
    session.is_rest_day = _nothing_to_do(session.exercises)
    return session
