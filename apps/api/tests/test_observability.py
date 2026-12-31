"""Logs must show what happened without ever holding what an athlete said."""

from __future__ import annotations

import logging
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ALEX_PROFILE, FakeAnthropic, draft_then_explain, end_turn

Client = tuple[TestClient, Callable[[str], None]]
_SECRET_QUESTION = "my knee hurts since the accident in Lisbon"
_SECRET_REPLY = "Rest the knee and see a physio about the Lisbon injury."


def test_each_request_is_logged_once_with_an_id(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    c, _ = client
    with caplog.at_level(logging.INFO, logger="obelisk.request"):
        resp = c.get("/v1/athlete/profile?debug=secret-query-value")
    assert resp.status_code == 404
    request_id = resp.headers["X-Request-ID"]
    lines = [r.getMessage() for r in caplog.records if r.name == "obelisk.request"]
    assert len(lines) == 1
    assert f"id={request_id}" in lines[0]
    assert "method=GET path=/v1/athlete/profile status=404" in lines[0]
    assert "secret-query-value" not in lines[0]


def test_health_checks_do_not_fill_the_log(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    c, _ = client
    with caplog.at_level(logging.INFO, logger="obelisk.request"):
        assert c.get("/v1/healthz").status_code == 200
    assert not [r for r in caplog.records if r.name == "obelisk.request"]


def test_a_conversation_never_reaches_the_log_or_stdout(
    client: Client,
    fake_anthropic: FakeAnthropic,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    c, _ = client
    assert c.post("/v1/athlete/profile", json=ALEX_PROFILE).status_code == 200
    fake_anthropic.queue(*draft_then_explain())
    with caplog.at_level(logging.DEBUG):
        bid = c.post("/v1/blocks", json={"name": "B", "goal": "private goal text"}).json()["id"]
        fake_anthropic.queue(end_turn(_SECRET_REPLY))
        resp = c.post(f"/v1/blocks/{bid}/chat", json={"message": _SECRET_QUESTION})
    assert "Lisbon" in resp.text  # the athlete does get the reply

    captured = capsys.readouterr()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for private in ("Lisbon", "private goal text", "Alex", "Drafted your cycle"):
        assert private not in logged
        assert private not in captured.out and private not in captured.err
    turn_lines = [r.getMessage() for r in caplog.records if "coach turn" in r.getMessage()]
    assert len(turn_lines) == 2 and "cost_usd=" in turn_lines[1] and "kind=chat" in turn_lines[1]
