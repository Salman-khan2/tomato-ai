"""Safe structured logging utilities that never emit secrets or request bodies."""

from __future__ import annotations

import logging
import re

_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_KEY_PATTERN = re.compile(
    r"(tmt_[a-f0-9]{8}_[A-Za-z0-9\-_]+|sk-[A-Za-z0-9\-_]{10,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,})"
)
_EMAIL_LOG_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def redact_sensitive_text(message: str) -> str:
    """Redact potential bearer tokens, API keys, and emails from log/error strings."""
    redacted = _BEARER_PATTERN.sub(r"\1[REDACTED]", message)
    redacted = _KEY_PATTERN.sub("[REDACTED_KEY]", redacted)
    redacted = _EMAIL_LOG_PATTERN.sub("[REDACTED_EMAIL]", redacted)
    return redacted


class RedactingFilter(logging.Filter):
    """Logging filter that strips secret-like tokens from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            record.args = tuple(
                redact_sensitive_text(arg) if isinstance(arg, str) else arg
                for arg in (record.args if isinstance(record.args, tuple) else (record.args,))
            )
        return True


def configure_logging(level: str = "INFO") -> None:
    """Configure application logging with secret redaction."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        root.addHandler(handler)
    for handler in root.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
