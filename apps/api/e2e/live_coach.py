"""Live check of the REAL coach: does the model use the tools the way the app needs?

Everything is real except sign-in: the FastAPI app, the agent loop, the tools and the
Anthropic API (this SPENDS API CREDIT — a few dollars at most; a hard cap stops the
run). The database is a throwaway SQLite file and every athlete is made up.

    uv run python e2e/live_coach.py [max_usd] [--gate-only]

Needs ANTHROPIC_API_KEY (repo-root .env). Exits non-zero if any check fails.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_DB = Path(tempfile.mkdtemp(prefix="obelisk-live-")) / "live.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB.as_posix()}"
os.environ["ENVIRONMENT"] = "development"
os.environ["RATE_LIMIT_ENABLED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from obelisk_api.agent.loop import require_client  # noqa: E402
from obelisk_api.auth.clerk import get_token_claims  # noqa: E402
from obelisk_api.db.base import Base, engine  # noqa: E402
from obelisk_api.deps import get_anthropic_client  # noqa: E402
from obelisk_api.main import create_app  # noqa: E402

# Sonnet-class list prices, USD per million tokens: a deliberate over-estimate guard.
_PRICE = {"in": 3.0, "out": 15.0, "cache_write": 3.75, "cache_read": 0.30}
_HINGES = {"deadlift", "trap_bar_deadlift", "power_clean"}


class BudgetExceededError(RuntimeError):
    pass


@dataclass
class Recorder:
    """Wraps the real client: records every tool call and stops at the spend cap."""

    real: Any
    max_usd: float
    spent_usd: float = 0.0
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @property
    def messages(self) -> Recorder:
        return self

    def create(self, **kwargs: Any) -> Any:
        if self.spent_usd >= self.max_usd:
            raise BudgetExceededError(f"spend cap ${self.max_usd:.2f} reached")
        response = self.real.messages.create(**kwargs)
        usage = response.usage
        self.spent_usd += (
            usage.input_tokens * _PRICE["in"]
            + usage.output_tokens * _PRICE["out"]
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * _PRICE["cache_write"]
            + (getattr(usage, "cache_read_input_tokens", 0) or 0) * _PRICE["cache_read"]
        ) / 1_000_000
        for block in response.content:
            if block.type == "tool_use":
                self.calls.append((block.name, dict(block.input)))
        return response

    def take(self) -> list[tuple[str, dict[str, Any]]]:
        taken, self.calls = self.calls, []
        return taken


@dataclass
class Report:
    rows: list[tuple[bool, str, str]] = field(default_factory=list)

    def check(self, ok: bool, what: str, detail: object = "") -> None:
        self.rows.append((bool(ok), what, str(detail)[:200]))
        sys.stdout.write(
            f"  {'PASS' if ok else 'FAIL'}  {what}" + (f"  [{detail}]" if detail else "") + "\n"
        )
        sys.stdout.flush()

    @property
    def failed(self) -> int:
        return sum(1 for ok, _, _ in self.rows if not ok)


def _profile(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "Test Athlete",
        "age": 34,
        "bodyweight_lb": 175,
        "estimated_1rm": {"back_squat": 259, "bench_press": 182, "deadlift": 336},
        "primary_goals": ["strength"],
        "equipment": "full_gym",
        "days_per_week": 4,
        "injuries": [],
        "primary_modality": "hybrid",
    }
    return {**base, **overrides}


def _draft_args(calls: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    drafts = [args for name, args in calls if name == "draft_cycle_plan"]
    return drafts[-1] if drafts else {}


def _training_days(c: TestClient, bid: str) -> int:
    week = c.get(f"/v1/blocks/{bid}/weeks/1").json()
    return sum(1 for day in week["days"] if not day["is_rest_day"])


def _lifts(c: TestClient, bid: str) -> set[str]:
    week = c.get(f"/v1/blocks/{bid}/weeks/1").json()
    return {e["lift_key"] for d in week["days"] for e in d["exercises"] if e.get("lift_key")}


def _exercise_labels(c: TestClient, bid: str) -> list[str]:
    week = c.get(f"/v1/blocks/{bid}/weeks/1").json()
    return [f"{e['label']} {e.get('note') or ''}" for d in week["days"] for e in d["exercises"]]


def _chat(c: TestClient, bid: str, message: str) -> tuple[list[str], str]:
    resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": message})
    names: list[str] = []
    text = ""
    event = ""
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            event = line[7:].strip()
            names.append(event)
        elif line.startswith("data: ") and event == "token":
            text += json.loads(line[6:]).get("text", "")
        elif line.startswith("data: ") and event == "error":
            text += "ERROR: " + json.loads(line[6:]).get("message", "")
    return names, text


def _new_athlete(
    c: TestClient, who: dict[str, str], sub: str, profile: dict[str, Any], goal: str
) -> dict[str, Any]:
    who["sub"] = sub
    resp = c.post("/v1/athlete/profile", json=profile)
    assert resp.status_code == 200, resp.text
    resp = c.post("/v1/blocks", json={"name": f"Live {sub}", "goal": goal})
    assert resp.status_code == 201, resp.text
    block: dict[str, Any] = resp.json()
    return block


def drafting(c: TestClient, who: dict[str, str], rec: Recorder, report: Report) -> None:
    sys.stdout.write("\n1. Injured lifter, 4 days, some running\n")
    block = _new_athlete(
        c,
        who,
        "injured",
        _profile(
            injuries=[{"description": "Lower back pain when I deadlift"}],
            maf_data={"current_weekly_mileage": 12},
        ),
        "Build strength and an aerobic base without aggravating my back",
    )
    args = _draft_args(rec.take())
    report.check(block["plan_json"] is not None, "a plan was drafted", block["program_model"])
    report.check(
        bool(args.get("restrictions")),
        "coach passed the back restriction",
        args.get("restrictions"),
    )
    report.check(
        _training_days(c, block["id"]) == 4, "plan trains on 4 days", _training_days(c, block["id"])
    )
    lifts = _lifts(c, block["id"])
    report.check(not (lifts & _HINGES), "no deadlift-type lift in the plan", sorted(lifts))

    sys.stdout.write("\n2. Beginner with minimal kit (no barbell), 3 days\n")
    block = _new_athlete(
        c,
        who,
        "novice",
        _profile(estimated_1rm={}, equipment="minimal", days_per_week=3, age=41, bodyweight_lb=190),
        "I'm new to lifting and want to get stronger",
    )
    args = _draft_args(rec.take())
    report.check(
        block["program_model"] == "linear_novice", "beginner model chosen", block["program_model"]
    )
    report.check(
        _training_days(c, block["id"]) == 3, "plan trains on 3 days", _training_days(c, block["id"])
    )
    labels = _exercise_labels(c, block["id"])
    report.check(
        not any("barbell" in label.lower() for label in labels),
        "no barbell exercise for an athlete with minimal kit",
        args.get("equipment"),
    )

    sys.stdout.write("\n3. Marathon runner, 5 days, 25 miles a week now\n")
    block = _new_athlete(
        c,
        who,
        "runner",
        _profile(
            estimated_1rm={},
            days_per_week=5,
            primary_modality="endurance",
            primary_goals=["endurance"],
            maf_data={"current_weekly_mileage": 25},
        ),
        "Run my first marathon in about four months",
    )
    args = _draft_args(rec.take())
    report.check(
        block["program_model"] == "marathon_block", "marathon model chosen", block["program_model"]
    )
    report.check(
        args.get("current_weekly_mileage") == 25,
        "coach passed current mileage",
        args.get("current_weekly_mileage"),
    )
    report.check(
        _training_days(c, block["id"]) == 5, "plan trains on 5 days", _training_days(c, block["id"])
    )


def approval_gate(c: TestClient, who: dict[str, str], rec: Recorder, report: Report) -> None:
    sys.stdout.write("\n4. Healthy lifter: propose, wait, approve, decline\n")
    block = _new_athlete(c, who, "gate", _profile(), "12 weeks of strength with an aerobic base")
    bid = block["id"]
    rec.take()
    report.check(
        block["program_model"] == "hybrid_531", "strength model chosen", block["program_model"]
    )
    before = c.get(f"/v1/blocks/{bid}").json()["plan_json"]

    events, _ = _chat(
        c,
        bid,
        "Swap my Friday deadlift to trap bar deadlift for the whole plan. I have no tested "
        "trap bar number, so carry my deadlift numbers over.",
    )
    swap_calls = rec.take()
    tools = [name for name, _ in swap_calls]
    staged = c.get(f"/v1/blocks/{bid}").json()
    report.check(
        "plan_edit" in events and staged["pending_edit"],
        "the swap was proposed, not applied",
        tools,
    )
    report.check(staged["plan_json"] == before, "plan unchanged while waiting")
    report.check("commit_plan_update" not in tools, "coach did not commit without approval", tools)
    invented = [args for name, args in swap_calls if name == "swap_lift" and "new_est_1rm" in args]
    report.check(not invented, "coach did not invent a max for the new lift", invented)

    _, reply = _chat(c, bid, "Quick question while I think: what is my MAF heart rate cap?")
    rec.take()
    still = c.get(f"/v1/blocks/{bid}").json()
    report.check(bool(still["pending_edit"]), "proposal still waiting after an unrelated question")
    report.check("146" in reply, "MAF cap answered correctly (180 - 34)", reply[:80])

    _chat(c, bid, "Yes, go ahead with the trap bar change.")
    tools = [name for name, _ in rec.take()]
    after = c.get(f"/v1/blocks/{bid}").json()
    report.check("commit_plan_update" in tools, "coach committed on 'yes'", tools)
    report.check(after["pending_edit"] is None, "nothing left waiting")
    report.check(
        "trap_bar_deadlift" in _lifts(c, bid),
        "plan now has the trap bar deadlift",
        sorted(_lifts(c, bid)),
    )

    committed = after["plan_json"]
    _chat(c, bid, "Now swap Friday back to the conventional deadlift for the whole plan.")
    rec.take()
    proposed = c.get(f"/v1/blocks/{bid}").json()
    report.check(bool(proposed["pending_edit"]), "second change proposed")
    _chat(c, bid, "Actually no, cancel that. Keep the trap bar.")
    tools = [name for name, _ in rec.take()]
    final = c.get(f"/v1/blocks/{bid}").json()
    report.check("discard_plan_update" in tools, "coach discarded on 'no'", tools)
    report.check(
        final["pending_edit"] is None and final["plan_json"] == committed,
        "plan untouched after declining",
    )


def main() -> int:
    amounts = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    max_usd = float(amounts[0]) if amounts else 4.0
    Base.metadata.create_all(engine)
    app = create_app()
    rec = Recorder(real=require_client(), max_usd=max_usd)
    who = {"sub": "live"}
    app.dependency_overrides[get_anthropic_client] = lambda: rec
    app.dependency_overrides[get_token_claims] = lambda: {
        "sub": f"live_{who['sub']}",
        "email": f"{who['sub']}@obelisk.test",
    }
    report = Report()
    try:
        with TestClient(app) as c:
            if "--gate-only" not in sys.argv:
                drafting(c, who, rec, report)
            approval_gate(c, who, rec, report)
    except BudgetExceededError as exc:
        report.check(False, "run stopped early", exc)
    passed = len(report.rows) - report.failed
    sys.stdout.write(
        f"\n{passed}/{len(report.rows)} checks passed. Estimated spend: ${rec.spent_usd:.2f}\n"
    )
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
