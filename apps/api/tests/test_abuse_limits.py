"""What a signed-in user must not be able to do to the host's bill or other athletes' data.

Each test names an attack an independent security review reproduced against the first
version of the spend limits.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from obelisk_api.auth.clerk import dev_auth_enabled
from obelisk_api.config import Settings, get_settings
from obelisk_api.db import models as orm
from obelisk_api.db.base import engine as app_engine
from obelisk_api.db.base import make_engine
from obelisk_api.domain.schemas import MAX_CHAT_CHARS, MAX_GOAL_CHARS, MAX_INJURIES
from obelisk_api.observability import MAX_BODY_BYTES
from obelisk_api.ratelimit import limiter
from obelisk_api.services import usage
from tests.conftest import ALEX_PROFILE, FakeAnthropic, draft_then_explain, end_turn

Client = tuple[TestClient, Callable[[str], None]]
_ONE_TURN = 0.0078  # the fake model's reply: 2000 tokens in, 120 out


@pytest.fixture
def caps(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    settings = get_settings()

    def set_caps(*, daily: float = 0, monthly: float = 0, service: float = 0) -> None:
        monkeypatch.setattr(settings, "user_daily_cost_cap_usd", daily)
        monkeypatch.setattr(settings, "user_monthly_cost_cap_usd", monthly)
        monkeypatch.setattr(settings, "service_daily_cost_cap_usd", service)

    set_caps()
    yield set_caps


@pytest.fixture
def rate_limited() -> Iterator[None]:
    """Unit tests run with rate limiting off; these turn it on."""
    limiter.reset()
    limiter.enabled = True
    try:
        yield
    finally:
        limiter.enabled = False
        limiter.reset()


def _new_block(c: TestClient, fake: FakeAnthropic) -> str:
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    fake.queue(*draft_then_explain())
    resp = c.post("/v1/blocks", json={"name": "B", "goal": "strength"})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def _user_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    with session_factory() as db:
        return db.scalars(select(orm.User.id)).one()


def _ledger(session_factory: sessionmaker[Session]) -> list[orm.UsageEvent]:
    with session_factory() as db:
        return list(db.scalars(select(orm.UsageEvent).order_by(orm.UsageEvent.created_at)))


# --- many requests at once cannot overshoot a limit --------------------------------


def test_parallel_requests_cannot_all_pass_the_same_check(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    """Twenty requests fired together used to all see "under the limit" and spend $10
    against a $2 cap. Budget is now set aside before a turn starts, so the most that
    can ever be in flight is the limit plus one reply."""
    c, _ = client
    _new_block(c, fake_anthropic)
    user_id = _user_id(session_factory)
    caps(daily=2.0)
    outcomes: list[str] = []

    def attempt() -> None:
        with session_factory() as db:
            try:
                usage.reserve(db, user_id, "chat")
                outcomes.append("reserved")
            except usage.LimitReachedError as limit:
                outcomes.append(limit.scope)

    threads = [threading.Thread(target=attempt) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    one_reply = get_settings().max_cost_usd
    assert outcomes.count("reserved") == 2  # 0 < 2.00, then 1.50 < 2.00, then 3.00: stop
    assert outcomes.count("busy") == 18
    with session_factory() as db:
        day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        assert usage.spent_since(db, day, user_id) < 2.0 + one_reply


def test_a_second_message_waits_while_the_first_is_being_answered(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    user_id = _user_id(session_factory)
    caps(daily=1.0)
    seen: list[usage.LimitReachedError] = []
    real_create = fake_anthropic.messages.create
    fake_anthropic.queue(end_turn("done"))

    def while_in_flight(**kwargs: Any) -> Any:
        with session_factory() as db, pytest.raises(usage.LimitReachedError) as refused:
            usage.check(db, user_id)
        seen.append(refused.value)
        return real_create(**kwargs)

    fake_anthropic.messages.create = while_in_flight  # type: ignore[method-assign]
    resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": "hello"})
    assert "event: done" in resp.text

    assert len(seen) == 1 and seen[0].scope == "busy"
    assert "still working" in seen[0].message and seen[0].retry_after_s <= 60
    # Once answered, the reservation becomes the real (small) cost and chat is open again.
    with session_factory() as db:
        usage.check(db, user_id)
    last = _ledger(session_factory)[-1]
    assert last.pending is False and last.cost_usd == pytest.approx(_ONE_TURN, rel=0.05)


def test_a_reservation_whose_turn_never_finished_stops_counting(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    """A server restart mid-reply must not lock the athlete out for the rest of the day."""
    c, _ = client
    _new_block(c, fake_anthropic)
    user_id = _user_id(session_factory)
    caps(daily=1.0)
    with session_factory() as db:
        abandoned = usage.reserve(db, user_id, "chat")
        with pytest.raises(usage.LimitReachedError):
            usage.check(db, user_id)
        row = db.get(orm.UsageEvent, abandoned)
        assert row is not None
        row.created_at = datetime.now(UTC) - usage.RESERVATION_TTL - timedelta(minutes=1)
        db.commit()
        usage.check(db, user_id)  # no longer raises


def test_a_turn_that_failed_before_any_paid_call_costs_nothing(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    before = len(_ledger(session_factory))

    def unreachable(**kwargs: Any) -> Any:
        raise ConnectionError("could not reach the model")

    fake_anthropic.messages.create = unreachable  # type: ignore[method-assign]
    resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": "hello"})
    assert "event: error" in resp.text
    assert len(_ledger(session_factory)) == before  # reservation released, nothing charged


def test_a_paid_reply_that_could_not_be_saved_is_still_charged(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    fake_anthropic.queue(end_turn("a reply that will be lost"))
    real_commit = Session.commit
    commits = {"n": 0}

    def fail_the_turn_commit(self: Session) -> None:
        commits["n"] += 1
        if commits["n"] == 2:  # 1 = the reservation, 2 = saving the turn
            raise RuntimeError("database went away")
        real_commit(self)

    monkeypatch.setattr(Session, "commit", fail_the_turn_commit)
    resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": "hello"})
    monkeypatch.undo()
    assert "event: error" in resp.text and "event: done" not in resp.text

    charged = _ledger(session_factory)[-1]
    assert charged.kind == "chat" and charged.pending is False
    assert charged.cost_usd == pytest.approx(_ONE_TURN, rel=0.05)


# --- the per-minute limit cannot be sidestepped -------------------------------------


def test_chat_limit_holds_across_blocks_and_respelled_ids(
    client: Client, fake_anthropic: FakeAnthropic, rate_limited: None
) -> None:
    """The limit used to be per URL: another Block, or the same id in capitals, got a
    fresh allowance."""
    c, _ = client
    first = _new_block(c, fake_anthropic)
    fake_anthropic.queue(*draft_then_explain())
    second = c.post("/v1/blocks", json={"name": "B2", "goal": "strength"}).json()["id"]
    for i in range(20):
        fake_anthropic.queue(end_turn("ok"))
        target = first if i % 2 else second
        assert c.post(f"/v1/blocks/{target}/chat", json={"message": "hi"}).status_code == 200

    calls_before = len(fake_anthropic.messages.calls)
    for spelling in (first, second, first.upper(), first.replace("-", "")):
        refused = c.post(f"/v1/blocks/{spelling}/chat", json={"message": "hi"})
        assert refused.status_code == 429, spelling
    assert len(fake_anthropic.messages.calls) == calls_before


def test_new_blocks_are_limited_per_hour_and_per_user(
    client: Client, fake_anthropic: FakeAnthropic, rate_limited: None
) -> None:
    c, set_user = client
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    for i in range(10):
        fake_anthropic.queue(*draft_then_explain())
        assert c.post("/v1/blocks", json={"name": f"B{i}", "goal": "g"}).status_code == 201
    assert c.post("/v1/blocks", json={"name": "one more", "goal": "g"}).status_code == 429

    set_user("user_b")  # someone else is not affected
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    fake_anthropic.queue(*draft_then_explain())
    assert c.post("/v1/blocks", json={"name": "B", "goal": "g"}).status_code == 201


# --- nothing a user sends is unbounded ----------------------------------------------


def test_oversized_input_is_refused_before_it_costs_anything(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    calls, ledger = len(fake_anthropic.messages.calls), len(_ledger(session_factory))

    too_long = c.post(f"/v1/blocks/{bid}/chat", json={"message": "x" * (MAX_CHAT_CHARS + 1)})
    assert too_long.status_code == 422
    goal = c.post("/v1/blocks", json={"name": "B", "goal": "g" * (MAX_GOAL_CHARS + 1)})
    assert goal.status_code == 422
    for field, value in (
        ("name", "n" * 500),
        ("primary_goals", ["goal"] * 50),
        ("primary_goals", ["g" * 5000]),
        ("injuries", [{"note": "i" * 5000}]),
        ("rep_max_known", {"k": "v" * 5000}),
        ("equipment", "e" * 500),
    ):
        refused = c.post("/v1/athlete/profile", json={**ALEX_PROFILE, field: value})
        assert refused.status_code == 422, field
    huge = c.post(
        f"/v1/blocks/{bid}/chat",
        content=b'{"message": "' + b"x" * MAX_BODY_BYTES + b'"}',
        headers={"content-type": "application/json"},
    )
    assert huge.status_code == 413

    assert len(fake_anthropic.messages.calls) == calls
    assert len(_ledger(session_factory)) == ledger
    ok = c.post(f"/v1/blocks/{bid}/chat", json={"message": "x" * MAX_CHAT_CHARS})
    assert ok.status_code == 200  # the limit itself is allowed


# --- error reports and database errors carry no personal data -----------------------


def test_error_reports_exclude_bodies_user_details_and_local_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stack-frame variables hold chat text and the profile; they must not be sent."""
    import sentry_sdk

    from obelisk_api.main import create_app

    sent: dict[str, Any] = {}
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: sent.update(kwargs))
    monkeypatch.setattr(get_settings(), "sentry_dsn", "https://key@example.invalid/1")
    create_app()
    assert sent["include_local_variables"] is False
    assert sent["send_default_pii"] is False
    assert sent["max_request_body_size"] == "never"


def test_a_database_error_does_not_quote_the_values_it_failed_on() -> None:
    engine = make_engine("sqlite://")
    assert engine.hide_parameters and app_engine.hide_parameters
    with engine.connect() as conn, pytest.raises(SQLAlchemyError) as failed:
        conn.execute(text("insert into no_such_table values (:m)"), {"m": "knee, Lisbon"})
    assert "Lisbon" not in str(failed.value)


# --- the sign-in bypass cannot be left open on the hosted service --------------------


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({"DEV_AUTH_TOKEN": "tok"}, True),  # a developer's machine
        ({"DEV_AUTH_TOKEN": "tok", "RAILWAY_ENVIRONMENT_NAME": "production"}, False),
        ({"DEV_AUTH_TOKEN": "tok", "RAILWAY_PROJECT_ID": "abc"}, False),
        ({"DEV_AUTH_TOKEN": "tok", "ENVIRONMENT": "production"}, False),
        ({"DEV_AUTH_TOKEN": "tok", "ENVIRONMENT": "staging"}, False),
        (  # hosted, and asked for on purpose
            {
                "DEV_AUTH_TOKEN": "tok",
                "RAILWAY_ENVIRONMENT_NAME": "dev",
                "ENVIRONMENT": "development",
            },
            True,
        ),
        ({"RAILWAY_ENVIRONMENT_NAME": "production"}, False),
    ],
)
def test_dev_sign_in_bypass_is_off_on_a_host_unless_asked_for(
    env: dict[str, str], enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "DEV_AUTH_TOKEN",
        "ENVIRONMENT",
        "RAILWAY_ENVIRONMENT_NAME",
        "RAILWAY_ENVIRONMENT",
        "RAILWAY_PROJECT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert dev_auth_enabled(Settings(_env_file=None)) is enabled  # type: ignore[call-arg]


def test_limit_refusals_are_logged_without_personal_data(
    client: Client,
    fake_anthropic: FakeAnthropic,
    caps: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic)
    caps(daily=0.001)
    with caplog.at_level(logging.WARNING):
        refused = c.post(f"/v1/blocks/{bid}/chat", json={"message": "private words"})
    assert refused.status_code == 429
    lines = [r.getMessage() for r in caplog.records if "spend limit" in r.getMessage()]
    assert len(lines) == 1 and "scope=day" in lines[0]
    assert "private words" not in lines[0] and "example.com" not in lines[0]


# --- found by the second review ------------------------------------------------------


def test_the_new_block_form_still_works_at_its_own_limits(
    client: Client, fake_anthropic: FakeAnthropic
) -> None:
    """The desktop form saves the whole goal as one profile goal and one injury per
    line; the first size limits refused a 201-character goal."""
    c, _ = client
    goal = "g" * MAX_GOAL_CHARS
    profile = {
        **ALEX_PROFILE,
        "primary_goals": [goal],
        "injuries": [{"description": f"injury {i}"} for i in range(MAX_INJURIES)],
    }
    assert c.post("/v1/athlete/profile", json=profile).status_code == 200
    fake_anthropic.queue(*draft_then_explain())
    assert c.post("/v1/blocks", json={"name": "B", "goal": goal}).status_code == 201

    one_more = {**profile, "injuries": [*profile["injuries"], {"description": "x"}]}
    assert c.post("/v1/athlete/profile", json=one_more).status_code == 422
    absurd_lift = {**ALEX_PROFILE, "estimated_1rm": {"deadlift": 10**40}}
    assert c.post("/v1/athlete/profile", json=absurd_lift).status_code == 422
    long_zone = c.patch("/v1/notifications/preferences", json={"timezone": "z" * 5000})
    assert long_zone.status_code == 422


def test_reserving_checks_and_writes_as_one_step(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two requests must not both check before either has written its reservation."""
    c, _ = client
    _new_block(c, fake_anthropic)
    user_id = _user_id(session_factory)
    held: list[bool] = []
    real_check = usage.check

    def check_under_lock(db: Session, uid: uuid.UUID, now: datetime | None = None) -> None:
        held.append(usage._RESERVE_LOCK.locked())
        real_check(db, uid, now)

    monkeypatch.setattr(usage, "check", check_under_lock)
    with session_factory() as db:
        reservation = usage.reserve(db, user_id, "chat")
        assert held == [True] and not usage._RESERVE_LOCK.locked()
        row = db.get(orm.UsageEvent, reservation)
        assert row is not None and row.pending and row.cost_usd == get_settings().max_cost_usd


def test_a_plan_that_failed_before_the_coach_started_costs_nothing(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reservation left behind here kept the athlete "busy" for fifteen minutes."""
    from obelisk_api.services import orchestrator

    c, _ = client
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200

    def broken_profile(_: Any) -> Any:
        raise ValueError("profile could not be read")

    monkeypatch.setattr(orchestrator, "profile_to_athlete", broken_profile)
    resp = c.post("/v1/blocks", json={"name": "B", "goal": "strength"})
    assert resp.status_code == 503
    assert _ledger(session_factory) == []
    assert fake_anthropic.messages.calls == []


def test_a_paid_plan_that_could_not_be_saved_is_still_charged(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, _ = client
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    fake_anthropic.queue(*draft_then_explain())
    real_commit = Session.commit
    commits = {"n": 0}

    def fail_saving_the_plan(self: Session) -> None:
        commits["n"] += 1
        if commits["n"] == 2:  # 1 = the reservation, 2 = saving the new plan
            raise RuntimeError("database went away")
        real_commit(self)

    monkeypatch.setattr(Session, "commit", fail_saving_the_plan)
    resp = c.post("/v1/blocks", json={"name": "B", "goal": "strength"})
    monkeypatch.undo()
    assert resp.status_code == 503

    charged = _ledger(session_factory)
    assert len(charged) == 1 and charged[0].pending is False
    assert charged[0].cost_usd == pytest.approx(2 * _ONE_TURN, rel=0.05)
    assert c.get("/v1/blocks").json() == []  # and no half-made plan is left behind


def test_leaving_before_the_reply_starts_frees_the_budget(
    client: Client, fake_anthropic: FakeAnthropic, session_factory: sessionmaker[Session]
) -> None:
    import asyncio

    from starlette.requests import Request

    from obelisk_api.domain.schemas import ChatIn
    from obelisk_api.routes import blocks as routes

    c, _ = client
    bid = _new_block(c, fake_anthropic)
    before = len(_ledger(session_factory))

    async def open_then_leave() -> None:
        with session_factory() as db:
            user = db.scalars(select(orm.User)).one()
            request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
            response = await routes.chat(
                request, uuid.UUID(bid), ChatIn(message="hello"), user, db, fake_anthropic
            )
            assert len(_ledger(session_factory)) == before + 1  # budget set aside
            events = response.body_iterator
            assert (await events.__anext__())["event"] == "open"
            await events.aclose()  # the client disconnects here

    asyncio.run(open_then_leave())
    assert len(_ledger(session_factory)) == before
    assert len(fake_anthropic.messages.calls) == 2  # only the plan's two calls


def test_a_url_cannot_forge_a_log_line(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    c, _ = client
    with caplog.at_level(logging.INFO, logger="obelisk.request"):
        c.get("/v1/blocks/x%0A2026-01-01%20INFO%20forged%20line%0D?also=%0Athis")
    lines = [r.getMessage() for r in caplog.records if r.name == "obelisk.request"]
    assert len(lines) == 1
    assert "\n" not in lines[0] and "\r" not in lines[0] and "also" not in lines[0]
    assert "path=/v1/blocks/x%0A2026" in lines[0]


@pytest.mark.parametrize(
    ("typed", "is_a_load"),
    [
        ("I pulled 315 lb on it last month", True),
        ("my max is 315.", True),
        ("142.5 kg for a single", True),
        ("did 225 for 5 last week", True),
        ("I can only train 60 minutes", False),
        ("keep me at 135-150 bpm", False),
        ("go 100 percent on this", False),
        ("I run 25 miles a week and I'm 34 years old", False),
        ("around 90% effort for 12 weeks", False),
        ("swap it for the whole plan", False),
    ],
)
def test_only_a_weight_counts_as_a_stated_load(typed: str, is_a_load: bool) -> None:
    from obelisk_api.tools.registry import _mentions_a_load

    assert _mentions_a_load(typed) is is_a_load


def test_planner_errors_do_not_quote_the_athletes_data() -> None:
    from pydantic import ValidationError

    from obelisk_api.domain.models import Athlete

    with pytest.raises(ValidationError) as failed:
        Athlete.model_validate({"name": "Private Name", "age": "not-a-number-Lisbon"})
    assert "Lisbon" not in str(failed.value) and "Private Name" not in str(failed.value)


# --- found by the third review -------------------------------------------------------


def test_saving_part_of_a_profile_does_not_erase_the_rest(client: Client) -> None:
    """The iOS app does not know about injuries; saving bodyweight there used to reset
    them, after which the coach could programme the injured movement."""
    c, _ = client
    full = {
        **ALEX_PROFILE,
        "injuries": [{"description": "left knee"}],
        "maf_data": {"current_weekly_mileage": 20},
    }
    assert c.post("/v1/athlete/profile", json=full).status_code == 200
    from_phone = {"name": "Alex", "age": 35, "bodyweight_lb": 180, "primary_goals": ["a", "b"]}
    saved = c.post("/v1/athlete/profile", json=from_phone)
    assert saved.status_code == 200
    body = saved.json()
    assert body["bodyweight_lb"] == 180 and body["primary_goals"] == ["a", "b"]
    assert body["injuries"] == [{"description": "left knee"}]
    assert body["maf_data"] == {"current_weekly_mileage": 20}
    cleared = c.post("/v1/athlete/profile", json={**full, "injuries": []}).json()
    assert cleared["injuries"] == []  # sending an empty list still clears them


def test_a_profile_saved_before_the_limits_still_loads(
    client: Client, session_factory: sessionmaker[Session]
) -> None:
    c, _ = client
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    with session_factory() as db:
        stored = db.scalars(select(orm.AthleteProfile)).one()
        stored.primary_goals = ["g" * 5000]
        db.commit()
    loaded = c.get("/v1/athlete/profile")
    assert loaded.status_code == 200 and len(loaded.json()["primary_goals"][0]) == 5000


def test_limits_fit_what_the_apps_really_send(client: Client) -> None:
    c, _ = client
    comma_split_goal = [f"goal {i}" for i in range(25)]  # iOS splits the goal on commas
    injury_in_chinese = [{"description": "膝" * 400}]  # counted as typed, not as escapes
    profile = {**ALEX_PROFILE, "primary_goals": comma_split_goal, "injuries": injury_in_chinese}
    assert c.post("/v1/athlete/profile", json=profile).status_code == 200
