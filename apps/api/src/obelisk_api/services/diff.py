"""Structured diff between two cycle plans for the approval gate.

Plan changes are never committed silently: the agent stages an updated plan,
this module produces a what-was / what-will-be diff, and the athlete approves
before the change is written. The diff is written for the athlete, not for a
developer: it names the day and the weeks affected and shows the session content
that changes, rather than paths into the stored plan.
"""

from __future__ import annotations

from obelisk_api.domain.models import CyclePlan, FieldChange, PlanDiff, TrainingBlock, TrainingDay

# JSON-able value produced by Pydantic ``model_dump()`` (recursive alias).
JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]

# Where the day-by-day schedule lives; compared week by week, not field by field.
_SCHEDULE_FIELDS = ("day_template", "waves", "week_overrides")
_NOTHING = "—"
_MAX_TEXT = 160


def _fmt(value: JsonValue) -> str:
    if value is None:
        return _NOTHING
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, list):
        return f"[{len(value)} item(s)]"
    return "{…}"


def _walk(before: JsonValue, after: JsonValue, path: str, out: list[FieldChange]) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        keys = list(dict.fromkeys([*before.keys(), *after.keys()]))
        for key in keys:
            child = f"{path}.{key}" if path else key
            _walk(before.get(key), after.get(key), child, out)
        return
    if isinstance(before, list) and isinstance(after, list):
        for i in range(max(len(before), len(after))):
            b = before[i] if i < len(before) else None
            a = after[i] if i < len(after) else None
            _walk(b, a, f"{path}[{i}]", out)
        return
    if before != after:
        out.append(FieldChange(path=path or "(root)", before=_fmt(before), after=_fmt(after)))


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 1].rstrip() + "…"


def _clip_pair(before: str, after: str) -> tuple[str, str]:
    """Clip both sides for display without ever making different texts look the same:
    when they only differ past the cut, show the part where they diverge."""
    was, will = _clip(before), _clip(after)
    if was != will or before == after:
        return was, will
    a, b = " ".join(before.split()), " ".join(after.split())
    first = next(
        (i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b))
    )
    start = max(0, first - 40)
    return "…" + _clip(a[start:]), "…" + _clip(b[start:])


def _describe(block: TrainingBlock | None, *, with_detail: bool) -> str:
    """One block as the athlete would read it."""
    if block is None:
        return _NOTHING
    if with_detail and block.kind == "note" and block.note:
        return f"{block.label}: {block.note}"
    if with_detail and block.accessory_sets:
        sets = ", ".join(f"{s.reps} @ {round(s.pct * 100)}%" for s in block.accessory_sets)
        return f"{block.label} ({sets})"
    if with_detail and block.lift_key:
        return f"{block.label} (lift: {block.lift_key.replace('_', ' ')})"
    return block.label


def _same_block(before: TrainingBlock | None, after: TrainingBlock | None) -> bool:
    if before is None or after is None:
        return before is after
    return (
        before.label == after.label
        and before.kind == after.kind
        and before.lift_key == after.lift_key
        and before.note == after.note
        and before.accessory_sets == after.accessory_sets
    )


def _day_changes(before: TrainingDay | None, after: TrainingDay | None) -> list[tuple[str, str]]:
    """(was, will) pairs for one day of one week."""
    changes: list[tuple[str, str]] = []
    before_title = before.session if before else _NOTHING
    after_title = after.session if after else _NOTHING
    if before_title != after_title:
        changes.append(_clip_pair(f"Session: {before_title}", f"Session: {after_title}"))
    before_blocks = before.blocks if before else []
    after_blocks = after.blocks if after else []
    for i in range(max(len(before_blocks), len(after_blocks))):
        b = before_blocks[i] if i < len(before_blocks) else None
        a = after_blocks[i] if i < len(after_blocks) else None
        if _same_block(b, a):
            continue
        # Same headline but different content: show the content so the change is visible.
        detail = b is not None and a is not None and b.label == a.label
        changes.append(
            _clip_pair(_describe(b, with_detail=detail), _describe(a, with_detail=detail))
        )
    return changes


def _by_slot(days: list[TrainingDay]) -> dict[tuple[str, int], TrainingDay]:
    """Key each session by (day, nth session that day): a week may hold two sessions
    on one day (AM/PM), and neither may be hidden from the diff."""
    seen: dict[str, int] = {}
    slots: dict[tuple[str, int], TrainingDay] = {}
    for day in days:
        seen[day.day] = seen.get(day.day, 0) + 1
        slots[(day.day, seen[day.day])] = day
    return slots


def _slot_name(slot: tuple[str, int]) -> str:
    day, nth = slot
    return day if nth == 1 else f"{day} (session {nth})"


def _week_ranges(weeks: list[int]) -> str:
    """[1, 2, 3, 4, 9] -> 'Weeks 1-4, 9'."""
    spans: list[str] = []
    start = prev = weeks[0]
    for week in [*weeks[1:], None]:
        if week is not None and week == prev + 1:
            prev = week
            continue
        spans.append(str(start) if start == prev else f"{start}-{prev}")
        if week is not None:
            start = prev = week
    return ("Week " if len(weeks) == 1 else "Weeks ") + ", ".join(spans)


def _schedule_changes(before: CyclePlan, after: CyclePlan) -> list[FieldChange]:
    """Compare what the athlete actually does, week by week and day by day, then
    merge identical changes that repeat across weeks."""
    total = max(len(before.waves), len(after.waves)) * 4
    grouped: dict[tuple[str, str, str], list[int]] = {}
    for week in range(1, total + 1):
        before_days = _by_slot(before.days_for_week(week))
        after_days = _by_slot(after.days_for_week(week))
        for slot in dict.fromkeys([*before_days, *after_days]):
            for was, will in _day_changes(before_days.get(slot), after_days.get(slot)):
                grouped.setdefault((_slot_name(slot), was, will), []).append(week)
    return [
        FieldChange(path=f"{_week_ranges(weeks)} · {day}", before=was, after=will)
        for (day, was, will), weeks in grouped.items()
    ]


def _training_max_changes(before: CyclePlan, after: CyclePlan) -> list[FieldChange]:
    changes: list[FieldChange] = []
    for i in range(max(len(before.waves), len(after.waves))):
        old = before.waves[i].training_maxes if i < len(before.waves) else {}
        new = after.waves[i].training_maxes if i < len(after.waves) else {}
        for lift in dict.fromkeys([*old, *new]):
            if old.get(lift) == new.get(lift):
                continue
            changes.append(
                FieldChange(
                    path=f"Wave {i + 1} training max · {lift.replace('_', ' ')}",
                    before=f"{old[lift]} lb" if lift in old else _NOTHING,
                    after=f"{new[lift]} lb" if lift in new else _NOTHING,
                )
            )
    return changes


def _other_changes(before: CyclePlan, after: CyclePlan) -> list[FieldChange]:
    old = {k: v for k, v in before.model_dump().items() if k not in _SCHEDULE_FIELDS}
    new = {k: v for k, v in after.model_dump().items() if k not in _SCHEDULE_FIELDS}
    changes: list[FieldChange] = []
    _walk(old, new, "", changes)
    return changes


def compute_plan_diff(before: CyclePlan, after: CyclePlan) -> PlanDiff:
    """Compute a structured, athlete-readable diff between two plans."""
    schedule = _schedule_changes(before, after)
    changes = [
        *schedule,
        *_training_max_changes(before, after),
        *_other_changes(before, after),
    ]
    if not changes:
        return PlanDiff(summary="No changes.", changes=[])
    where = list(dict.fromkeys(change.path for change in schedule))
    scope = "; ".join(where[:3]) + ("; …" if len(where) > 3 else "") if where else "plan details"
    return PlanDiff(summary=f"{len(changes)} change(s): {scope}.", changes=changes)


def format_diff(diff: PlanDiff) -> str:
    """Render a diff as a readable text block for the app, the CLI and the agent."""
    if diff.is_empty():
        return "No changes to apply."
    lines = [f"PROPOSED CHANGES — {diff.summary}", ""]
    for c in diff.changes:
        lines.append(f"  • {c.path}")
        lines.append(f"      was:  {c.before}")
        lines.append(f"      will: {c.after}")
    lines.append("")
    lines.append("Approve these changes? (the plan is NOT modified until you approve)")
    return "\n".join(lines)
