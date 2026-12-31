"""Spend limits: the host pays for every coach reply, so each athlete (and the whole
service) has a ceiling. Hitting it must cost nothing further and say so plainly."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from obelisk_api.config import get_settings
from obelisk_api.db import models as orm
from tests.conftest import (
    ALEX_PROFILE,
    FakeAnthropic,
    draft_then_explain,
    end_turn,
    tool_use_block,
    usage,
)

Client = tuple[TestClient, Callable[[str], None]]
# One scripted model call costs about $0.0078, so a two-call turn is about $0.0156.
_ONE_TURN = 0.0156


@pytest.fixture
def caps(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    settings = get_settings()

    def set_caps(*, daily: float = 0, monthly: float = 0, service: float = 0) -> None:
        monkeypatch.setattr(settings, "user_daily_cost_cap_usd", daily)
        monkeypatch.setattr(settings, "user_monthly_cost_cap_usd", monthly)
        monkeypatch.setattr(settings, "service_daily_cost_cap_usd", service)

    set_caps()  # off unless a test turns one on
    yield set_caps


def _new_block(c: TestClient, fake: FakeAnthropic) -> Any:
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    fake.queue(*draft_then_explain())
    return c.post("/v1/blocks", json={"name": "Crucible-25", "goal": "strength"})


def _chat(c: TestClient, bid: str, fake: FakeAnthropic, message: str = "hello") -> Any:
    fake.queue(end_turn("Sure."))
    return c.post(f"/v1/blocks/{bid}/chat", json={"message": message})


def _events(session_factory: sessionmaker[Session]) -> list[orm.UsageEvent]:
    with session_factory() as db:
        return sorted(db.scalars(select(orm.UsageEvent)).all(), key=lambda e: e.created_at)


def test_every_turn_is_recorded_against_the_athlete(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic).json()["id"]
    assert _chat(c, bid, fake_anthropic).status_code == 200

    created, chatted = _events(session_factory)
    assert (created.kind, chatted.kind) == ("block_creation", "chat")
    assert created.user_id is not None and created.user_id == chatted.user_id
    assert created.cost_usd == pytest.approx(_ONE_TURN, rel=0.05)
    assert chatted.cost_usd == pytest.approx(_ONE_TURN / 2, rel=0.05)
    assert created.tokens_in == 4000 and created.tokens_out == 240


def test_daily_limit_stops_further_spend_and_says_so(
    client: Client, fake_anthropic: FakeAnthropic, caps: Callable[..., None]
) -> None:
    c, set_user = client
    caps(daily=0.02)
    bid = _new_block(c, fake_anthropic).json()["id"]  # ~$0.016: under the limit
    assert _chat(c, bid, fake_anthropic).status_code == 200  # ~$0.023: now over

    calls_before = len(fake_anthropic.messages.calls)
    refused = c.post(f"/v1/blocks/{bid}/chat", json={"message": "one more"})
    assert refused.status_code == 429
    detail = refused.json()["detail"]
    assert "today" in detail.lower() and "limit" in detail.lower()
    assert "$" not in detail  # the athlete is not shown the host's costs
    assert int(refused.headers["Retry-After"]) > 0
    assert len(fake_anthropic.messages.calls) == calls_before  # nothing was spent
    assert "one more" not in json.dumps(c.get(f"/v1/blocks/{bid}/messages").json())

    blocked = c.post("/v1/blocks", json={"name": "Another", "goal": "strength"})
    assert blocked.status_code == 429

    set_user("user_b")  # someone else is not affected
    assert _new_block(c, fake_anthropic).status_code == 201


def test_monthly_limit_counts_earlier_days_but_daily_does_not(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic).json()["id"]
    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with session_factory() as db:
        event = db.scalars(select(orm.UsageEvent)).one()
        user_id = event.user_id
        # Spend from last month, which must not count against this month.
        db.add(
            orm.UsageEvent(
                user_id=user_id,
                kind="chat",
                cost_usd=50.0,
                created_at=month_start - timedelta(days=2),
            )
        )
        db.commit()

    caps(daily=0.02, monthly=1.0)
    assert _chat(c, bid, fake_anthropic).status_code == 200

    caps(monthly=0.01)  # this month's ~$0.023 is over a one-cent limit
    refused = c.post(f"/v1/blocks/{bid}/chat", json={"message": "again"})
    assert refused.status_code == 429 and "month" in refused.json()["detail"].lower()


def test_service_wide_limit_protects_the_host(
    client: Client, fake_anthropic: FakeAnthropic, caps: Callable[..., None]
) -> None:
    c, set_user = client
    assert _new_block(c, fake_anthropic).status_code == 201
    caps(service=0.01)
    set_user("user_b")
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    refused = c.post("/v1/blocks", json={"name": "B", "goal": "strength"})
    assert refused.status_code == 429
    assert "capacity" in refused.json()["detail"].lower()


def test_a_failed_turn_still_counts_what_it_spent(
    client: Client,
    fake_anthropic: FakeAnthropic,
    session_factory: sessionmaker[Session],
    caps: Callable[..., None],
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic).json()["id"]
    paid_call = SimpleNamespace(
        content=[tool_use_block("get_plan_json", "tu1", {})],
        stop_reason="tool_use",
        usage=usage(),
    )
    real_create = fake_anthropic.messages.create
    fake_anthropic.queue(paid_call)

    def fail_on_second(**kwargs: Any) -> Any:
        if kwargs["messages"][-1]["role"] == "user" and isinstance(
            kwargs["messages"][-1]["content"], list
        ):
            raise RuntimeError("upstream fell over after we had already paid once")
        return real_create(**kwargs)

    fake_anthropic.messages.create = fail_on_second  # type: ignore[method-assign]
    resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": "show me the plan"})
    assert "event: error" in resp.text

    failed = _events(session_factory)[-1]
    assert failed.kind == "chat" and failed.cost_usd == pytest.approx(_ONE_TURN / 2, rel=0.05)
    assert "show me the plan" not in json.dumps(c.get(f"/v1/blocks/{bid}/messages").json())


def test_limits_of_zero_are_off(
    client: Client, fake_anthropic: FakeAnthropic, caps: Callable[..., None]
) -> None:
    c, _ = client
    bid = _new_block(c, fake_anthropic).json()["id"]
    for _ in range(3):
        assert _chat(c, bid, fake_anthropic).status_code == 200


def test_settings_never_print_a_secret() -> None:
    from obelisk_api.config import Settings

    secret = "s3cr3t-value-that-must-not-appear"
    settings = Settings(
        anthropic_api_key=secret,
        clerk_secret_key=secret,
        dev_auth_token=secret,
        stripe_secret_key=secret,
        stripe_webhook_secret=secret,
        apns_private_key=secret,
        posthog_api_key=secret,
        sentry_dsn=secret,
        database_url=f"postgresql+psycopg://user:{secret}@db/obelisk",
    )
    assert secret not in repr(settings) and secret not in str(settings)
