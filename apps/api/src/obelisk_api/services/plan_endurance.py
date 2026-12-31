"""Marathon block (Pfitzinger-style base/build/peak/taper), 16 weeks.

Volumes scale from the athlete's own current weekly mileage, the number of run
days follows their availability, and pace language is tied to the athlete's
stated goal time rather than any fixed target.
"""

from __future__ import annotations

import math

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
    blocked_patterns,
    clamp_days,
    normalize_equipment,
    note,
    phase_waves,
    week_from_sessions,
)
from obelisk_api.tools.deterministic import compute_macros, compute_maf

MIN_BASE_MPW = 20
# The most weekly mileage a schedule can sensibly hold, by number of run days.
_MAX_MPW_FOR_DAYS: dict[int, int] = {3: 36, 4: 48, 5: 65, 6: 90}
# Fraction of the way from starting to peak mileage reached in each phase's
# biggest week; the taper drops back to ~60% of peak.
_PHASE_BUILD: tuple[float, ...] = (0.15, 0.6, 1.0)
_TAPER_FRACTION = 0.6

# Run sessions placed on weekdays, by number of run days.
# With fewer run days, the long run and the quality day each carry a bigger share.
_LONG_SHARE: dict[int, float] = {6: 0.30, 5: 0.30, 4: 0.35, 3: 0.40}
_QUALITY_SHARE: dict[int, float] = {6: 0.15, 5: 0.15, 4: 0.20, 3: 0.25}
_EASY_WEIGHTS: dict[str, float] = {"EASY": 1.0, "MED": 1.3, "STEADY": 1.0, "REC": 0.6}

_LAYOUTS: dict[int, dict[str, str]] = {
    6: {"Mon": "EASY", "Tue": "Q1", "Wed": "MED", "Thu": "Q2", "Fri": "REC", "Sat": "LONG"},
    5: {"Mon": "EASY", "Tue": "Q1", "Wed": "MED", "Thu": "Q2", "Sat": "LONG"},
    4: {"Mon": "EASY", "Tue": "Q1", "Thu": "STEADY", "Sat": "LONG"},
    3: {"Tue": "Q1", "Thu": "STEADY", "Sat": "LONG"},
}


def _phase_mileage(start: int, peak: int) -> list[int]:
    build = [round(start + (peak - start) * f) for f in _PHASE_BUILD]
    return [*build, round(peak * _TAPER_FRACTION)]


def _long_runs(mileage: list[int], long_peak: int, share: float) -> list[int]:
    """Long run per phase: a share of that phase's weekly mileage, capped at the peak."""
    longs = [min(long_peak, max(6, round(share * m))) for m in mileage[:3]]
    longs[2] = long_peak
    return [*longs, max(6, round(long_peak * 0.6))]


def _easy_miles(
    layout: dict[str, str], weekly_mi: int, long_mi: int, quality_mi: int
) -> dict[str, int]:
    """Split the mileage left after the long run and quality days across the easy days."""
    keys = [key for key in layout.values() if key in _EASY_WEIGHTS]
    quality_days = sum(1 for key in layout.values() if key in ("Q1", "Q2"))
    remaining = max(0, weekly_mi - long_mi - quality_days * quality_mi)
    total_weight = sum(_EASY_WEIGHTS[key] for key in keys) or 1.0
    cap = max(2, long_mi - 1)  # an easy day is never longer than the long run
    return {
        key: min(cap, max(2, round(remaining * _EASY_WEIGHTS[key] / total_weight))) for key in keys
    }


def _nutrition(athlete: Athlete, peak_mileage: int) -> NutritionProfile:
    bw = athlete.bodyweight_lb
    # Endurance: protein 0.75 g/lb; carbs and calories scale with the day's run load
    # AND with how much the athlete actually runs (30 mpw -> 60+ mpw).
    load = max(0.0, min(1.0, (peak_mileage - 30) / 30))
    day_carbs: dict[str, float] = {
        "rest": 1.5 + 0.5 * load,
        "light": 2.0 + 1.0 * load,
        "moderate": 2.5 + 1.5 * load,
        "hard": 3.0 + 2.0 * load,
    }
    day_cal: dict[str, float] = {
        "rest": 15.0 + 1.0 * load,
        "light": 17.0 + 2.0 * load,
        "moderate": 18.0 + 4.0 * load,
        "hard": 20.0 + 6.0 * load,
    }
    endurance_days: list[DayType] = ["rest", "light", "moderate", "hard"]
    carbs = {
        day: compute_macros(
            bw, day, protein_g_per_lb=0.75, carb_g_per_lb=day_carbs[day], cal_per_lb=day_cal[day]
        )["carbs_g"]
        for day in endurance_days
    }
    protein_g = compute_macros(bw, "moderate", protein_g_per_lb=0.75)["protein_g"]
    cal_low = round(day_cal["rest"] * bw)
    cal_high = round(day_cal["hard"] * bw)
    notes = [
        f"Carb-periodized for mileage. Long-run / quality days: ~{day_carbs['hard']:.1f} g/lb = "
        f"{carbs['hard']} g carbs. Easy days: ~{day_carbs['light']:.1f} g/lb = {carbs['light']} g. "
        f"Recovery/rest: ~{day_carbs['rest']:.1f} g/lb = {carbs['rest']} g.",
        f"Protein: 0.75 g/lb = {protein_g} g/day — enough for a runner; more just displaces carbs.",
        f"Calories: ~{cal_low:,} on rest days up to ~{cal_high:,} on the biggest days, to support "
        f"up to {peak_mileage} mpw; don't diet inside a marathon build.",
        "Carb-load the 2-3 days before the race (and your longest runs): push toward 5 g/lb, "
        "lower fat/fiber.",
        "Practice race fueling on long runs: 30-60 g carb/hr (gels/drink). Train the gut.",
        "Daily fat ≥0.4 g/lb for hormones; keep it low immediately around runs.",
    ]
    return NutritionProfile(
        calories_low=cal_low,
        calories_high=cal_high,
        protein_g=protein_g,
        carbs_by_day=carbs,
        fat_floor_g=round(0.4 * bw),
        notes=notes,
    )


_STRENGTH_ITEMS: dict[Equipment, tuple[tuple[str, tuple[MovementPattern, ...]], ...]] = {
    "full_gym": (
        ("back squat", ("squat",)),
        ("deadlift", ("hinge",)),
        ("press", ("press", "overhead")),
    ),
    "home_gym": (
        ("back squat", ("squat",)),
        ("deadlift", ("hinge",)),
        ("press", ("press", "overhead")),
    ),
    "minimal": (
        ("goblet squat", ("squat",)),
        ("DB Romanian deadlift", ("hinge",)),
        ("DB press", ("press", "overhead")),
    ),
    "bodyweight": (
        ("split squat", ("squat",)),
        ("single-leg RDL", ("hinge",)),
        ("push-ups", ("press",)),
    ),
}
_DURABILITY_ITEMS: tuple[tuple[str, tuple[MovementPattern, ...]], ...] = (
    ("single-leg RDL", ("hinge",)),
    ("step-ups", ("squat",)),
    ("hip/glute work", ()),
    ("calf/Achilles eccentrics", ()),
)
_TRUNK_ONLY = "Trunk stability circuit: side plank, dead bug, bird dog — 2 easy rounds."


def _allowed(
    items: tuple[tuple[str, tuple[MovementPattern, ...]], ...], blocked: set[MovementPattern]
) -> list[str]:
    return [name for name, patterns in items if not (set(patterns) & blocked)]


def _strength_block(tier: Equipment, blocked: set[MovementPattern]) -> TrainingBlock:
    """Maintenance strength, built only from movements the athlete's injuries allow."""
    lifts = _allowed(_STRENGTH_ITEMS[tier], blocked)
    if not lifts:
        return note("Easy Strength — trunk only", _TRUNK_ONLY)
    effort = (
        "@ ~80%, never to failure"
        if tier in ("full_gym", "home_gym")
        else "easy, 3 reps in reserve"
    )
    text = (
        f"{' + '.join(lifts).capitalize()}, {effort}. Submaximal and frequent (Pavel Easy "
        "Strength); leaves the legs fresh for running. (Brief §3.3)"
    )
    return note("Easy Strength — 2×5", text)


def _durability_block(blocked: set[MovementPattern]) -> TrainingBlock:
    work = _allowed(_DURABILITY_ITEMS, blocked)
    return note(
        "Durability strength (light)",
        f"{', '.join(work).capitalize()}. Injury insurance only — no max effort. Strength "
        "bends to maintenance here (Brief §3.2).",
    )


def _days(
    phase_idx: int,
    maf_cap: int,
    run_days: int,
    weekly_mi: int,
    long_mi: int,
    tier: Equipment,
    goal_time: str | None,
    blocked: set[MovementPattern],
) -> list[TrainingDay]:
    """One Mon-Sun week for a phase; distances scale from that phase's weekly mileage."""
    layout = _LAYOUTS[run_days]
    quality_mi = max(3, round(_QUALITY_SHARE[run_days] * weekly_mi))
    easy = _easy_miles(layout, weekly_mi, long_mi, quality_mi)
    easy_mi = easy.get("EASY", easy.get("STEADY", 3))
    medium_mi = easy.get("MED", easy_mi)
    recovery_mi = easy.get("REC", 2)
    mp = f" (goal {goal_time})" if goal_time else ""
    tue_quality = [
        "Tempo: 20-30 min @ LT (half-marathon effort, comfortably hard), with warm-up and cool-down.",
        "Tempo: 30-40 min @ LT, or 2×15 min @ LT with 3' jog.",
        "VO2: 5×1000 m @ 5K race pace w/ 3' jog; or 6×800 m.",
        "Sharpening: 3-4 mi @ marathon pace + 4×100 m strides. Stay fresh.",
    ][phase_idx]
    thu_quality = [
        "Easy + 6×100 m strides after.",
        f"Marathon-pace: ~{quality_mi} mi total with the middle half @ MP{mp}.",
        "Threshold: 2×2 mi @ LT w/ 3' jog. Last hard week.",
        "Easy 4-5 mi + strides. Race is the hard effort.",
    ][phase_idx]
    long_run = [
        f"Long run {long_mi} mi easy (≤MAF). Time on feet.",
        f"Long run {long_mi} mi; final 20-25% @ MP{mp} from wk8.",
        f"Long run builds to {long_mi} mi peak (wk11-12); middle third @ MP{mp}.",
        f"Cutback: {long_mi} mi → shorter each week → race. Keep legs sharp, not tired.",
    ][phase_idx]
    strength = _strength_block(tier, blocked)
    durability = _durability_block(blocked)
    has_mon = "EASY" in layout.values()
    has_fri = "REC" in layout.values()

    sessions: dict[str, TrainingDay] = {}
    for day, key in layout.items():
        if key == "EASY":
            sessions[day] = TrainingDay(
                day=day,
                session="Easy + strength #1",
                blocks=[
                    note(
                        f"Easy run {easy_mi} mi",
                        f"Z1-Z2, ≤{maf_cap} bpm. Truly easy — this is the 80%.",
                        "run",
                    ),
                    strength,
                ],
            )
        elif key == "Q1":
            blocks = [
                note(f"Workout (~{quality_mi} mi with warm-up and cool-down)", tue_quality, "run")
            ]
            if not has_mon:
                blocks.append(strength)
            sessions[day] = TrainingDay(day=day, session="Quality #1", blocks=blocks)
        elif key == "MED":
            sessions[day] = TrainingDay(
                day=day,
                session="Medium-long easy",
                blocks=[
                    note(
                        f"Easy {medium_mi} mi",
                        f"Z2, ≤{maf_cap} bpm. Recover from Tuesday.",
                        "run",
                    )
                ],
            )
        elif key == "Q2":
            blocks = [
                note(f"Workout (~{quality_mi} mi with warm-up and cool-down)", thu_quality, "run")
            ]
            if not has_fri:
                blocks.append(durability)
            sessions[day] = TrainingDay(day=day, session="Quality #2", blocks=blocks)
        elif key == "STEADY":
            sessions[day] = TrainingDay(
                day=day,
                session="Easy + durability",
                blocks=[
                    note(
                        f"Easy run {easy_mi} mi + 6×100 m strides",
                        f"Z2, ≤{maf_cap} bpm. One quality day a week is enough on this schedule.",
                        "run",
                    ),
                    durability,
                ],
            )
        elif key == "REC":
            sessions[day] = TrainingDay(
                day=day,
                session="Recovery + strength #2",
                blocks=[
                    note(
                        f"Recovery run {recovery_mi} mi",
                        "Very easy or off. Legs should feel better after.",
                        "run",
                    ),
                    durability,
                ],
            )
        else:
            sessions[day] = TrainingDay(
                day=day, session="Long run", blocks=[note("Long run", long_run, "run")]
            )
    return week_from_sessions(sessions)


def build_endurance_block_plan(
    athlete: Athlete,
    title: str,
    goals: list[str],
    peak_mileage: int | None = None,
    long_run_peak_mi: int | None = None,
    weeks: int = 16,
    *,
    days_per_week: int | None = None,
    goal_time: str | None = None,
    current_weekly_mileage: float | None = None,
    restrictions: list[Restriction] | None = None,
) -> CyclePlan:
    """A marathon block scaled to this athlete's running base.

    Requires ``current_weekly_mileage`` on the athlete (never assumed). Peak
    mileage defaults to +40% over the current base and may not exceed +60%.
    ``goal_time`` (e.g. "3:45") is the athlete's own target, used only as a label.
    """
    if restrictions and "run" in restrictions:
        raise ValueError(
            "marathon_block cannot be built around a running restriction. Do not program "
            "a marathon build; recommend the athlete see a sports-medicine clinician, and "
            "offer a low-impact plan (linear_novice with restrictions=['run']) meanwhile."
        )
    base = (
        current_weekly_mileage
        if current_weekly_mileage is not None
        else athlete.current_weekly_mileage
    )
    if base is None:
        raise ValueError(
            "marathon_block needs the athlete's current weekly mileage, and none is on "
            "file. Ask the athlete how many miles per week they run now, then pass it as "
            "current_weekly_mileage — never assume."
        )
    if not math.isfinite(base) or base <= 0:
        raise ValueError(f"current weekly mileage must be a positive number, got {base!r}.")
    start_mpw = int(base)
    if start_mpw < MIN_BASE_MPW:
        raise ValueError(
            f"marathon_block needs a running base of at least {MIN_BASE_MPW} miles/week; this "
            f"athlete runs {start_mpw}. Use program_model='linear_novice' to build the base first."
        )
    run_days = clamp_days(days_per_week, athlete.days_per_week, 3, 6)
    day_limit = _MAX_MPW_FOR_DAYS[run_days]
    if start_mpw > day_limit:
        raise ValueError(
            f"{start_mpw} miles/week does not fit on {run_days} run days (limit {day_limit}). "
            "Ask the athlete how many days they actually run and pass a higher days_per_week."
        )
    ceiling = min(round(start_mpw * 1.6), day_limit)
    peak = peak_mileage if peak_mileage is not None else min(round(start_mpw * 1.4), day_limit)
    if peak < start_mpw or peak > ceiling:
        raise ValueError(
            f"peak_mileage {peak} is outside the safe range for a {start_mpw} mpw base on "
            f"{run_days} run days ({start_mpw}-{ceiling}). Choose a peak within that range."
        )
    share = _LONG_SHARE[run_days]
    long_cap = min(22, max(8, round((share + 0.05) * peak)))
    long_limit = min(22, max(long_cap, round(0.5 * peak)))
    long_peak = long_run_peak_mi if long_run_peak_mi is not None else long_cap
    if long_peak < 8 or long_peak > long_limit:
        raise ValueError(
            f"long_run_peak_mi {long_peak} is outside the supported range for a {peak} mpw "
            f"peak (8-{long_limit})."
        )
    blocked = blocked_patterns(restrictions or [])

    maf_cap = compute_maf(athlete.age)
    tier = normalize_equipment(athlete.equipment)
    mileage = _phase_mileage(start_mpw, peak)
    longs = _long_runs(mileage, long_peak, share)

    phases = [
        (
            "Base — aerobic volume",
            [
                f"{start_mpw} mpw",
                f"{round((start_mpw + mileage[0]) / 2)} mpw",
                f"{mileage[0]} mpw",
                "cutback",
            ],
        ),
        ("Build — LT + marathon pace", ["+LT work", "MP segments", f"{mileage[1]} mpw", "cutback"]),
        (
            f"Peak — VO2 + {long_peak}mi long",
            ["VO2", f"{peak} mpw", f"{long_peak}mi long", "cutback"],
        ),
        ("Taper — sharpen to race", ["taper -20%", "taper -40%", "race week", "RACE"]),
    ]
    waves = [
        wave.model_copy(
            update={
                "days_override": _days(
                    i, maf_cap, run_days, mileage[i], longs[i], tier, goal_time, blocked
                )
            }
        )
        for i, wave in enumerate(phase_waves(phases))
    ]
    quality = "2/wk" if run_days >= 5 else "1/wk"
    aerobic = [
        TableRow(
            cells=[
                "Wk 1-4 Base",
                f"{start_mpw}-{mileage[0]}",
                "tempo @ LT",
                f"{longs[0]} mi easy",
                f"80% easy ≤{maf_cap} bpm",
            ]
        ),
        TableRow(
            cells=[
                "Wk 5-8 Build",
                f"{mileage[0]}-{mileage[1]}",
                "tempo + MP segments",
                f"{longs[1]} mi, MP from wk8",
                "marathon-pace fitness",
            ]
        ),
        TableRow(
            cells=[
                "Wk 9-12 Peak",
                f"{mileage[1]}-{peak}",
                "VO2 (1km/800m) + LT",
                f"→{long_peak} mi peak",
                "highest load wk11-12",
            ]
        ),
        TableRow(
            cells=[
                "Wk 13-16 Taper",
                f"{round(peak * 0.8)}→{mileage[3]}→race",
                "short MP + strides",
                f"{longs[3]}→shorter→26.2",
                "freshness > fitness",
            ]
        ),
    ]
    target = f" → goal {goal_time}" if goal_time else ""
    plan = CyclePlan(
        title=title,
        subtitle=(
            f"{weeks} weeks  •  Base/Build/Peak/Taper  •  Marathon block  •  "
            f"PR {athlete.marathon_pr or 'n/a'}{target}  •  {run_days} run days  •  "
            f"from {start_mpw} mpw (BW {athlete.bodyweight_lb:g}, age {athlete.age})"
        ),
        goals=goals,
        program_model="marathon_block",
        maf_cap_bpm=maf_cap,
        aerobic_build=aerobic,
        aerobic_headers=["Phase", "Weekly mileage", f"Quality ({quality})", "Long run", "Notes"],
        nutrition=_nutrition(athlete, peak),
        day_template=_days(0, maf_cap, run_days, mileage[0], longs[0], tier, goal_time, blocked),
        waves=waves,
    )
    return apply_restrictions(plan, restrictions or [])
