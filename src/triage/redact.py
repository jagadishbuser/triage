"""Scrub secrets and personal data from anything the model will see.

Every tool result passes through `redact` before it leaves the evidence
server, so a token printed in a CI log never reaches the prompt, the trace or
the incident issue. The patterns err on the side of hiding too much.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

MASK = "[REDACTED]"

# Names that look secret but are not (dbt and SQL config). A bare `key` is
# NOT here: `?key=` is how USDA Quick Stats takes its API key.
_SAFE_NAMES = re.compile(r"(?i)^(unique_key|primary_key|partition_key|sort_key|key_columns|keys)$")
_SECRET_NAME = (
    r"[A-Za-z0-9_.-]*(?:api[_-]?key|apikey|secret|token|passw(?:or)?d|pwd|private[_-]?key|access[_-]?key|key)"
)


def _named_secret(match: re.Match[str]) -> str:
    if _SAFE_NAMES.match(match.group(1).split(".")[-1]):
        return match.group(0)
    return f"{match.group(1)}{match.group(2)}{MASK}"


_RULES: list[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]] = [
    # Provider tokens with a recognisable prefix.
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), MASK),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), MASK),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{10,}"), MASK),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), MASK),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), MASK),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"), MASK),
    (re.compile(r"\blsv2_[A-Za-z0-9_]{20,}"), MASK),
    # JSON web tokens.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), MASK),
    # Authorization headers.
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer|token|basic)\s+[^\s'\"]+"), rf"\1\2 {MASK}"),
    # Credentials in URLs: https://user:pass@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@"), rf"\1{MASK}@"),
    # name=value / name: value where the name says secret (query strings, env, YAML, JSON).
    (
        re.compile(rf"(?i)\b({_SECRET_NAME})(\"?\s*[=:]\s*\"?)(?!\[REDACTED\])([^\s&'\",;}}]{{4,}})"),
        _named_secret,
    ),
    # Space-separated config lines: spark.foo.password   value
    (re.compile(rf"(?im)^(\s*{_SECRET_NAME})(\s+)(?!\[REDACTED\])(\S+)\s*$"), _named_secret),
    # Email addresses.
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
]


def redact_text(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any) -> Any:
    """Redact every string inside a JSON-like value."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value
