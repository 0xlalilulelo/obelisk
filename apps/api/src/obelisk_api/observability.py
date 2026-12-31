"""Server logs: enough to see what happened, never what an athlete said.

Each request gets an id (returned as ``X-Request-ID``) and one line on completion:
method, path, status, duration and the user id. No bodies, no query strings, no
names or emails — chat text, profiles and plans never reach the log.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("obelisk.request")

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_QUIET_PATHS = ("/v1/healthz",)
# The largest legitimate request is a batch of wearable samples.
MAX_BODY_BYTES = 4 * 1024 * 1024
_CONTENT_LOGGERS = ("sse_starlette", "anthropic", "httpx", "httpcore")


def configure_logging(level: str = "INFO") -> None:
    """Send the application's logs to stderr. Safe to call more than once."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(format=_FORMAT)
    root.setLevel(level.upper())
    # These libraries log message content at DEBUG (streamed reply chunks, full model
    # requests). Pin them so turning on debug logging can never expose a conversation.
    for name in _CONTENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


class BodyLimitMiddleware:
    """Refuse oversized request bodies before anything parses them. Field limits in the
    schemas do the precise work; this is the backstop for memory and for any field
    someone forgets to bound. Bodies must declare their length."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            refusal = self._refusal(headers)
            if refusal is not None:
                status_code, detail = refusal
                await _send_json(send, status_code, detail)
                return
        await self.app(scope, receive, send)

    def _refusal(self, headers: dict[bytes, bytes]) -> tuple[int, str] | None:
        declared = headers.get(b"content-length")
        if declared is None:
            if b"transfer-encoding" in headers:
                return 411, "Send a Content-Length with the request."
            return None
        if not declared.isdigit() or int(declared) > self.max_bytes:
            return 413, "That request is too large."
        return None


def _loggable_path(scope: Scope) -> str:
    """The path as the client sent it (still percent-encoded, no query string), so an
    encoded newline cannot start a forged log line; printable ASCII only, and bounded."""
    raw = scope.get("raw_path")
    text = raw.decode("latin-1") if isinstance(raw, bytes) else str(scope.get("path", ""))
    text = text.split("?", 1)[0]
    return "".join(ch if "!" <= ch <= "~" else "?" for ch in text)[:200]


async def _send_json(send: Send, status_code: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestLogMiddleware:
    """Pure ASGI (not BaseHTTPMiddleware), so streamed chat replies are not buffered."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex[:12]
        started = time.perf_counter()
        outcome: dict[str, Any] = {"status": 500}

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                outcome["status"] = message["status"]
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            self._log(scope, request_id, outcome["status"], started)

    @staticmethod
    def _log(scope: Scope, request_id: str, status: int, started: float) -> None:
        if scope.get("path", "") in _QUIET_PATHS and status < 400:
            return
        path = _loggable_path(scope)
        user = scope.get("state", {}).get("rate_limit_user", "-")
        level = logging.ERROR if status >= 500 else logging.INFO
        logger.log(
            level,
            "request id=%s method=%s path=%s status=%d duration_ms=%d user=%s",
            request_id,
            scope.get("method", "-"),
            path,
            status,
            int((time.perf_counter() - started) * 1000),
            user,
        )
