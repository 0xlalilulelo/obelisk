"""Plans must fit the athlete in front of them, not the athletes the POC was tuned on.

Ten deliberately different athletes go through the builders. Each plan must use
the athlete's own training days, equipment and injuries, and must contain none
of the persona-specific content the original templates carried.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from obelisk_api.agent.block import Block, new_block_id
from obelisk_api.domain.models import Athlete, CyclePlan
from obelisk_api.services.planbuilder import (
    build_default_plan,
    build_endurance_block_plan,
    build_linear_novice_plan,
    infer_restrictions,
    normalize_equipment,
    validate_restrictions,
)
from obelisk_api.services.render import render_plan
from obelisk_api.tools.registry import dispatch

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GOLDEN = PROJECT_ROOT / "tests" / "golden" / "hybrid_sample_plan.json"

LIFTER_1RM = {"back_squat": 315, "bench_press": 225, "deadlift": 405}


def _athlete(**overrides: Any) -> Athlete:
    base: dict[str, Any] = {"name": "Test", "age": 30, "bodyweight_lb": 160, "days_per_week": 3}
    return Athlete.model_validate({**base, **overrides})


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _plan_text(plan: CyclePlan) -> str:
    """Every piece of text the athlete would read in the plan (values, not field names)."""
    return " | ".join(_strings(plan.model_dump())).lower()


def _training_days(plan: CyclePlan, week: int = 1) -> int:
    return sum(1 for day in plan.days_for_week(week) if day.session != "Rest")


def _strip_pattern(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_pattern(v) for k, v in value.items() if k != "patterns"}
    if isinstance(value, list):
        return [_strip_pattern(v) for v in value]
    return value


def _build(model: str, athlete: Athlete, **kwargs: Any) -> CyclePlan:
    if model == "hybrid_531":
        return build_default_plan(athlete, "T", ["g"], **kwargs)
    if model == "linear_novice":
        return build_linear_novice_plan(athlete, "T", ["g"], **kwargs)
    return build_endurance_block_plan(athlete, "T", ["g"], **kwargs)


# (id, program model, athlete overrides, expected training days)
TEN_ATHLETES: list[tuple[str, str, dict[str, Any], int]] = [
    ("novice_2day_bodyweight", "linear_novice", {"days_per_week": 2, "equipment": "bodyweight"}, 2),
    ("novice_3day_minimal_older", "linear_novice", {"equipment": "minimal", "age": 58}, 3),
    (
        "novice_4day_5k",
        "linear_novice",
        {"days_per_week": 4, "primary_goals": ["run a 5k"], "max_strict_pullups": 0},
        4,
    ),
    ("novice_7day_request", "linear_novice", {"days_per_week": 7, "equipment": "home_gym"}, 5),
    ("lifter_3day", "hybrid_531", {"estimated_1rm": LIFTER_1RM, "bodyweight_lb": 220}, 3),
    (
        "lifter_4day_heavy",
        "hybrid_531",
        {"estimated_1rm": LIFTER_1RM, "days_per_week": 4, "bodyweight_lb": 260, "age": 45},
        4,
    ),
    (
        "lifter_2day_light",
        "hybrid_531",
        {
            "estimated_1rm": {**LIFTER_1RM, "strict_press": 135},
            "days_per_week": 2,
            "bodyweight_lb": 125,
        },
        2,
    ),
    (
        "runner_3day_25mpw",
        "marathon_block",
        {"current_weekly_mileage": 25, "days_per_week": 3, "equipment": "bodyweight"},
        3,
    ),
    (
        "runner_5day_40mpw",
        "marathon_block",
        {"current_weekly_mileage": 40, "days_per_week": 5, "marathon_pr": "4:10"},
        5,
    ),
    ("runner_6day_60mpw", "marathon_block", {"current_weekly_mileage": 60, "days_per_week": 6}, 6),
]

# Content that belonged to the three POC personas and must not leak to anyone else.
PERSONA_LEAKS = (
    "tough mudder",
    "sub-3",
    "6:50",
    "3:45/km",
    "you have 5 strict",
    "10 lb loss",
    "hangboard",
    "pack hike",
    "65-72 mpw",
)


@pytest.mark.parametrize(
    ("model", "overrides", "expected_days"),
    [pytest.param(m, o, d, id=i) for i, m, o, d in TEN_ATHLETES],
)
def test_plan_fits_each_of_ten_athletes(
    model: str, overrides: dict[str, Any], expected_days: int, tmp_path: Path
) -> None:
    athlete = _athlete(**overrides)
    plan = _build(model, athlete)

    # Every week of the plan trains exactly as many days as the athlete can.
    weeks = len(plan.waves) * 4
    assert {_training_days(plan, w) for w in range(1, weeks + 1)} == {expected_days}
    assert len(plan.day_template) == 7

    text = _plan_text(plan)
    for leak in PERSONA_LEAKS:
        assert leak not in text, f"persona content leaked: {leak!r}"
    assert plan.maf_cap_bpm == 180 - athlete.age
    assert Path(render_plan(plan, str(tmp_path / "plan.xlsx"))).exists()


def test_sample_athlete_plan_is_unchanged_by_generalisation() -> None:
    """The validated reference athlete still gets the validated plan. The only
    intended wording change (one hangboard line) is reflected in the golden file."""
    data = json.loads((PROJECT_ROOT / "data" / "sample_athlete.json").read_text(encoding="utf-8"))
    plan = build_default_plan(
        Athlete.model_validate(data),
        title="Cycle 1 — Aerobic Base + Submaximal Strength",
        goals=["1. Bench priority.", "2. Pull-ups.", "3. Finger strength."],
        priority_lifts=["bench_press"],
    )
    assert _strip_pattern(plan.model_dump()) == json.loads(GOLDEN.read_text(encoding="utf-8"))


# --- equipment ---------------------------------------------------------------


def test_bodyweight_novice_gets_no_barbell_or_dumbbell_work() -> None:
    text = _plan_text(build_linear_novice_plan(_athlete(equipment="bodyweight"), "T", ["g"]))
    for word in ("barbell", "empty bar", "db ", "dumbbell", "deadlift", "lat pulldown", "sled"):
        assert word not in text


def test_minimal_equipment_novice_uses_dumbbells_not_barbell() -> None:
    text = _plan_text(build_linear_novice_plan(_athlete(equipment="minimal"), "T", ["g"]))
    assert "goblet squat" in text and "empty bar" not in text and "lat pulldown" not in text


def test_hybrid_refuses_without_a_barbell() -> None:
    with pytest.raises(ValueError, match="needs a barbell"):
        build_default_plan(_athlete(estimated_1rm=LIFTER_1RM, equipment="minimal"), "T", ["g"])


@pytest.mark.parametrize(
    ("raw", "tier"),
    [
        ("full_gym", "full_gym"),
        ("full_gym + treadmill + outdoor", "full_gym"),
        ("home_gym", "home_gym"),
        ("Garage with a rack", "home_gym"),
        ("minimal", "minimal"),
        ("a pair of dumbbells", "minimal"),
        ("dumbbells at home", "minimal"),
        ("home with a barbell and rack", "home_gym"),
        ("gym, no barbell", "minimal"),
        ("no gym", "bodyweight"),
        ("nothing", "bodyweight"),
        ("calisthenics park", "bodyweight"),
        ("pull-up bar", "bodyweight"),
        ("Planet Fitness", "full_gym"),
        ("a trampoline", "minimal"),
        ("bodyweight", "bodyweight"),
        ("none", "bodyweight"),
        (None, "full_gym"),
    ],
)
def test_normalize_equipment(raw: str | None, tier: str) -> None:
    assert normalize_equipment(raw) == tier


# --- athlete-derived details ---------------------------------------------------


def test_hybrid_needs_only_the_three_main_lifts() -> None:
    plan = build_default_plan(_athlete(estimated_1rm=LIFTER_1RM), "T", ["g"])
    assert [row.lift_key for row in plan.training_maxes] == [
        "back_squat",
        "bench_press",
        "deadlift",
    ]
    assert "power clean" not in _plan_text(plan)


def test_hybrid_still_requires_squat_bench_deadlift() -> None:
    with pytest.raises(ValueError, match="missing: deadlift"):
        build_default_plan(
            _athlete(estimated_1rm={"back_squat": 300, "bench_press": 200}), "T", ["g"]
        )


def test_hybrid_loads_scale_with_bodyweight() -> None:
    light = _plan_text(
        build_default_plan(_athlete(estimated_1rm=LIFTER_1RM, bodyweight_lb=120), "T", ["g"])
    )
    heavy = _plan_text(
        build_default_plan(_athlete(estimated_1rm=LIFTER_1RM, bodyweight_lb=250), "T", ["g"])
    )
    assert "kb swings 35#" in light and "2×50# db" in light
    assert "kb swings 70#" in heavy and "2×100# db" in heavy


def test_hangboard_and_ruck_only_when_the_athlete_has_that_data() -> None:
    plain = build_default_plan(_athlete(estimated_1rm=LIFTER_1RM, days_per_week=6), "T", ["g"])
    assert plain.hangboard_notes == [] and "pack" not in _plan_text(plain)

    climber = build_default_plan(
        _athlete(estimated_1rm=LIFTER_1RM, days_per_week=6, max_bw_hang_sec=20), "T", ["g"]
    )
    assert climber.hangboard_notes and "hangboard" in _plan_text(climber)

    forced = build_default_plan(
        _athlete(estimated_1rm=LIFTER_1RM, days_per_week=4),
        "T",
        ["g"],
        include_hangboard=True,
        long_aerobic="ruck",
    )
    sessions = [d.session for d in forced.day_template]
    assert sum("Hangboard" in s for s in sessions) == 2 and "Long Pack + Hangboard" in sessions


def test_novice_event_content_follows_the_athletes_objective() -> None:
    mudder = _plan_text(
        build_linear_novice_plan(
            _athlete(named_objective="Tough Mudder", days_per_week=5), "T", ["g"]
        )
    )
    assert "obstacle skills" in mudder and "ruck" in mudder and "tough mudder" in mudder
    general = _plan_text(build_linear_novice_plan(_athlete(days_per_week=5), "T", ["g"]))
    assert "obstacle" not in general and "ruck" not in general and "event" not in general


def test_novice_deficit_is_opt_in() -> None:
    athlete = _athlete(bodyweight_lb=200)
    maintenance = build_linear_novice_plan(athlete, "T", ["g"])
    cut = build_linear_novice_plan(athlete, "T", ["g"], deficit=True)
    assert "maintenance" in maintenance.nutrition.notes[0]
    assert "deficit" in cut.nutrition.notes[0]
    assert cut.nutrition.calories_low < maintenance.nutrition.calories_low


# --- marathon scaling ---------------------------------------------------------


def test_marathon_volumes_scale_from_the_athletes_own_mileage() -> None:
    plan = build_endurance_block_plan(
        _athlete(current_weekly_mileage=25, days_per_week=4), "T", ["g"]
    )
    text = _plan_text(plan)
    assert "25 mpw" in text and "35 mpw" in text  # +40% default peak
    assert "22 mi" not in text and "16-18 mi" not in text  # no 50-70 mpw assumptions
    assert "goal" not in plan.subtitle
    # Fuelling scales with mileage too: a 35 mpw peak is not fed like a 70 mpw peak.
    high = build_endurance_block_plan(
        _athlete(current_weekly_mileage=60, days_per_week=6), "T", ["g"]
    )
    assert plan.nutrition.carbs_by_day["hard"] < 0.75 * high.nutrition.carbs_by_day["hard"]
    assert plan.nutrition.calories_high < high.nutrition.calories_high


def test_marathon_goal_time_is_the_athletes_own() -> None:
    plan = build_endurance_block_plan(
        _athlete(current_weekly_mileage=40, days_per_week=5), "T", ["g"], goal_time="3:45"
    )
    assert "goal 3:45" in plan.subtitle and "goal 3:45" in _plan_text(plan)


@pytest.mark.parametrize(
    ("overrides", "kwargs", "message"),
    [
        ({}, {}, "current weekly mileage"),
        ({"current_weekly_mileage": 8}, {}, "at least 20"),
        ({"current_weekly_mileage": 30}, {"peak_mileage": 70}, "outside the safe range"),
        ({"current_weekly_mileage": 30}, {"long_run_peak_mi": 30}, "outside the supported range"),
        ({"current_weekly_mileage": 30}, {"restrictions": ["run"]}, "running restriction"),
    ],
)
def test_marathon_refuses_unsafe_or_unknown_inputs(
    overrides: dict[str, Any], kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        build_endurance_block_plan(_athlete(**overrides), "T", ["g"], **kwargs)


# --- marathon mileage maths ----------------------------------------------------


@pytest.mark.parametrize(
    ("run_days", "base"),
    [(3, 20), (3, 25), (4, 25), (4, 40), (5, 40), (5, 60), (6, 40), (6, 60), (6, 90)],
)
def test_marathon_daily_distances_add_up_and_stay_sane(run_days: int, base: int) -> None:
    from obelisk_api.services import plan_endurance as pe

    athlete = _athlete(current_weekly_mileage=base, days_per_week=run_days)
    plan = build_endurance_block_plan(athlete, "T", ["g"])
    assert _training_days(plan) == run_days

    peak = min(round(base * 1.4), pe._MAX_MPW_FOR_DAYS[run_days])
    mileage = pe._phase_mileage(base, peak)
    share = pe._LONG_SHARE[run_days]
    long_peak = min(22, max(8, round((share + 0.05) * peak)))
    longs = pe._long_runs(mileage, long_peak, share)
    layout = pe._LAYOUTS[run_days]
    quality_days = sum(1 for key in layout.values() if key in ("Q1", "Q2"))
    for weekly, long_mi in zip(mileage, longs, strict=True):
        quality = max(3, round(pe._QUALITY_SHARE[run_days] * weekly))
        easy = pe._easy_miles(layout, weekly, long_mi, quality)
        total = long_mi + quality_days * quality + sum(easy.values())
        # No easy day outruns the long run, and the week lands near its target
        # (never above it by more than rounding).
        assert all(2 <= miles < max(3, long_mi) for miles in easy.values())
        assert total <= weekly + 3
        assert quality <= long_mi + 2


@pytest.mark.parametrize(("run_days", "base"), [(3, 60), (3, 90), (4, 90), (5, 80)])
def test_marathon_refuses_mileage_that_does_not_fit_the_run_days(run_days: int, base: int) -> None:
    with pytest.raises(ValueError, match="does not fit"):
        build_endurance_block_plan(
            _athlete(current_weekly_mileage=base, days_per_week=run_days), "T", ["g"]
        )


def test_marathon_long_run_is_bounded_by_the_athletes_mileage() -> None:
    athlete = _athlete(current_weekly_mileage=20, days_per_week=5)
    with pytest.raises(ValueError, match="outside the supported range"):
        build_endurance_block_plan(athlete, "T", ["g"], long_run_peak_mi=22)
    with pytest.raises(ValueError, match="positive number"):
        build_endurance_block_plan(
            _athlete(current_weekly_mileage=float("inf"), days_per_week=5), "T", ["g"]
        )


def test_marathon_accepts_mileage_the_athlete_states_in_chat() -> None:
    plan = build_endurance_block_plan(
        _athlete(days_per_week=5), "T", ["g"], current_weekly_mileage=30
    )
    assert "from 30 mpw" in plan.subtitle


# --- injuries ------------------------------------------------------------------


def test_infer_restrictions_maps_known_injuries_and_reports_unknown_ones() -> None:
    restrictions, unknown = infer_restrictions(
        ["Left knee — meniscus repair 2024", "low back tightness", "vertigo"]
    )
    assert restrictions == ["squat", "run", "hinge"]
    assert unknown == ["vertigo"]


@pytest.mark.parametrize(
    "text",
    [
        "championship stress",
        "relationship issues",
        "whiplash",
        "miracle recovery",
        "backpacking blister",
        "discomfort in neck",
        "shipping injury",
    ],
)
def test_injury_words_inside_other_words_are_not_matched(text: str) -> None:
    restrictions, unknown = infer_restrictions([text])
    assert restrictions == [] and unknown == [text]  # flagged for the coach, not guessed


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("low back pain", {"hinge", "squat"}),
        ("herniated disc L5", {"hinge", "squat"}),
        ("hip impingement", {"squat", "hinge", "run"}),
        ("ACL reconstruction", {"squat", "run"}),
        ("sore knees", {"squat", "run"}),
        ("rotator cuff tear", {"overhead", "hang"}),
        ("tennis elbow", {"hang", "press"}),
        ("shin splints", {"run"}),
        ("A2 pulley strain", {"hang"}),
    ],
)
def test_common_injuries_restrict_the_movements_that_load_them(
    text: str, expected: set[str]
) -> None:
    restrictions, unknown = infer_restrictions([text])
    assert set(restrictions) == expected and unknown == []


def test_validate_restrictions_rejects_unknown_values() -> None:
    assert validate_restrictions(["squat", "run"]) == ["squat", "run"]
    with pytest.raises(ValueError, match="Unknown restriction"):
        validate_restrictions(["everything"])


def _all_blocks(plan: CyclePlan) -> list[Any]:
    weeks = len(plan.waves) * 4
    return [
        block
        for week in range(1, weeks + 1)
        for day in plan.days_for_week(week)
        for block in day.blocks
    ]


def _patterns(plan: CyclePlan) -> set[str]:
    return {pattern for block in _all_blocks(plan) for pattern in block.patterns}


def _prescribed_text(plan: CyclePlan) -> str:
    """What the athlete is told to do, ignoring the '(replaces: X)' audit trail."""
    parts = []
    for block in _all_blocks(plan):
        parts.append(block.label.split(" (replaces:")[0])
        parts.append(block.note or "")
    return " | ".join(parts).lower()


def test_back_injury_removes_every_loaded_squat_hinge_and_carry() -> None:
    athlete = _athlete(
        estimated_1rm={**LIFTER_1RM, "power_clean": 185},
        days_per_week=6,
        ruck_60min_distance_mi_at_35lb=4.0,
    )
    plain = build_default_plan(athlete, "T", ["g"])
    assert {"squat", "hinge", "carry", "ruck"} <= _patterns(plain)

    restrictions, _ = infer_restrictions(["low back pain"])
    restricted = build_default_plan(athlete, "T", ["g"], restrictions=restrictions)
    assert not ({"squat", "hinge", "carry", "ruck"} & _patterns(restricted))
    # Judge by what is actually prescribed, not by tags alone.
    text = _prescribed_text(restricted)
    for word in ("back squat", "deadlift", "power clean", "kb swings", "farmer carry", "pack hike"):
        assert word not in text, word
    lift_keys = {b.lift_key for b in _all_blocks(restricted) if b.kind != "note"}
    assert lift_keys <= {"bench_press", "strict_press"}
    assert restricted.weekly_schedule[-1].cells[0] == "Note"
    assert "Injury modifications are active" in restricted.aerobic_build[-1].cells[1]
    # The original plan object is untouched.
    assert {"squat", "hinge"} <= _patterns(plain)


def test_knee_injury_removes_running_jumping_and_the_pack_hike() -> None:
    athlete = _athlete(
        estimated_1rm=LIFTER_1RM, days_per_week=6, ruck_60min_distance_mi_at_35lb=4.0
    )
    restrictions, _ = infer_restrictions(["right knee meniscus"])
    text = _prescribed_text(build_default_plan(athlete, "T", ["g"], restrictions=restrictions))
    for word in ("back squat", "box jumps", "pack hike", "25-35#"):
        assert word not in text, word


def test_shoulder_injury_removes_hanging_and_overhead_work() -> None:
    athlete = _athlete(estimated_1rm=LIFTER_1RM, days_per_week=6, max_bw_hang_sec=20)
    restrictions, _ = infer_restrictions(["left shoulder labrum"])
    plan = build_default_plan(athlete, "T", ["g"], restrictions=restrictions)
    text = _prescribed_text(plan)
    assert plan.hangboard_notes == []
    for word in ("hangboard", "pull-ups", "scap pull", "overhead press", "strict press"):
        assert word not in text, word


def test_run_restriction_makes_a_novice_plan_low_impact() -> None:
    plan = build_linear_novice_plan(
        _athlete(days_per_week=5, named_objective="Tough Mudder"), "T", ["g"], restrictions=["run"]
    )
    text = _prescribed_text(plan)
    for word in ("run 1 min", "jog", "ruck @", "continuous easy run"):
        assert word not in text, word
    assert "no running impact" in text or "no pack load" in text


def test_marathon_strength_work_respects_restrictions() -> None:
    athlete = _athlete(current_weekly_mileage=40, days_per_week=6)
    plain = _prescribed_text(build_endurance_block_plan(athlete, "T", ["g"]))
    assert "back squat + deadlift + press" in plain and "single-leg rdl" in plain

    back = _prescribed_text(
        build_endurance_block_plan(athlete, "T", ["g"], restrictions=["hinge", "squat"])
    )
    for word in ("squat", "deadlift", "rdl", "step-ups"):
        assert word not in back, word
    assert "press" in back  # the unaffected lift stays

    everything = _prescribed_text(
        build_endurance_block_plan(
            athlete, "T", ["g"], restrictions=["hinge", "squat", "press", "overhead"]
        )
    )
    assert "trunk stability circuit" in everything and "@ ~80%" not in everything


# --- the drafting tool ----------------------------------------------------------


def _draft(
    athlete: Athlete, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **args: Any
) -> tuple[Block, str]:
    monkeypatch.setattr("obelisk_api.agent.block.RUNS_DIR", tmp_path / "runs")
    block = Block(block_id=new_block_id(), model="m", athlete=athlete)
    result = dispatch(block, "draft_cycle_plan", {"title": "T", "goals": ["g"], **args})
    return block, result


def test_draft_tool_applies_profile_injuries_and_flags_unknown_ones(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    athlete = _athlete(days_per_week=4, injuries=["right shoulder impingement", "vertigo"])
    block, result = _draft(athlete, monkeypatch, tmp_path, program_model="linear_novice")
    assert "Training days/week: 4 (profile: 4)" in result
    assert "Movement restrictions: overhead, hang" in result
    assert "UNRESOLVED" in result and "vertigo" in result
    assert block.current_plan is not None
    assert "overhead press" not in _prescribed_text(block.current_plan)


def test_draft_tool_cannot_switch_off_a_profile_injury(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    athlete = _athlete(injuries=["ACL reconstruction"], current_weekly_mileage=40, days_per_week=5)
    block, result = _draft(
        athlete, monkeypatch, tmp_path, program_model="marathon_block", restrictions=[]
    )
    assert "running restriction" in result and block.current_plan is None

    # A partial list adds to the profile's restrictions; it does not replace them.
    block, result = _draft(
        athlete, monkeypatch, tmp_path, program_model="linear_novice", restrictions=["overhead"]
    )
    assert "Movement restrictions: squat, run, overhead" in result


def test_draft_tool_takes_mileage_stated_in_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    athlete = _athlete(days_per_week=5)
    _, refused = _draft(athlete, monkeypatch, tmp_path, program_model="marathon_block")
    assert "error" in refused and "current weekly mileage" in refused
    block, _ = _draft(
        athlete, monkeypatch, tmp_path, program_model="marathon_block", current_weekly_mileage=35
    )
    assert block.current_plan is not None and "from 35 mpw" in block.current_plan.subtitle


def test_draft_tool_reports_when_days_cannot_be_honoured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, result = _draft(
        _athlete(days_per_week=7), monkeypatch, tmp_path, program_model="linear_novice"
    )
    assert "Training days/week: 5 (profile: 7)" in result and "NOTE:" in result


def test_draft_tool_defaults_to_no_deficit_and_rejects_bad_restrictions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    block, _ = _draft(_athlete(), monkeypatch, tmp_path, program_model="linear_novice")
    assert block.current_plan is not None
    assert "maintenance" in block.current_plan.nutrition.notes[0]
    _, bad = _draft(
        _athlete(), monkeypatch, tmp_path, program_model="linear_novice", restrictions=["all"]
    )
    assert "Unknown restriction" in bad


def test_swap_lift_on_a_two_day_plan_only_replaces_the_matching_lift(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    athlete = _athlete(estimated_1rm=LIFTER_1RM, days_per_week=2)
    block, _ = _draft(athlete, monkeypatch, tmp_path, program_model="hybrid_531")
    result = dispatch(
        block,
        "swap_lift",
        {"day": "Mon", "new_lift_key": "front_squat", "new_display_name": "Front Squat"},
    )
    assert "error" not in result.lower()
    staged = block.pending_plan
    assert staged is not None
    monday = staged.days_for_week(1)[0]
    mains = [(b.lift_key, b.patterns) for b in monday.blocks if b.kind == "main"]
    assert mains == [("front_squat", ["squat"]), ("bench_press", ["press"])]
