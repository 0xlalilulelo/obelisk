"""Core-flow contracts: the chat stream, the approval gate across turns, the
week view the Plan tab renders, and failures that must reach the athlete."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from obelisk_api.db import models as orm
from obelisk_api.domain.models import CyclePlan, TrainingBlock, TrainingDay
from obelisk_api.services.diff import compute_plan_diff, format_diff
from tests.conftest import (
    ALEX_PROFILE,
    FakeAnthropic,
    draft_then_explain,
    end_turn,
    tool_use_block,
    usage,
)

pytestmark = pytest.mark.integration

Client = tuple[TestClient, Callable[[str], None]]


def _new_block(c: TestClient, fake: FakeAnthropic) -> str:
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    fake.queue(*draft_then_explain())
    resp = c.post("/v1/blocks", json={"name": "Crucible-25", "goal": "aerobic base + strength"})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def _tool_turn(name: str, tool_input: dict[str, Any], reply: str) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            content=[tool_use_block(name, f"tu_{name}", tool_input)],
            stop_reason="tool_use",
            usage=usage(),
        ),
        end_turn(reply),
    ]


def _chat(c: TestClient, bid: str, message: str) -> list[tuple[str, dict[str, Any]]]:
    """Send a chat message and parse the stream the way a strict client would:
    frames separated by a blank line, LF line endings only."""
    resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": message})
    assert resp.status_code == 200, resp.text
    assert "\r" not in resp.text
    events: list[tuple[str, dict[str, Any]]] = []
    for frame in resp.text.split("\n\n"):
        name = re.search(r"^event: (.+)$", frame, re.M)
        data = re.search(r"^data: (.+)$", frame, re.M)
        if name and data:
            events.append((name.group(1), json.loads(data.group(1))))
    return events


_SWAP_FRI = {
    "scope": "wave_1",
    "day": "Fri",
    "new_lift_key": "trap_bar_deadlift",
    "new_display_name": "Trap Bar Deadlift",
}
_SWAP_MON = {
    "scope": "wave_1",
    "day": "Mon",
    "new_lift_key": "front_squat",
    "new_display_name": "Front Squat",
}


def _stage_swap(c: TestClient, fake: FakeAnthropic, bid: str) -> str:
    fake.queue(*_tool_turn("swap_lift", _SWAP_FRI, "Staged the swap — approve?"))
    events = _chat(c, bid, "Swap Friday deadlift for trap bar, weeks 1-4")
    edits = [data for name, data in events if name == "plan_edit"]
    assert len(edits) == 1
    return str(edits[0]["edit_id"])


def _last_tool_result(fake: FakeAnthropic) -> str:
    """The tool result the coach saw on its most recent API call."""
    content = fake.messages.calls[-1]["messages"][-1]["content"]
    return str(content[0]["content"])


def _system_text(fake: FakeAnthropic) -> str:
    return " ".join(part["text"] for part in fake.messages.calls[-1]["system"])


# --- the chat stream --------------------------------------------------------


def test_chat_stream_frames_parse_with_a_strict_lf_client(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    fake_anthropic.queue(end_turn("MAF cap is 146 bpm."))
    events = _chat(c, bid, "What's my MAF cap?")
    names = [name for name, _ in events]
    assert names[0] == "open" and names[-1] == "done"
    assert "".join(d["text"] for n, d in events if n == "token") == "MAF cap is 146 bpm."


# --- approval gate across turns ---------------------------------------------


def test_block_reports_the_change_awaiting_approval(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None
    edit_id = _stage_swap(c, fake_anthropic, bid)
    pending = c.get(f"/v1/blocks/{bid}").json()["pending_edit"]
    assert pending["edit_id"] == edit_id and "Trap Bar" in pending["diff"]

    assert c.post(f"/v1/blocks/{bid}/edits/{edit_id}/reject").status_code == 200
    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None


def test_approving_in_chat_commits_a_change_staged_in_an_earlier_turn(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    edit_id = _stage_swap(c, fake_anthropic, bid)

    fake_anthropic.queue(*_tool_turn("commit_plan_update", {}, "Done — trap bar on Fridays."))
    events = _chat(c, bid, "Yes, go ahead")
    assert "Committed" in _last_tool_result(fake_anthropic)
    assert not [name for name, _ in events if name == "plan_edit"]

    block = c.get(f"/v1/blocks/{bid}").json()
    assert block["plan_json"]["waves"][0]["training_maxes"].get("trap_bar_deadlift") == 285
    assert block["pending_edit"] is None
    # The staged edit is resolved, so the app's Accept button can't double-apply it.
    assert c.post(f"/v1/blocks/{bid}/edits/{edit_id}/commit").status_code == 409


def test_a_follow_up_edit_stacks_on_the_staged_change_and_replaces_it(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    first = _stage_swap(c, fake_anthropic, bid)

    fake_anthropic.queue(*_tool_turn("swap_lift", _SWAP_MON, "Added the front squat — approve?"))
    events = _chat(c, bid, "Also make Monday a front squat")
    second = next(data for name, data in events if name == "plan_edit")["edit_id"]
    assert second != first
    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"]["edit_id"] == second
    assert c.post(f"/v1/blocks/{bid}/edits/{first}/commit").status_code == 409  # superseded

    committed = c.post(f"/v1/blocks/{bid}/edits/{second}/commit").json()
    maxes = committed["plan_json"]["waves"][0]["training_maxes"]
    assert "trap_bar_deadlift" in maxes and "front_squat" in maxes  # both changes landed
    assert committed["pending_edit"] is None


def test_declining_in_chat_discards_the_staged_change(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    before = c.get(f"/v1/blocks/{bid}").json()["plan_json"]
    edit_id = _stage_swap(c, fake_anthropic, bid)

    fake_anthropic.queue(*_tool_turn("discard_plan_update", {}, "No problem — left as is."))
    _chat(c, bid, "Actually no, leave it")
    assert "Discarded" in _last_tool_result(fake_anthropic)
    block = c.get(f"/v1/blocks/{bid}").json()
    assert block["pending_edit"] is None and block["plan_json"] == before
    assert c.post(f"/v1/blocks/{bid}/edits/{edit_id}/commit").status_code == 409


def test_an_unanswered_staged_change_survives_an_unrelated_turn(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    edit_id = _stage_swap(c, fake_anthropic, bid)
    fake_anthropic.queue(end_turn("Your MAF cap is 146 bpm."))
    _chat(c, bid, "Remind me of my MAF cap?")
    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"]["edit_id"] == edit_id


def test_the_coach_is_told_whether_a_change_is_awaiting_approval(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    edit_id = _stage_swap(c, fake_anthropic, bid)

    fake_anthropic.queue(end_turn("It is waiting for your OK."))
    _chat(c, bid, "What's the status?")
    staged_note = _system_text(fake_anthropic)
    assert "awaiting the athlete's approval" in staged_note and "Trap Bar" in staged_note

    # Accepted with the app's button, not in chat: the coach must not think it is pending.
    assert c.post(f"/v1/blocks/{bid}/edits/{edit_id}/commit").status_code == 200
    fake_anthropic.queue(end_turn("It's in your plan."))
    _chat(c, bid, "And now?")
    assert "No change is staged" in _system_text(fake_anthropic)


# --- the week view ----------------------------------------------------------


def test_week_view_gives_sets_reps_and_weights_for_every_day(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    week = c.get(f"/v1/blocks/{bid}/weeks/1").json()
    assert week["global_week"] == 1 and week["total_weeks"] == 12
    assert [d["day"] for d in week["days"]] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    mains = [ex for d in week["days"] for ex in d["exercises"] if ex["kind"] == "main"]
    assert mains, "a barbell plan must expose its main lifts"
    for ex in mains:
        assert ex["sets"], ex["label"]
        assert all(s["weight_lb"] and s["reps"] >= 1 for s in ex["sets"]), ex["label"]
    notes = [ex for d in week["days"] for ex in d["exercises"] if ex["kind"] == "note"]
    assert all(ex["note"] for ex in notes)

    # Loads move week to week, and later waves use the bumped training maxes.
    def top_weight(n: int) -> int:
        days = c.get(f"/v1/blocks/{bid}/weeks/{n}").json()["days"]
        return max(s["weight_lb"] for d in days for ex in d["exercises"] for s in ex["sets"])

    assert top_weight(3) > top_weight(1)
    assert top_weight(7) > top_weight(3)


@pytest.mark.parametrize("week", [0, 13, 99])
def test_week_view_rejects_weeks_outside_the_plan(
    client: Client, fake_anthropic: FakeAnthropic, week: int
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    assert c.get(f"/v1/blocks/{bid}/weeks/{week}").status_code == 404


def test_week_view_is_private_to_the_owner(client: Client, fake_anthropic: FakeAnthropic) -> None:
    c, set_user = client
    bid = _new_block(c, fake_anthropic)
    set_user("user_b")
    assert c.get(f"/v1/blocks/{bid}/weeks/1").status_code == 404


# --- failures the athlete must see ------------------------------------------


def test_a_failed_turn_reports_a_safe_message_and_logs_the_cause(
    client: Client, fake_anthropic: FakeAnthropic, caplog: pytest.LogCaptureFixture
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)

    def boom(**_: Any) -> None:
        raise RuntimeError("upstream exploded: key sk-secret-123 at 10.0.0.7")

    fake_anthropic.messages.create = boom  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR):
        events = _chat(c, bid, "Swap my deadlift")
    assert [name for name, _ in events] == ["open", "error"]
    message = events[-1][1]["message"]
    assert "sk-secret-123" not in message and "10.0.0.7" not in message
    assert "try again" in message.lower()
    # The real cause is in the server log, attached to the failing turn.
    logged = [r for r in caplog.records if r.exc_info and "chat turn failed" in r.getMessage()]
    assert logged and "sk-secret-123" in str(logged[0].exc_info[1].__cause__)


def test_a_turn_that_fails_while_saving_leaves_nothing_half_written(
    client: Client, fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    before = c.get(f"/v1/blocks/{bid}").json()

    def fail_late(*_: Any, **__: Any) -> None:
        raise RuntimeError("database went away")  # after the turn's messages were written

    monkeypatch.setattr("obelisk_api.services.plan_edits.reconcile", fail_late)
    fake_anthropic.queue(*_tool_turn("swap_lift", _SWAP_FRI, "Staged — approve?"))
    events = _chat(c, bid, "Swap Friday deadlift for trap bar")
    assert events[-1][0] == "error"

    monkeypatch.undo()
    assert "Swap Friday deadlift" not in json.dumps(c.get(f"/v1/blocks/{bid}/messages").json())
    after = c.get(f"/v1/blocks/{bid}").json()
    assert after["plan_json"] == before["plan_json"] and after["pending_edit"] is None


def test_a_turn_stopped_by_the_spend_limit_says_so_in_plain_words(
    client: Client, fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obelisk_api.config import get_settings

    c, _ = client
    bid = _new_block(c, fake_anthropic)
    monkeypatch.setattr(get_settings(), "max_cost_usd", 0.000001)
    fake_anthropic.queue(*_tool_turn("swap_lift", _SWAP_FRI, "unreachable"))
    events = _chat(c, bid, "Swap Friday deadlift for trap bar")
    text = "".join(d["text"] for n, d in events if n == "token")
    assert "--max-cost" not in text
    assert "limit" in text.lower()


# --- the gate cannot apply a stale or unapproved change -----------------------


def _edit_rows(factory: sessionmaker[Session], bid: str) -> list[orm.PlanEdit]:
    with factory() as db:
        rows = db.scalars(select(orm.PlanEdit)).all()
        return sorted((r for r in rows if str(r.block_id) == bid), key=lambda r: r.created_at)


def test_staged_rows_left_by_older_versions_are_never_offered_or_applied(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    current = c.get(f"/v1/blocks/{bid}").json()["plan_json"]
    stale = {**current, "title": "A much older plan"}
    with session_factory() as db:
        block = db.scalars(select(orm.Block)).one()
        for _ in range(2):  # the old code could leave several, with no record of their base
            db.add(
                orm.PlanEdit(
                    block_id=block.id,
                    edit_type="old",
                    staged=True,
                    payload={"diff": "old", "pending_plan": stale},
                )
            )
        db.commit()
    leftovers = [str(row.id) for row in _edit_rows(session_factory, bid)]

    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None
    for edit_id in leftovers:
        assert c.post(f"/v1/blocks/{bid}/edits/{edit_id}/commit").status_code == 409
    assert c.get(f"/v1/blocks/{bid}").json()["plan_json"]["title"] == current["title"]
    assert not any(row.staged for row in _edit_rows(session_factory, bid))

    # And the coach is not handed the stale change to "commit" either.
    fake_anthropic.queue(*_tool_turn("commit_plan_update", {}, "Nothing to commit."))
    _chat(c, bid, "yes")
    assert "No pending change" in _last_tool_result(fake_anthropic)
    assert c.get(f"/v1/blocks/{bid}").json()["plan_json"]["title"] == current["title"]


def test_a_change_proposed_for_an_older_plan_cannot_be_accepted(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    edit_id = _stage_swap(c, fake_anthropic, bid)
    with session_factory() as db:  # the plan moves on underneath the proposal
        block = db.scalars(select(orm.Block)).one()
        block.plan_json = {**block.plan_json, "title": "Changed since the proposal"}
        db.commit()

    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None
    resp = c.post(f"/v1/blocks/{bid}/edits/{edit_id}/commit")
    assert resp.status_code == 409 and "no longer waiting" in resp.json()["detail"]
    plan = c.get(f"/v1/blocks/{bid}").json()["plan_json"]
    assert plan["title"] == "Changed since the proposal"
    assert "trap_bar_deadlift" not in plan["waves"][0]["training_maxes"]


def test_only_the_newest_proposal_can_be_accepted_or_declined(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    first = _stage_swap(c, fake_anthropic, bid)
    fake_anthropic.queue(*_tool_turn("swap_lift", _SWAP_MON, "Added — approve?"))
    _chat(c, bid, "Also make Monday a front squat")
    assert c.post(f"/v1/blocks/{bid}/edits/{first}/reject").status_code == 409
    second = c.get(f"/v1/blocks/{bid}").json()["pending_edit"]["edit_id"]
    assert c.post(f"/v1/blocks/{bid}/edits/{second}/reject").status_code == 200
    assert c.post(f"/v1/blocks/{bid}/edits/{second}/commit").status_code == 409


def _wave_one_day(plan: dict[str, Any], day: str) -> dict[str, Any]:
    days = plan["waves"][0].get("days_override") or plan["day_template"]
    return next(d for d in days if d["day"] == day)


def test_yes_and_also_records_the_approved_change_as_committed(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    _stage_swap(c, fake_anthropic, bid)
    fake_anthropic.queue(
        _tool_turn("commit_plan_update", {}, "")[0],
        *_tool_turn("swap_lift", _SWAP_MON, "Committed the trap bar; front squat staged."),
    )
    _chat(c, bid, "Yes — and also make Monday a front squat")

    first, second = _edit_rows(session_factory, bid)
    assert not first.staged and first.committed_at is not None  # it IS in the plan
    assert second.staged and second.committed_at is None
    block = c.get(f"/v1/blocks/{bid}").json()
    assert "trap_bar_deadlift" in block["plan_json"]["waves"][0]["training_maxes"]
    assert "Front Squat" not in json.dumps(_wave_one_day(block["plan_json"], "Mon"))
    assert block["pending_edit"]["edit_id"] == str(second.id)
    assert "Mon" in block["pending_edit"]["diff"] and "Fri" not in block["pending_edit"]["diff"]


def _without_key(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return {k: _without_key(v, key) for k, v in value.items() if k != key}
    if isinstance(value, list):
        return [_without_key(v, key) for v in value]
    return value


def test_a_turn_that_only_talks_does_not_rewrite_the_stored_plan(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    with session_factory() as db:  # a plan saved by an older version: no `patterns` keys
        block = db.scalars(select(orm.Block)).one()
        legacy = _without_key(block.plan_json, "patterns")
        assert legacy != block.plan_json
        block.plan_json = legacy
        db.commit()
    fake_anthropic.queue(end_turn("Your MAF cap is 146 bpm."))
    _chat(c, bid, "What's my MAF cap?")
    with session_factory() as db:
        assert db.scalars(select(orm.Block)).one().plan_json == legacy


def test_done_means_saved(
    client: Client, fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client refetches the moment it sees `done`; the turn must already be durable.

    The reply text is only cut into stream chunks after the turn has run, so the
    number of saves at that point tells whether the save came first."""
    from obelisk_api.routes import blocks as blocks_route

    c, _ = client
    bid = _new_block(c, fake_anthropic)
    saves: list[str] = []
    saves_before_reply: list[int] = []
    real_commit, real_chunk = Session.commit, blocks_route._chunk_text

    def counting_commit(self: Session) -> None:
        saves.append("commit")
        real_commit(self)

    def recording_chunk(text: str) -> list[str]:
        saves_before_reply.append(len(saves))
        return real_chunk(text)

    monkeypatch.setattr(Session, "commit", counting_commit)
    monkeypatch.setattr(blocks_route, "_chunk_text", recording_chunk)
    fake_anthropic.queue(*_tool_turn("swap_lift", _SWAP_FRI, "Staged — approve?"))
    events = _chat(c, bid, "Swap Friday deadlift for trap bar")
    assert events[-1][0] == "done"
    assert saves_before_reply and saves_before_reply[0] >= 1


def test_an_unknown_lift_is_refused_and_chat_keeps_working(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    bad = {**_SWAP_FRI, "new_lift_key": "safety_bar_squat", "new_display_name": "SSB Squat"}
    fake_anthropic.queue(*_tool_turn("swap_lift", bad, "I can't track that lift yet."))
    events = _chat(c, bid, "Swap Friday deadlift for safety bar squat")
    assert events[-1][0] == "done" and not any(name == "plan_edit" for name, _ in events)
    refusal = _last_tool_result(fake_anthropic)
    assert "safety_bar_squat" in refusal and "trap_bar_deadlift" in refusal
    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None

    fake_anthropic.queue(end_turn("Still here."))
    assert _chat(c, bid, "ok")[-1][0] == "done"


def test_a_staged_change_that_is_not_a_valid_plan_is_void_not_fatal(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    from obelisk_api.services import plan_edits

    c, _ = client
    bid = _new_block(c, fake_anthropic)
    current = c.get(f"/v1/blocks/{bid}").json()["plan_json"]
    broken = {**current, "program_model": "not_a_model"}
    with session_factory() as db:
        block = db.scalars(select(orm.Block)).one()
        db.add(
            orm.PlanEdit(
                block_id=block.id,
                edit_type="broken",
                staged=True,
                payload={
                    "diff": "x",
                    "pending_plan": broken,
                    "base": plan_edits.fingerprint(block.plan_json),
                },
            )
        )
        db.commit()
    edit_id = str(_edit_rows(session_factory, bid)[0].id)

    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None
    assert c.post(f"/v1/blocks/{bid}/edits/{edit_id}/commit").status_code == 409
    fake_anthropic.queue(end_turn("All good."))
    assert _chat(c, bid, "hello")[-1][0] == "done"
    assert plan_edits.fingerprint(broken) is None


# --- the conversation view ----------------------------------------------------


def test_messages_latest_returns_the_end_of_a_long_conversation(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    for i in range(4):
        fake_anthropic.queue(end_turn(f"reply {i}"))
        _chat(c, bid, f"question {i}")
    page = c.get(f"/v1/blocks/{bid}/messages", params={"limit": 2, "latest": True}).json()
    assert page["total"] > 2 and page["offset"] == page["total"] - 2
    assert [m["role"] for m in page["messages"]] == ["user", "assistant"]
    assert "question 3" in json.dumps(page["messages"][0]["content"])
    assert "reply 3" in json.dumps(page["messages"][1]["content"])


# --- the approval summary shows everything it will change ----------------------


def _plan(client: Client, fake_anthropic: FakeAnthropic) -> CyclePlan:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    return CyclePlan.model_validate(c.get(f"/v1/blocks/{bid}").json()["plan_json"])


def test_diff_shows_a_second_session_added_on_the_same_day(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    before = _plan(client, fake_anthropic)
    extra = TrainingDay(
        day="Mon",
        session="AM track",
        blocks=[TrainingBlock(label="Intervals", kind="note", note="20 x 400 m")],
    )
    after = before.model_copy(deep=True)
    after.week_overrides["2"] = [extra, *before.days_for_week(2)]
    text = format_diff(compute_plan_diff(before, after))
    assert "AM track" in text and "Intervals" in text and "Week 2" in text


def test_diff_never_shows_two_different_notes_as_the_same_text(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    before = _plan(client, fake_anthropic)
    shared = "Easy aerobic work at a conversational pace. " * 6
    days = [d.model_copy(deep=True) for d in before.days_for_week(1)]
    days[0].blocks.append(TrainingBlock(label="Finisher", kind="note", note=shared + "10 min."))
    with_note = before.model_copy(deep=True)
    with_note.week_overrides["1"] = days
    longer = with_note.model_copy(deep=True)
    longer.week_overrides["1"][0].blocks[-1].note = shared + "45 min, then 6 x 30 s sprints."

    diff = compute_plan_diff(with_note, longer)
    assert len(diff.changes) == 1
    change = diff.changes[0]
    assert change.before != change.after
    assert "10 min" in change.before and "sprints" in change.after


def test_diff_names_the_lift_when_the_label_stays_the_same(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    before = _plan(client, fake_anthropic)
    after = before.model_copy(deep=True)
    days = [d.model_copy(deep=True) for d in before.days_for_week(1)]
    swapped = next(b for d in days for b in d.blocks if b.lift_key == "deadlift")
    swapped.lift_key = "trap_bar_deadlift"  # the display name is left as "Deadlift …"
    after.week_overrides["1"] = days

    diff = compute_plan_diff(before, after)
    assert len(diff.changes) == 1
    change = diff.changes[0]
    assert change.before != change.after
    assert "trap bar deadlift" in change.after and "trap bar" not in change.before


# --- numbers come from the athlete, not from the coach ---------------------------


def test_swap_refuses_a_max_the_athlete_never_gave(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    """Seen with the real model: it made up a trap-bar max and built the swap on it."""
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    invented = {**_SWAP_FRI, "scope": "whole_cycle", "new_est_1rm": 325}
    fake_anthropic.queue(*_tool_turn("swap_lift", invented, "What have you pulled on a trap bar?"))
    events = _chat(c, bid, "Swap my deadlift day to trap bar deadlift for the whole plan.")
    assert not any(name == "plan_edit" for name, _ in events)
    refusal = _last_tool_result(fake_anthropic)
    assert "new_est_1rm" in refusal and "ask" in refusal.lower()
    assert c.get(f"/v1/blocks/{bid}").json()["pending_edit"] is None


def test_swap_accepts_a_max_the_athlete_stated(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    stated = {**_SWAP_FRI, "scope": "whole_cycle", "new_est_1rm": 325}
    fake_anthropic.queue(*_tool_turn("swap_lift", stated, "Staged with your 315 pull."))
    events = _chat(c, bid, "Swap Friday to trap bar. I pulled 315 lb on it last month.")
    assert any(name == "plan_edit" for name, _ in events)
    assert "275 lb" in c.get(f"/v1/blocks/{bid}").json()["pending_edit"]["diff"]


def test_swap_without_a_new_max_carries_the_old_one_over(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    fake_anthropic.queue(*_tool_turn("swap_lift", {**_SWAP_FRI, "scope": "whole_cycle"}, "Staged."))
    events = _chat(c, bid, "Swap my deadlift day to trap bar deadlift for the whole plan.")
    assert any(name == "plan_edit" for name, _ in events)
