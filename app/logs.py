"""Logging that never holds a member token or an IP address (app spec §3.4).

Member links, report links and sign-in links carry a token in the path
(``/r/<token>``, ``/join/<token>``, ``/report/<token>``, ``/signin/<token>``). Every handler the
app installs gets ``RedactingFilter``, which rewrites them to ``/r/[token]``,
``/report/[token]`` and ``/signin/[token]`` in the message and in any traceback. Uvicorn's own access log
is turned off (it logs client IPs); ``access_log_middleware`` logs method,
redacted path and status only.
"""

from __future__ import annotations

import logging
import re
import sys
import time

REDACTED = "/r/[token]"
REPORT_REDACTED = "/report/[token]"
JOIN_REDACTED = "/join/[token]"
SIGNIN_REDACTED = "/signin/[token]"
_TOKEN_PATH = re.compile(r"/r/[^/?#\s\"'<>]+")
_REPORT_TOKEN_PATH = re.compile(r"/report/[^/?#\s\"'<>]+")
_JOIN_TOKEN_PATH = re.compile(r"/join/[^/?#\s\"'<>]+")
_SIGNIN_TOKEN_PATH = re.compile(r"/signin/[^/?#\s\"'<>]+")

access_logger = logging.getLogger("app.access")


def redact(text: str) -> str:
    text = _TOKEN_PATH.sub(REDACTED, text)
    text = _REPORT_TOKEN_PATH.sub(REPORT_REDACTED, text)
    text = _JOIN_TOKEN_PATH.sub(JOIN_REDACTED, text)
    return _SIGNIN_TOKEN_PATH.sub(SIGNIN_REDACTED, text)


class RedactingFilter(logging.Filter):
    """Put on handlers, so it also sees records from every child logger."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a bad format string: keep the raw parts, redacted
            message = f"{record.msg} {record.args}"
        record.msg, record.args = redact(message), None
        if record.exc_info:
            text = logging.Formatter().formatException(record.exc_info)
            record.exc_text, record.exc_info = redact(text), None
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def configure_logging(level: int = logging.INFO, stream=None) -> logging.Handler:
    """One root handler, redacting. Uvicorn's loggers propagate to it."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # it logs IP addresses
    return handler


async def access_log_middleware(request, call_next):
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        ms = (time.perf_counter() - start) * 1000
        access_logger.info("%s %s %d %.0fms", request.method, redact(request.url.path), status, ms)
