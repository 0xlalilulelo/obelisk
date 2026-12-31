"""Run the real API on localhost with a scripted stand-in for Anthropic.

For end-to-end checks of the clients (stream framing, approval gate, week view)
over real HTTP without secrets or token spend. Everything else is real: the
FastAPI app, the agent loop, the tools, the plan builders and a SQLite database.

    DEV_AUTH_TOKEN=<any test value> uv run python e2e/serve_fake.py [port]

The stand-in coach reacts to the athlete's last message:
  "Create my training cycle…" -> drafts a plan      "swap…"  -> stages a deadlift swap
  "yes…" -> commits the staged change               "no…"    -> discards it
  "boom" -> fails the turn                           anything else -> a short reply
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_DB = Path(tempfile.mkdtemp(prefix="obelisk-e2e-")) / "e2e.db"
# Always a throwaway SQLite file: this script must never write scripted coach data
# into a real database, even if DATABASE_URL is exported in the shell.
os.environ["DATABASE_URL"] = f"sqlite:///{_DB.as_posix()}"
os.environ["ENVIRONMENT"] = "development"
os.environ["RATE_LIMIT_ENABLED"] = "false"

import uvicorn  # noqa: E402

from obelisk_api.db.base import Base, engine  # noqa: E402
from obelisk_api.deps import get_anthropic_client  # noqa: E402
from obelisk_api.main import create_app  # noqa: E402

_DRAFT = {
    "program_model": "hybrid_531",
    "title": "E2E Block",
    "goals": ["aerobic base + strength"],
}
_SWAP = {
    "scope": "wave_1",
    "day": "Fri",
    "new_lift_key": "trap_bar_deadlift",
    "new_display_name": "Trap Bar Deadlift",
}


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=2000,
        output_tokens=120,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
    )


def _say(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn", usage=_usage()
    )


def _call(name: str, tool_input: dict[str, Any]) -> SimpleNamespace:
    block = SimpleNamespace(type="tool_use", name=name, id=f"tu_{name}", input=tool_input)
    return SimpleNamespace(content=[block], stop_reason="tool_use", usage=_usage())


class _ScriptedMessages:
    def create(self, **kwargs: Any) -> SimpleNamespace:
        last = kwargs["messages"][-1]["content"]
        if not isinstance(last, str):  # a tool result: wrap the turn up
            return _say(f"Done. Tool said: {str(last[0]['content'])[:200]}")
        text = last.lower()
        if text.startswith("create my training cycle"):
            return _call("draft_cycle_plan", _DRAFT)
        if "boom" in text:
            raise RuntimeError("scripted upstream failure")
        if "swap" in text:
            return _call("swap_lift", _SWAP)
        if text.startswith("yes"):
            return _call("commit_plan_update", {})
        if text.startswith("no"):
            return _call("discard_plan_update", {})
        return _say("Your MAF cap is 180 minus your age — keep easy days under it.")


def main() -> None:
    if not os.environ.get("DEV_AUTH_TOKEN"):
        sys.exit("Set DEV_AUTH_TOKEN to any test value; clients send it as the bearer token.")
    Base.metadata.create_all(engine)
    app = create_app()
    app.dependency_overrides[get_anthropic_client] = lambda: SimpleNamespace(
        messages=_ScriptedMessages()
    )
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
