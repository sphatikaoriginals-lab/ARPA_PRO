"""
Logging configuration.

logging.basicConfig was never called, so everything the "arpa" logger wrote
went nowhere useful -- including the Eka sync failures and clinical-path
exceptions that were deliberately logged rather than swallowed.

In production the output is one JSON object per line, for a log collector.
In development it is readable text.

Patient context and credentials must never reach the log. _REDACT below is the
backstop; the real rule is not to pass them to a log call in the first place.
"""
from __future__ import annotations

import json
import logging
import re
import sys

import config

_REDACT = re.compile(
    r"(api[_-]?key|authorization|bearer|password|secret|token)"
    r"\s*[=:]\s*\S+",
    re.IGNORECASE,
)


class _Redactor(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken format string must not kill logging
            return True
        if _REDACT.search(msg):
            record.msg = _REDACT.sub(r"\1=[redacted]", msg)
            record.args = ()
        return True


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key in ("request_id", "user_id", "ruleset_version", "duration_ms"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False)


_configured = False


def configure_logging() -> None:
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_Redactor())
    if config.LOG_JSON:
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
        )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(config.LOG_LEVEL)
    # uvicorn installs its own handlers; route them through ours so everything
    # lands in one stream in one format.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = [handler]
        lg.propagate = False
    _configured = True
