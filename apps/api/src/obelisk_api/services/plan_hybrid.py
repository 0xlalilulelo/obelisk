"""Hybrid 5/3/1 program: concurrent barbell strength + aerobic base, 12 weeks.

The weekly layout follows the athlete's available training days, optional
modules (hangboard, loaded long day) switch on only when the athlete's own data
supports them, and every load is derived from the athlete's numbers.
"""

from __future__ import annotations

from typing import Literal

from obelisk_api.domain.models import (
    Athlete,
    CyclePlan,
    NutritionProfile,
    TableRow,
    TemplateName,
    TrainingBlock,
    TrainingDay,
    TrainingMaxRow,
    Wave,
    WeekScheme,
    WorkSet,
)
from obelisk_api.services.plan_common import (
    WEEKDAYS,
    Restriction,
    apply_restrictions,
    carry_load_per_hand,
    clamp_days,
    kettlebell_for,
    normalize_equipment,
    note,
    round_to,
)
from obelisk_api.tools.deterministic import (
    compute_macros,
    compute_maf,
    compute_training_max,
    get_periodization_template,
)

LongAerobic = Literal["ruck", "easy"]

DISPLAY_NAMES: dict[str, str] = {
    "back_squat": "Back Squat",
    "deadlift": "Deadlift",
    "bench_press": "Bench Press",
    "strict_press": "Strict Press",
    "front_squat": "Front Squat",
    "power_clean": "Power Clean",
    "trap_bar_deadlift": "Trap Bar Deadlift",
}

# Lower-body / posterior lifts grow faster than pressing lifts.
TM_INCREMENT: dict[str, int] = {
    "back_squat": 10,
    "front_squat": 10,
    "deadlift": 10,
    "trap_bar_deadlift": 10,
    "bench_press": 5,
    "strict_press": 5,
    "power_clean": 5,
}

TM_NOTES: dict[str, str] = {
    "back_squat": "Full depth, same style you tested",
    "bench_press": "Paused, some arch",
    "deadlift": "Conventional, 1 work set only — high stress",
    "strict_press": "Standing, no leg drive",
    "front_squat": "Used as squat #2 light/technique day",
    "power_clean": "Used 1x/wk as speed work (not main lift)",
}

# Order of lifts in the Overview training-max table.
_TM_ORDER: tuple[str, ...] = (
    "back_squat",
    "bench_press",
    "deadlift",
    "strict_press",
    "front_squat",
    "power_clean",
)
# The three main lifts the template is built around; the rest are optional.
_REQUIRED_LIFTS: tuple[str, ...] = ("back_squat", "bench_press", "deadlift")

_ACCESSORY_PRESS = [WorkSet(pct=0.60, reps=8), WorkSet(pct=0.70, reps=8), WorkSet(pct=0.70, reps=8)]
_LIGHT_TECHNIQUE = [WorkSet(pct=0.60, reps=5), WorkSet(pct=0.60, reps=5), WorkSet(pct=0.60, reps=5)]
_POWER_SPEED = [WorkSet(pct=0.65, reps=3) for _ in range(5)]

# Session keys placed on weekdays, by number of training days.
_LAYOUTS: dict[int, dict[str, str]] = {
    6: {"Mon": "A", "Tue": "E1", "Wed": "B", "Thu": "E2", "Fri": "C", "Sat": "L"},
    5: {"Mon": "A", "Tue": "E1", "Wed": "B", "Fri": "C", "Sat": "L"},
    4: {"Mon": "A", "Wed": "B", "Fri": "C", "Sat": "L"},
    3: {"Mon": "A", "Wed": "B", "Fri": "C"},
    2: {"Mon": "AB", "Thu": "C"},
}
# Which sessions carry the two weekly hangboard sessions, in order of preference.
_HANGBOARD_PREFERENCE: tuple[str, ...] = ("E2", "L", "E1", "B", "C", "A", "AB")


def _est_1rm(athlete: Athlete) -> dict[str, int]:
    """Tested barbell 1RMs. Squat, bench and deadlift are required — the hybrid
    model must not be used without them. The other lifts are optional."""
    rm = athlete.estimated_1rm
    if rm is None:
        raise ValueError(
            "hybrid_531 requires tested barbell 1RMs, but this athlete has none. "
            "Use program_model='linear_novice' (or 'marathon_block') instead."
        )
    values = {key: getattr(rm, key) for key in _TM_ORDER}
    missing = [key for key in _REQUIRED_LIFTS if values[key] is None]
    if missing:
        raise ValueError(
            f"hybrid_531 requires tested 1RMs for squat, bench and deadlift; missing: "
            f"{', '.join(missing)}. Ask the athlete, or use program_model='linear_novice'."
        )
    return {key: int(value) for key, value in values.items() if value is not None}


def _training_max_rows(est: dict[str, int], priorities: list[str]) -> list[TrainingMaxRow]:
    rows: list[TrainingMaxRow] = []
    for key in _TM_ORDER:
        if key not in est:
            continue
        tm1 = compute_training_max(est[key])
        inc = TM_INCREMENT[key]
        notes = TM_NOTES[key]
        if key in priorities:
            notes = f"{notes} — priority lift this cycle"
        rows.append(
            TrainingMaxRow(
                lift_key=key,
                display_name=DISPLAY_NAMES[key],
                est_1rm=est[key],
                tm_wave1=tm1,
                tm_wave2=tm1 + inc,
                tm_wave3=tm1 + 2 * inc,
                increment=inc,
                notes=notes,
            )
        )
    return rows


def _loading_scheme(template_name: TemplateName) -> list[WeekScheme]:
    template = get_periodization_template(template_name)
    return [
        WeekScheme(
            label=week["label"],
            is_deload=week["is_deload"],
            main_sets=[
                WorkSet(pct=s["pct"], reps=s["reps"], amrap=s["amrap"]) for s in week["main_sets"]
            ],
        )
        for week in template["weeks"]
    ]


def _pullup_note(max_strict: int | None) -> str:
    if max_strict is None:
        return (
            "Pull-up progression, 4 sets: strict reps if you have them (stop 2 short of "
            "failure), otherwise band-assisted reps or 5 s negatives x 3-5."
        )
    if max_strict <= 2:
        return "Band-assisted pull-ups or 5 s negatives, 4 sets x 3-5. Build toward 5 strict."
    if max_strict < 8:
        reps = max(2, max_strict // 2)
        return (
            f"Strict pull-ups, 4 sets x {reps} reps at bodyweight. "
            "Add a rep per set before adding load."
        )
    return "Strict pull-ups, 4 sets x 5 reps with 5-lb belt (or BW if 5 lb impossible)."


def _session_a(athlete: Athlete, est: dict[str, int], bench_priority: bool) -> list[TrainingBlock]:
    blocks: list[TrainingBlock] = [
        TrainingBlock(
            label="Back Squat — main", kind="main", lift_key="back_squat", patterns=["squat"]
        ),
    ]
    if "strict_press" in est:
        blocks.append(
            TrainingBlock(
                label="Strict Press — accessory",
                kind="accessory",
                lift_key="strict_press",
                accessory_sets=_ACCESSORY_PRESS,
                patterns=["overhead"],
            )
        )
    else:
        blocks.append(
            note(
                "DB overhead press — accessory",
                "3 sets x 8, leave 2 reps in reserve. (No tested strict-press 1RM on file.)",
                "overhead",
            )
        )
    blocks.append(note("Pull-ups", _pullup_note(athlete.max_strict_pullups), "hang"))
    if bench_priority:
        blocks.append(
            note(
                "DB bench press — accessory (bench priority)",
                "4 sets x 8-10 reps, controlled tempo. Extra pressing volume for the priority lift.",
                "press",
            )
        )
    bell = kettlebell_for(athlete.bodyweight_lb)
    blocks.append(
        note(
            "Optional finisher",
            f"3 rounds: 10 KB swings {bell}# + 10 push-ups, no rest. 5 min.",
            "hinge",
            "press",
        )
    )
    return blocks


def _session_b() -> list[TrainingBlock]:
    return [
        TrainingBlock(
            label="Bench Press — main", kind="main", lift_key="bench_press", patterns=["press"]
        ),
        TrainingBlock(
            label="Back Squat — light technique",
            kind="accessory",
            lift_key="back_squat",
            accessory_sets=_LIGHT_TECHNIQUE,
            patterns=["squat"],
        ),
        note("DB row", "4 sets x 10 each side, heavy. 60s rest.", "pull"),
        note("Face pulls + band pull-aparts", "3 sets x 15 each, supersetted."),
    ]


def _session_c(athlete: Athlete, est: dict[str, int]) -> list[TrainingBlock]:
    blocks: list[TrainingBlock] = [
        TrainingBlock(
            label="Deadlift — main", kind="main", lift_key="deadlift", patterns=["hinge"]
        ),
        TrainingBlock(
            label="Bench Press — light",
            kind="accessory",
            lift_key="bench_press",
            accessory_sets=_LIGHT_TECHNIQUE,
            patterns=["press"],
        ),
    ]
    if "power_clean" in est:
        blocks.append(
            TrainingBlock(
                label="Power Clean — speed",
                kind="accessory",
                lift_key="power_clean",
                accessory_sets=_POWER_SPEED,
                patterns=["hinge"],
            )
        )
    else:
        blocks.append(
            note(
                "Speed work",
                "5 sets x 3 box jumps or med-ball slams, full recovery. Fast, never grinding.",
                "jump",
            )
        )
    load = carry_load_per_hand(athlete.bodyweight_lb)
    blocks.append(
        note("Loaded carry", f"3 sets x 50m farmer carry @ 2×{load}# DB, fast walk.", "carry")
    )
    return blocks


def _session_ab(athlete: Athlete) -> list[TrainingBlock]:
    return [
        TrainingBlock(
            label="Back Squat — main", kind="main", lift_key="back_squat", patterns=["squat"]
        ),
        TrainingBlock(
            label="Bench Press — main", kind="main", lift_key="bench_press", patterns=["press"]
        ),
        note("Pull-ups", _pullup_note(athlete.max_strict_pullups), "hang"),
        note("DB row", "3 sets x 10 each side. 60s rest.", "pull"),
    ]


def _long_block(mode: LongAerobic) -> TrainingBlock:
    if mode == "ruck":
        return note(
            "Long pack hike", "See aerobic-build table. 25-35# pack. Cap at MAF HR.", "ruck"
        )
    return note(
        "Long easy aerobic",
        "See aerobic-build table. Run, hike or bike — your choice. Cap at MAF HR.",
        "aerobic",
    )


def _hangboard_days(layout: dict[str, str]) -> list[str]:
    """The (up to two) weekdays that carry a hangboard session, in week order."""
    by_session = {session: day for day, session in layout.items()}
    chosen = [by_session[s] for s in _HANGBOARD_PREFERENCE if s in by_session][:2]
    return sorted(chosen, key=WEEKDAYS.index)


def _hangboard_blocks(day: str, hang_days: list[str]) -> list[TrainingBlock]:
    if day not in hang_days:
        return []
    if day == hang_days[0]:
        return [
            note(
                "Hangboard — Hörst 7-53",
                "3 sets x 6 hangs. 7s on / 53s off. Add weight when last set is clean.",
                "hang",
            ),
            note(
                "Antagonist work",
                "Band ext rot 3x12 + scap pull-ups 3x10 + narrow push-ups 3x12 + wrist ext 3x15.",
                "hang",
                "press",
            ),
        ]
    first = hang_days[0]
    return [
        note(
            "Hangboard — Hörst 7-53",
            f"3 sets x 6 hangs. Same load as {first} (or +5 lb if {first} went clean).",
            "hang",
        )
    ]


def _rest(day: str) -> TrainingDay:
    return TrainingDay(
        day=day,
        session="Rest",
        blocks=[
            note("Active recovery optional", "20 min walk + 15 min mobility on any tight spots.")
        ],
    )


def _build_day(
    day: str,
    session: str,
    athlete: Athlete,
    est: dict[str, int],
    priorities: list[str],
    long_mode: LongAerobic,
    hang_days: list[str],
    aerobic_finisher: TrainingBlock | None,
) -> TrainingDay:
    hang = _hangboard_blocks(day, hang_days)
    suffix = " + Hangboard" if hang else ""
    if session == "E1":
        blocks = [
            note(
                "MAF run/bike/ruck",
                "See Overview aerobic-build table for duration. Cap at MAF HR.",
                "aerobic",
            )
        ]
        return TrainingDay(day=day, session=f"MAF Aerobic{suffix}", blocks=blocks + hang)
    if session == "E2":
        blocks = [note("MAF or 30/30 (see Overview)", "Per aerobic-build table.", "aerobic")]
        return TrainingDay(day=day, session=f"Aerobic{suffix}", blocks=blocks + hang)
    if session == "L":
        name = "Long Pack" if long_mode == "ruck" else "Long Aerobic"
        return TrainingDay(
            day=day, session=f"{name}{suffix}", blocks=[_long_block(long_mode), *hang]
        )
    strength: dict[str, tuple[str, list[TrainingBlock]]] = {
        "A": ("Strength A", _session_a(athlete, est, "bench_press" in priorities)),
        "B": ("Strength B", _session_b()),
        "C": ("Strength C", _session_c(athlete, est)),
        "AB": ("Strength A+B", _session_ab(athlete)),
    }
    name, blocks = strength[session]
    extra = [aerobic_finisher] if aerobic_finisher is not None else []
    return TrainingDay(day=day, session=f"{name}{suffix}", blocks=[*blocks, *hang, *extra])


def _schedule_rows(
    layout: dict[str, str], est: dict[str, int], long_mode: LongAerobic, hang_days: list[str]
) -> list[TableRow]:
    speed = "Power Clean speed" if "power_clean" in est else "speed work"
    long_desc = (
        "Long pack hike (60 → 120 min @ 25-35#)"
        if long_mode == "ruck"
        else "Long easy aerobic (60 → 120 min)"
    )
    descriptions = {
        "A": "Strength A — Squat main + Press accessory + pulling",
        "B": "Strength B — Bench main + Squat light + rows",
        "C": f"Strength C — Deadlift main + Bench light + {speed}",
        "AB": "Strength A+B — Squat main + Bench main + pulling",
        "E1": "MAF aerobic — build 30 → 60 min over the cycle",
        "E2": "MAF aerobic (Wk 1-6) → 30/30 intervals (Wk 7-12)",
        "L": long_desc,
    }
    rows: list[TableRow] = []
    for day in WEEKDAYS:
        session = layout.get(day)
        if session is None:
            rows.append(TableRow(cells=[day, "Rest"]))
            continue
        text = descriptions[session]
        if day in hang_days:
            text = f"{text} + Hangboard #{hang_days.index(day) + 1}"
        rows.append(TableRow(cells=[day, text]))
    return rows


def _aerobic_build(layout: dict[str, str]) -> list[TableRow]:
    sessions = set(layout.values())
    if "L" not in sessions:
        return []
    rows = [
        ("Wk 1-2", "30-40 min", "60 min", "60 min", "MAF Tue+Thu, Sat long"),
        ("Wk 3-4", "40-50 min", "75 min", "75 min", "Build slowly"),
        ("Wk 5-6", "50 min", "90 min", "90 min", "Re-test MAF end of Wk 6"),
        ("Wk 7-8", "50 min", "Intervals: 30/30 × 2×10", "100 min", "Intro 30/30 — after RHR drops"),
        ("Wk 9-10", "60 min", "30/30 × 2×15", "110 min", ""),
        ("Wk 11", "60 min", "30/30 × 1×20", "120 min", ""),
        ("Wk 12 (deload)", "30 min", "30 min", "60 min", "Final week — easy only"),
    ]
    present = (True, "E1" in sessions, "E2" in sessions, True, True)
    if all(present):
        return [TableRow(cells=list(r)) for r in rows]
    notes = ("Sat long only", "Build slowly", "Re-test MAF end of Wk 6", "", "", "", "Easy only")
    if "E1" in sessions:
        notes = ("MAF Tue, Sat long", *notes[1:])
    return [
        TableRow(
            cells=[
                *[cell if keep else "—" for cell, keep in zip(r[:4], present[:4], strict=True)],
                notes[i],
            ]
        )
        for i, r in enumerate(rows)
    ]


def _hangboard_notes(athlete: Athlete) -> list[str]:
    protocol = (
        "Protocol: 20mm edge, half-crimp, 7s hang / 53s rest, 6 hangs per set, 3 sets per session."
    )
    safety = [
        "ALWAYS warm up fingers fully (10-15 min) before loaded hangs.",
        "If pain or sharpness in fingers/forearms: STOP. 7-14 days of antagonist work only.",
    ]
    pct = athlete.lattice_20mm_load_pct_bw
    if pct is None or pct < 100:
        return [
            protocol,
            "Start load: bodyweight, or assisted (feet on a chair / band) if 7 s is not clean. "
            "Add 5 lb total whenever last set is clean.",
            "Re-test your max 7 s hang in Wk 13 before setting the next block's loads.",
            *safety,
        ]
    low = round_to(pct * 1.15, 5)
    high = low + 5
    add_low = round_to((low / 100 - 1) * athlete.bodyweight_lb, 10)
    add_high = round_to((high / 100 - 1) * athlete.bodyweight_lb, 10)
    return [
        protocol,
        "Start load: BW + 5 lb. Add 5 lb total whenever last set is clean.",
        f"Target by Wk 12: BW + {add_low}-{add_high} lb (~{low}-{high}% BW load). Re-test in Wk 13.",
        *safety,
    ]


def _nutrition(athlete: Athlete, loaded_long_day: bool) -> NutritionProfile:
    bw = athlete.bodyweight_lb
    carbs_by_day = {
        day: compute_macros(bw, day)["carbs_g"]  # type: ignore[arg-type]
        for day in ("rest", "light", "moderate", "hard")
    }
    cal_low = round(18 * bw)
    cal_high = round(20 * bw)
    protein_g = compute_macros(bw, "moderate")["protein_g"]
    fat_floor = round(0.4 * bw)
    long_overlay = (
        "Saturday long-pack overlay: electrolytes hourly, omega-3 3-6 g/day, "
        "sodium phosphate 1 g/3-4 hr if >2 hr."
        if loaded_long_day
        else "Long sessions over 90 min: electrolytes hourly and 30-60 g carbs per hour."
    )
    notes = [
        f"Calories: BW × 18-20 = {cal_low:,}-{cal_high:,} cal/day (maintenance, slight surplus on hard days).",
        f"Protein: 1.0 g/lb = {protein_g} g/day, split across 5-6 meals (~30-35 g/meal).",
        "Carbs (Renaissance scheme): Rest {r} • Light {l} • Moderate {m} • Hard {h} g/day.".format(
            r=carbs_by_day["rest"],
            l=carbs_by_day["light"],
            m=carbs_by_day["moderate"],
            h=carbs_by_day["hard"],
        ),
        f"Fat: fills remaining calories. Minimum 0.4 g/lb ({fat_floor} g).",
        "Peri-workout: 15% pre / 40% during-and-post / 35% post-post / 10% rest. Near-zero fat around training.",
        long_overlay,
        "Track BW twice/wk (Mon + Thu fasted). Target stable ±2 lb; aerobic goal supersedes mass gain.",
    ]
    return NutritionProfile(
        calories_low=cal_low,
        calories_high=cal_high,
        protein_g=protein_g,
        carbs_by_day=carbs_by_day,
        fat_floor_g=fat_floor,
        notes=notes,
    )


def _waves(tm_rows: list[TrainingMaxRow]) -> list[Wave]:
    waves: list[Wave] = []
    for w in range(1, 4):
        tms = {row.lift_key: (row.tm_wave1, row.tm_wave2, row.tm_wave3)[w - 1] for row in tm_rows}
        waves.append(
            Wave(wave_num=w, week_range=f"Wk {(w - 1) * 4 + 1}-{w * 4}", training_maxes=tms)
        )
    return waves


def build_default_plan(
    athlete: Athlete,
    title: str,
    goals: list[str],
    priority_lifts: list[str] | None = None,
    template_name: TemplateName = "531_bbb",
    *,
    days_per_week: int | None = None,
    include_hangboard: bool | None = None,
    long_aerobic: LongAerobic | None = None,
    restrictions: list[Restriction] | None = None,
) -> CyclePlan:
    """Assemble the deterministic hybrid 5/3/1 cycle for this athlete.

    ``days_per_week`` defaults to the athlete's profile (2-6 supported).
    ``include_hangboard`` defaults to on only when the athlete has finger-strength
    data; ``long_aerobic`` defaults to a loaded pack hike only when the athlete
    has ruck data. ``restrictions`` swaps out blocks that load an injured pattern.
    """
    if normalize_equipment(athlete.equipment) in ("bodyweight", "minimal"):
        raise ValueError(
            "hybrid_531 needs a barbell and rack, but this athlete's equipment is "
            f"'{athlete.equipment}'. Use program_model='linear_novice' (it adapts to "
            "equipment) and tell the athlete plainly that percentage-based barbell work "
            "is not available with their setup."
        )
    priorities = priority_lifts or []
    est = _est_1rm(athlete)
    tm_rows = _training_max_rows(est, priorities)
    maf_cap = compute_maf(athlete.age)
    days = clamp_days(days_per_week, athlete.days_per_week, 2, 6)
    layout = _LAYOUTS[days]

    hangboard = (
        include_hangboard
        if include_hangboard is not None
        else athlete.lattice_20mm_load_pct_bw is not None or athlete.max_bw_hang_sec is not None
    )
    long_mode: LongAerobic = long_aerobic or (
        "ruck" if athlete.ruck_60min_distance_mi_at_35lb is not None else "easy"
    )
    hang_days = _hangboard_days(layout) if hangboard else []
    finisher = (
        note(
            "Aerobic finisher",
            f"15-20 min easy at or under {maf_cap} bpm (bike, row or incline walk).",
            "aerobic",
        )
        if "L" not in layout.values()
        else None
    )
    day_template = [
        (
            _build_day(day, layout[day], athlete, est, priorities, long_mode, hang_days, finisher)
            if day in layout
            else _rest(day)
        )
        for day in WEEKDAYS
    ]
    rhr = f", RHR {athlete.resting_hr_bpm}" if athlete.resting_hr_bpm is not None else ""
    plan = CyclePlan(
        title=title,
        subtitle=(
            f"12 weeks  •  3 waves × 4 weeks  •  Built from baseline "
            f"(BW {athlete.bodyweight_lb:g}, age {athlete.age}{rhr})"
        ),
        goals=goals,
        program_model="hybrid_531",
        template_name=template_name,
        maf_cap_bpm=maf_cap,
        training_maxes=tm_rows,
        weekly_schedule=_schedule_rows(layout, est, long_mode, hang_days),
        loading_scheme=_loading_scheme(template_name),
        aerobic_build=_aerobic_build(layout),
        hangboard_notes=_hangboard_notes(athlete) if hangboard else [],
        nutrition=_nutrition(
            athlete, loaded_long_day=long_mode == "ruck" and "L" in layout.values()
        ),
        day_template=day_template,
        waves=_waves(tm_rows),
    )
    return apply_restrictions(plan, restrictions or [])
