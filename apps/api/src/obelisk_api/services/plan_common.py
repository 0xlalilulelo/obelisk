"""Shared building blocks for the program builders.

Everything here is deterministic and athlete-agnostic: equipment tiers, weekly
layouts for a given number of training days, injury restrictions, and small
load helpers. The builders must take every athlete-specific detail from the
``Athlete`` (or an explicit argument) — never from a hard-coded persona.
"""

from __future__ import annotations

import re
from typing import Literal, cast, get_args

from obelisk_api.domain.models import (
    CyclePlan,
    MovementPattern,
    TableRow,
    TrainingBlock,
    TrainingDay,
    Wave,
)

WEEKDAYS: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

Equipment = Literal["bodyweight", "minimal", "home_gym", "full_gym"]
EQUIPMENT_TIERS: tuple[str, ...] = get_args(Equipment)

# What an injury can restrict. Each restriction blocks one or more movement patterns.
Restriction = Literal["squat", "hinge", "press", "overhead", "hang", "run"]
RESTRICTIONS: tuple[str, ...] = get_args(Restriction)

_BLOCKED_PATTERNS: dict[Restriction, tuple[MovementPattern, ...]] = {
    "squat": ("squat", "jump"),
    "hinge": ("hinge", "carry", "ruck"),
    "press": ("press",),
    "overhead": ("overhead",),
    "hang": ("hang", "carry"),
    "run": ("run", "jump", "ruck"),
}

_KNEE = r"\bknees?\b|\bacl\b|\bmcl\b|\bmenisc|\bpatell"
_HIP = r"\bhips?\b|\bgroin\b"
_BACK = r"\b(low(er)?[ -])?back\b|\blumbar\b|\bdis[ck]s?\b|\bherniat|\bsciatic|\bspine\b|\bspinal\b"
_SHOULDER = r"\bshoulders?\b|\brotator\b|\blabrum\b|\blabral\b"
_LOWER_LEG = (
    r"\bankles?\b|\bachilles\b|\bfoot\b|\bfeet\b|\bplantar\b|\bshins?\b|\bcal(f|ves)\b"
    r"|\bhamstrings?\b"
)

# Injury wording (matched on word boundaries) -> what it restricts. Deliberately
# conservative: an unrecognised injury is reported back, never silently ignored.
_INJURY_RULES: tuple[tuple[str, tuple[Restriction, ...]], ...] = (
    (_KNEE, ("squat", "run")),
    (_HIP, ("squat", "hinge", "run")),
    (_BACK, ("hinge", "squat")),
    (_SHOULDER, ("overhead", "hang")),
    (r"\belbows?\b", ("hang", "press")),
    (r"\bwrists?\b", ("press", "hang")),
    (r"\bfingers?\b|\bpulley\b", ("hang",)),
    (_LOWER_LEG, ("run",)),
)

# Pain-free replacements, worded so they work with any equipment.
_SUBSTITUTES: dict[MovementPattern, tuple[str, str]] = {
    "squat": (
        "Pain-free knee-dominant work",
        "Sit-to-stand or box squat to a pain-free depth, or low step-ups — 3×8. Stay inside "
        "a pain-free range; no loaded deep knee flexion until a clinician clears it.",
    ),
    "hinge": (
        "Pain-free posterior-chain work",
        "Glute bridge or hip thrust — 3×10, slow and controlled. No heavy loading from the "
        "floor until a clinician clears it.",
    ),
    "press": (
        "Pain-free pressing",
        "Incline push-up or a neutral-grip press in a pain-free range — 3×8-10.",
    ),
    "overhead": (
        "Pain-free shoulder work",
        "Incline push-up or a neutral-grip press kept below shoulder height — 3×8. Nothing "
        "directly overhead until a clinician clears it.",
    ),
    "hang": (
        "Pain-free pulling",
        "Band row, ring row or table row with a comfortable grip — 4×8. No hanging or "
        "loaded finger work until a clinician clears it.",
    ),
    "run": (
        "Low-impact aerobic",
        "Bike, row, swim or brisk incline walk for the same duration at the same heart-rate "
        "cap. No running impact until a clinician clears it.",
    ),
    "ruck": (
        "Low-impact aerobic (no pack)",
        "Bike, row, swim or an easy unloaded walk for the same duration at the same "
        "heart-rate cap. No pack load until a clinician clears it.",
    ),
    "jump": (
        "Low-impact power",
        "Seated or half-kneeling medicine-ball throws, 5 sets x 3, fast. No jumping or "
        "landing until a clinician clears it.",
    ),
    "carry": (
        "Pain-free trunk work",
        "Side plank 3×30 s/side + dead bug 3×8/side. No heavy loaded carries until a "
        "clinician clears it.",
    ),
}


def normalize_equipment(raw: str | None) -> Equipment:
    """Map the profile's equipment text onto a tier.

    Exact tier names win. Otherwise the text is read conservatively: anything
    that denies equipment is ``bodyweight``, barbell access must be stated to get
    a barbell tier, and unrecognised text falls back to ``minimal``.
    """
    if raw is None or not raw.strip():
        return "full_gym"
    text = raw.strip().lower()
    slug = text.replace(" ", "_").replace("-", "_")
    for tier in EQUIPMENT_TIERS:
        if slug.startswith(tier):
            return cast(Equipment, tier)
    denies_gym = re.search(r"\bno (gym|equipment)\b|\bnothing\b|\bnone\b", text) is not None
    if denies_gym or re.search(r"\bbody ?weight\b|\bcalisthenic|\bpull[- ]?up bar\b", text):
        return "bodyweight"
    no_barbell = re.search(r"\bno (barbell|rack)\b", text) is not None
    has_barbell = not no_barbell and re.search(r"\bbarbell\b|\brack\b", text) is not None
    if re.search(r"\bhome\b|\bgarage\b|\bbasement\b", text):
        return "home_gym" if has_barbell else "minimal"
    small_kit = re.search(r"\bdumbbells?\b|\bkettlebells?\b|\bbands?\b|\bdbs?\b|\bkbs?\b", text)
    if no_barbell or small_kit:
        return "minimal"
    if has_barbell or re.search(r"\bgym\b|\bfitness\b", text):
        return "full_gym"
    return "minimal"


def clamp_days(requested: int | None, fallback: int, low: int, high: int) -> int:
    """Training days per week, clamped to what a program model supports."""
    days = requested if requested is not None else fallback
    return max(low, min(high, int(days)))


def infer_restrictions(injuries: list[str]) -> tuple[list[Restriction], list[str]]:
    """Derive movement restrictions from free-text injuries.

    Returns ``(restrictions, unrecognised)`` — injuries that matched no rule are
    returned so the caller can surface them instead of ignoring them.
    """
    found: list[Restriction] = []
    unrecognised: list[str] = []
    for injury in injuries:
        text = injury.lower()
        matched = False
        for rule, restricted in _INJURY_RULES:
            if re.search(rule, text):
                matched = True
                found.extend(r for r in restricted if r not in found)
        if not matched and text.strip():
            unrecognised.append(injury)
    return found, unrecognised


def validate_restrictions(values: list[str]) -> list[Restriction]:
    bad = [v for v in values if v not in RESTRICTIONS]
    if bad:
        raise ValueError(
            f"Unknown restriction(s): {', '.join(bad)}. Valid: {', '.join(RESTRICTIONS)}."
        )
    return [cast(Restriction, v) for v in values]


def merge_restrictions(*groups: list[Restriction]) -> list[Restriction]:
    """Union of restriction lists, order-preserving. Restrictions only ever add up."""
    merged: list[Restriction] = []
    for group in groups:
        merged.extend(r for r in group if r not in merged)
    return merged


def blocked_patterns(restrictions: list[Restriction]) -> set[MovementPattern]:
    return {pattern for r in restrictions for pattern in _BLOCKED_PATTERNS[r]}


def note(label: str, text: str, *patterns: MovementPattern) -> TrainingBlock:
    return TrainingBlock(label=label, kind="note", note=text, patterns=list(patterns))


def rest_day(day: str) -> TrainingDay:
    return TrainingDay(
        day=day,
        session="Rest",
        blocks=[note("Recovery", "Full rest, or an easy 20 min walk + mobility on tight spots.")],
    )


def week_from_sessions(sessions: dict[str, TrainingDay]) -> list[TrainingDay]:
    """A full Mon-Sun week: the given sessions on their days, rest everywhere else."""
    return [sessions.get(day) or rest_day(day) for day in WEEKDAYS]


def phase_waves(phases: list[tuple[str, list[str]]]) -> list[Wave]:
    """Build 4-week mesocycle waves from (phase_name, [4 week labels]) tuples."""
    return [
        Wave(
            wave_num=i,
            week_range=f"Wk {(i - 1) * 4 + 1}-{i * 4}",
            phase=phase,
            week_labels=labels,
        )
        for i, (phase, labels) in enumerate(phases, start=1)
    ]


def round_to(value: float, step: int) -> int:
    return int(round(value / step) * step)


_KETTLEBELLS_LB: tuple[int, ...] = (18, 26, 35, 44, 53, 62, 70, 88)


def kettlebell_for(bodyweight_lb: float) -> int:
    """Nearest standard kettlebell to ~30% of bodyweight (a crisp swing weight)."""
    target = 0.3 * bodyweight_lb
    return min(_KETTLEBELLS_LB, key=lambda bell: abs(bell - target))


def carry_load_per_hand(bodyweight_lb: float) -> int:
    """Farmer-carry load per hand: ~40% of bodyweight, rounded to 5 lb."""
    return max(10, round_to(0.4 * bodyweight_lb, 5))


def _restrict_block(block: TrainingBlock, blocked: set[MovementPattern]) -> TrainingBlock:
    hit = next((pattern for pattern in block.patterns if pattern in blocked), None)
    if hit is None:
        return block
    label, text = _SUBSTITUTES[hit]
    return TrainingBlock(label=f"{label} (replaces: {block.label})", kind="note", note=text)


def _restrict_days(days: list[TrainingDay], blocked: set[MovementPattern]) -> list[TrainingDay]:
    return [
        TrainingDay(
            day=day.day,
            session=day.session,
            blocks=[_restrict_block(block, blocked) for block in day.blocks],
        )
        for day in days
    ]


def apply_restrictions(plan: CyclePlan, restrictions: list[Restriction]) -> CyclePlan:
    """Return a copy of ``plan`` with every block that loads a restricted movement
    pattern replaced by a pain-free substitute, in the base template, every wave
    and every one-off week. The original plan is not mutated."""
    if not restrictions:
        return plan
    blocked = blocked_patterns(restrictions)
    notice = TableRow(
        cells=[
            "Note",
            f"Injury modifications are active ({', '.join(restrictions)}). The day-by-day "
            "sessions replace anything in this summary that loads those areas.",
        ]
    )
    waves = [
        wave.model_copy(
            update={
                "days_override": (
                    _restrict_days(wave.days_override, blocked)
                    if wave.days_override is not None
                    else None
                )
            }
        )
        for wave in plan.waves
    ]
    return plan.model_copy(
        update={
            "day_template": _restrict_days(plan.day_template, blocked),
            "waves": waves,
            "week_overrides": {
                week: _restrict_days(days, blocked) for week, days in plan.week_overrides.items()
            },
            "hangboard_notes": [] if "hang" in blocked else plan.hangboard_notes,
            "weekly_schedule": [*plan.weekly_schedule, notice] if plan.weekly_schedule else [],
            "aerobic_build": [*plan.aerobic_build, notice] if plan.aerobic_build else [],
        }
    )
