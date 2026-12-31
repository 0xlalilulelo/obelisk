"""Linear-novice program (Practical Programming novice tier), 16 weeks.

Per-session linear strength with no percentages or training maxes, plus an
easy aerobic build. Exercise choices follow the athlete's equipment, the weekly
layout follows their available days, and event-specific work appears only when
the athlete actually has that event.
"""

from __future__ import annotations

import re

from obelisk_api.domain.models import (
    Athlete,
    CyclePlan,
    DayType,
    MovementPattern,
    NutritionProfile,
    TableRow,
    TrainingBlock,
    TrainingDay,
)
from obelisk_api.services.plan_common import (
    Equipment,
    Restriction,
    apply_restrictions,
    clamp_days,
    normalize_equipment,
    note,
    phase_waves,
    week_from_sessions,
)
from obelisk_api.tools.deterministic import compute_macros, compute_maf

_OBSTACLE_GOAL = r"\bmudder\b|\bspartan\b|\bobstacle|\bocr\b"
_RUCK_GOAL = r"\bruck|\bhik(e|es|ing)\b|\bbackpacking\b|\bselection\b|\bmountain"
_ENDURANCE_GOAL = (
    r"\brun(s|ning|ner)?\b|\b(5|10)k\b|\brace\b|\bmarathon|\btriathlon|\bendurance\b|\bcardio\b"
)


def _goal_text(athlete: Athlete) -> str:
    return " ".join([athlete.named_objective or "", *athlete.primary_goals]).lower()


def _has_any(text: str, pattern: str) -> bool:
    return re.search(pattern, text) is not None


def _nutrition(athlete: Athlete, deficit: bool) -> NutritionProfile:
    bw = athlete.bodyweight_lb
    # Protein 0.8 g/lb. With an explicit fat-loss goal: a modest ~250 cal/day deficit.
    cal_lb = 16.0 if deficit else 18.0
    novice_days: list[tuple[DayType, float]] = [
        ("rest", 0.0),
        ("light", 1.5),
        ("moderate", 3.0),
        ("hard", 3.0),
    ]
    carbs = {
        day: compute_macros(bw, day, protein_g_per_lb=0.8, cal_per_lb=cal_lb + bump)["carbs_g"]
        for day, bump in novice_days
    }
    protein_g = compute_macros(bw, "moderate", protein_g_per_lb=0.8)["protein_g"]
    cal_low = round((cal_lb - 0.5) * bw)
    cal_high = round((cal_lb + 2.5) * bw)
    if deficit:
        calories = (
            f"Calories: ~{cal_low:,}-{cal_high:,}/day — a modest deficit (~250 cal). "
            "Don't crash-diet while learning to train; small deficit only."
        )
        weigh = "Weigh weekly, same day/time. Aim for ~0.5-0.75 lb/week down — slow loss keeps strength."
    else:
        calories = (
            f"Calories: ~{cal_low:,}-{cal_high:,}/day — around maintenance. "
            "Eat enough to recover; new lifters progress fastest when fed."
        )
        weigh = "Weigh weekly, same day/time. Expect bodyweight to hold roughly steady."
    notes = [
        calories,
        f"Protein: 0.8 g/lb = {protein_g} g/day. It supports recovery between sessions"
        + (" and protects muscle in a deficit." if deficit else "."),
        "Carbs: most around your training days; lower on rest days.",
        "Fat fills the rest; keep it ≥0.4 g/lb. Don't fear it on rest days.",
        weigh,
    ]
    return NutritionProfile(
        calories_low=cal_low,
        calories_high=cal_high,
        protein_g=protein_g,
        carbs_by_day=carbs,
        fat_floor_g=round(0.4 * bw),
        notes=notes,
    )


def _pull_block(athlete: Athlete, tier: Equipment) -> TrainingBlock:
    n = athlete.max_strict_pullups
    if n is None or n <= 0:
        how = "Band-assisted reps or 5 s lowering negatives, 3-5 per set. Build toward 1 strict."
    elif n < 8:
        how = (
            f"You have {n} strict: do sets of {max(1, n // 2)}, then finish each set with "
            "band-assisted reps or negatives. Add a rep per set over time."
        )
    else:
        how = f"You have {n} strict: sets of 6, add a little load once every set is clean."
    if tier == "full_gym":
        return note("Lat pulldown → pull-up progression — 4×6", how, "hang")
    if tier == "bodyweight":
        return note(
            "Pull-up progression (any sturdy bar) — 4 sets",
            f"{how} No bar at all? Do towel-door rows 4×8 instead.",
            "hang",
        )
    return note("Pull-up progression — 4 sets", how, "hang")


def _progression_text(phase_idx: int, tier: Equipment) -> str:
    if tier in ("full_gym", "home_gym"):
        return [
            "Start: empty bar 45 lb (or a 35 lb goblet). +5 lb every session you hit all reps.",
            "Keep adding 5 lb/session while reps stay clean; if you miss, repeat the weight.",
            "Progress continues; if a lift stalls twice, drop 10% and rebuild (first deload).",
            "Hold loads steady; this phase consolidates, it is not a PR phase.",
        ][phase_idx]
    if tier == "minimal":
        return [
            "Start with a weight you could do 12 times. Add a rep per set each session.",
            "When you reach 3×12, move to the next heavier dumbbell/kettlebell and restart at 3×8.",
            "Out of heavier weights? Slow the lowering to 3 s, then add a pause at the bottom.",
            "Hold loads steady; this phase consolidates, it is not a PR phase.",
        ][phase_idx]
    return [
        "Start with the easiest version you can do for 8 clean reps. Add a rep per set each session.",
        "When you reach 3×12, move to the next harder variation and restart at 3×8.",
        "Slow the lowering to 3 s, then add a loaded backpack to keep progressing.",
        "Hold the current variation steady; this phase consolidates.",
    ][phase_idx]


def _strength_a(phase_idx: int, tier: Equipment) -> list[TrainingBlock]:
    progression = _progression_text(phase_idx, tier)
    if tier in ("full_gym", "home_gym"):
        return [
            note(
                "Back Squat (or goblet) — 3×5",
                f"This IS the progression, not %s. {progression}",
                "squat",
            ),
            note(
                "DB bench / push-up progression — 3×8",
                "Add reps then load. Push-ups count.",
                "press",
            ),
            note("1-arm DB row — 3×10/side", "Strong pulling balances the pressing.", "pull"),
            note("Plank 3× max hold", "Trunk stiffness carries over to every lift."),
        ]
    if tier == "minimal":
        return [
            note("Goblet squat — 3×8", progression, "squat"),
            note("DB floor press / push-up — 3×8", "Add reps then load. Push-ups count.", "press"),
            note("1-arm DB row — 3×10/side", "Strong pulling balances the pressing.", "pull"),
            note("Plank 3× max hold", "Trunk stiffness carries over to every lift."),
        ]
    return [
        note("Split squat → rear-foot-elevated split squat — 3×8/side", progression, "squat"),
        note(
            "Push-up progression — 3 sets, stop 2 short of failure",
            "Incline → flat → feet-elevated as each gets easy.",
            "press",
        ),
        note(
            "Inverted row under a sturdy table / towel-door row — 3×8",
            "Pull as much as you push.",
            "pull",
        ),
        note("Plank 3× max hold", "Trunk stiffness carries over to everything."),
    ]


def _strength_b(athlete: Athlete, tier: Equipment) -> list[TrainingBlock]:
    pull = _pull_block(athlete, tier)
    if tier in ("full_gym", "home_gym"):
        return [
            note(
                "Deadlift / KB hinge — 1×5 work set",
                "Light, perfect form. +5-10 lb/session.",
                "hinge",
            ),
            note("Overhead press — 3×5", "Empty bar to start; +2.5-5 lb/session.", "overhead"),
            pull,
            note(
                "Farmer carry 3×40 m", "Heavy enough that the last 10 m is hard to hold.", "carry"
            ),
        ]
    if tier == "minimal":
        return [
            note(
                "DB/KB Romanian deadlift — 3×8",
                "Hips back, flat back. Add reps then load.",
                "hinge",
            ),
            note("DB overhead press — 3×8", "Add reps then load.", "overhead"),
            pull,
            note("Suitcase carry 3×40 m/side", "Stand tall; don't lean.", "carry"),
        ]
    return [
        note(
            "Single-leg RDL + hip bridge — 3×10/side",
            "Slow and balanced; add a backpack later.",
            "hinge",
        ),
        note("Pike push-up — 3×6-8", "Hips high, head toward the floor.", "overhead"),
        pull,
        note("Loaded backpack carry 3×60 m", "Hug it to your chest; walk tall.", "carry"),
    ]


def _strength_c(tier: Equipment, obstacle: bool) -> list[TrainingBlock]:
    if tier in ("full_gym", "home_gym"):
        blocks = [
            note("Front squat or split squat — 3×5", "Add load slowly; quality reps.", "squat"),
            note("Incline DB press — 3×8 + band pull-aparts 3×15", "Push/pull balance.", "press"),
        ]
        conditioning = (
            note("Sled/prowler push or hill walk 3×", "Low-skill conditioning.")
            if tier == "full_gym"
            else note("Hill walk or stair repeats 3×", "Low-skill conditioning.")
        )
    elif tier == "minimal":
        blocks = [
            note("DB split squat — 3×8/side", "Add reps then load.", "squat"),
            note(
                "DB incline or floor press — 3×8 + band pull-aparts 3×15",
                "Push/pull balance.",
                "press",
            ),
        ]
        conditioning = note("Hill walk or stair repeats 3×", "Low-skill conditioning.")
    else:
        blocks = [
            note(
                "Step-ups / walking lunges — 3×10/side",
                "Controlled down; add a backpack later.",
                "squat",
            ),
            note("Close-grip push-ups + prone Y-T-W — 3×8 each", "Push/pull balance.", "press"),
        ]
        conditioning = note("Hill walk or stair repeats 3×", "Low-skill conditioning.")
    if obstacle:
        blocks.append(
            note(
                "Obstacle skills — 15 min",
                "Wall climb-overs, bear crawl, monkey-bar swings or hangs, rope-pull rows.",
                "hang",
                "jump",
            )
        )
    else:
        blocks.append(note("Trunk circuit — 10 min", "Side plank, dead bug, bird dog; 3 rounds."))
    blocks.append(conditioning)
    return blocks


def _run_text(phase_idx: int) -> str:
    return [
        "Run 1 min / walk 2 min × 8 (24 min). Easy — you can talk the whole time.",
        "Run 2 min / walk 1 min × 8 (24 min). Stay conversational; MAF cap applies.",
        "Run 5 min / walk 1 min × 5 (30 min). Build continuous time on feet.",
        "Continuous easy run 30-40 min at MAF cap.",
    ][phase_idx]


def _long_text(phase_idx: int, ruck: bool) -> str:
    if ruck:
        return [
            "Walk/jog 30-40 min on varied terrain. Habit + base.",
            "Continuous jog 2-3 mi, easy, + 20 min walk with a light pack (0-10 lb).",
            "Run 3-4 mi easy + 20-40 min ruck @ 10-15 lb afterward.",
            "Run 5-6 mi OR 60 min ruck @ 20 lb. Ease off in the final week.",
        ][phase_idx]
    return [
        "Walk/jog 30-40 min on varied terrain. Habit + base.",
        "Continuous jog 2-3 mi, easy. Walk the hills if needed.",
        "Easy run 3-4 mi, conversational.",
        "Easy run 4-6 mi. Ease off in the final week.",
    ][phase_idx]


def _sessions(
    phase_idx: int,
    athlete: Athlete,
    tier: Equipment,
    days: int,
    endurance_goal: bool,
    obstacle: bool,
    ruck: bool,
) -> list[TrainingDay]:
    """One Mon-Sun week for a phase, with exactly ``days`` training days."""
    priority = ["A", "LONG", "B", "RUN", "C"] if endurance_goal else ["A", "B", "C", "LONG", "RUN"]
    chosen = set(priority[:days])
    slot = {"A": "Mon", "RUN": "Tue", "B": "Wed", "C": "Fri", "LONG": "Sat"}
    if "C" not in chosen and "RUN" not in chosen and "LONG" not in chosen:
        slot["B"] = "Thu"  # two lifting days: space them evenly
    long_patterns: tuple[MovementPattern, ...] = ("run", "ruck") if ruck else ("run",)
    builders: dict[str, TrainingDay] = {
        "A": TrainingDay(
            day=slot["A"], session="Full Body A (linear)", blocks=_strength_a(phase_idx, tier)
        ),
        "B": TrainingDay(
            day=slot["B"], session="Full Body B (linear)", blocks=_strength_b(athlete, tier)
        ),
        "C": TrainingDay(
            day=slot["C"], session="Full Body C (linear)", blocks=_strength_c(tier, obstacle)
        ),
        "RUN": TrainingDay(
            day=slot["RUN"],
            session="Run/Walk intervals",
            blocks=[note("Run/walk", _run_text(phase_idx), "run")],
        ),
        "LONG": TrainingDay(
            day=slot["LONG"],
            session="Long aerobic / ruck" if ruck else "Long aerobic",
            blocks=[note("Long day", _long_text(phase_idx, ruck), *long_patterns)],
        ),
    }
    return week_from_sessions({builders[key].day: builders[key] for key in chosen})


def build_linear_novice_plan(
    athlete: Athlete,
    title: str,
    goals: list[str],
    weeks: int = 16,
    deficit: bool = False,
    *,
    days_per_week: int | None = None,
    restrictions: list[Restriction] | None = None,
) -> CyclePlan:
    """A Practical-Programming novice-tier plan: linear strength (no %s/TMs) plus an
    easy aerobic build. No barbell 1RMs are fabricated — progression is per-session.

    ``days_per_week`` defaults to the athlete's profile (2-5 supported; novices
    keep two rest days). ``deficit`` must only be set for an explicit, safe
    fat-loss goal. Exercises follow the athlete's equipment tier.
    """
    maf_cap = compute_maf(athlete.age)
    tier = normalize_equipment(athlete.equipment)
    days = clamp_days(days_per_week, athlete.days_per_week, 2, 5)
    goal_text = _goal_text(athlete)
    obstacle = _has_any(goal_text, _OBSTACLE_GOAL)
    ruck = obstacle or _has_any(goal_text, _RUCK_GOAL)
    endurance_goal = ruck or _has_any(goal_text, _ENDURANCE_GOAL)
    event = athlete.named_objective

    final_phase = f"Peak / taper — {event}" if event else "Consolidate + re-test"
    final_week = "wk16 EVENT" if event else "wk16 re-test"
    phases = [
        ("Foundation — movement + base", ["wk1 learn", "wk2", "wk3", "wk4 first deload"]),
        ("Build — linear add + easy aerobic", ["wk5", "wk6", "wk7", "wk8 deload"]),
        ("Specific — longer continuous work", ["wk9", "wk10", "wk11", "wk12 deload"]),
        (final_phase, ["wk13", "wk14 peak", "wk15 sharpen", final_week]),
    ]
    waves = [
        wave.model_copy(
            update={
                "days_override": _sessions(i, athlete, tier, days, endurance_goal, obstacle, ruck)
            }
        )
        for i, wave in enumerate(phase_waves(phases))
    ]
    has_aerobic_day = days >= 4 or endurance_goal
    aerobic = (
        [
            TableRow(cells=[f"Wk {i * 4 + 1}-{i * 4 + 4}", _run_text(i), _long_text(i, ruck)])
            for i in range(4)
        ]
        if has_aerobic_day
        else []
    )
    plan = CyclePlan(
        title=title,
        subtitle=(
            f"{weeks} weeks  •  4 phases × 4 weeks  •  Novice linear progression  •  "
            f"{days} days/week  •  Built from baseline (BW {athlete.bodyweight_lb:g}, "
            f"age {athlete.age}, {athlete.training_age_months or 0} mo training age)"
        ),
        goals=goals,
        program_model="linear_novice",
        maf_cap_bpm=maf_cap,
        aerobic_build=aerobic,
        aerobic_headers=["Phase", "Run/walk session", "Long session"],
        nutrition=_nutrition(athlete, deficit),
        day_template=_sessions(0, athlete, tier, days, endurance_goal, obstacle, ruck),
        waves=waves,
    )
    return apply_restrictions(plan, restrictions or [])
