"""The evidence ledger: every tool result gets an id the diagnosis must cite."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

EVIDENCE_ID = re.compile(r"\bE\d+\b")


@dataclass
class Evidence:
    id: str
    tool: str
    arguments: dict[str, Any]
    title: str
    link: str
    data: dict[str, Any]

    def as_result(self) -> dict[str, Any]:
        return {"evidence_id": self.id, "title": self.title, **self.data}


@dataclass
class Ledger:
    items: list[Evidence] = field(default_factory=list)

    def add(self, tool: str, arguments: dict[str, Any], title: str, link: str, data: dict[str, Any]) -> Evidence:
        evidence = Evidence(f"E{len(self.items) + 1}", tool, arguments, title, link, data)
        self.items.append(evidence)
        return evidence

    def get(self, evidence_id: str) -> Evidence | None:
        return next((e for e in self.items if e.id == evidence_id), None)

    @property
    def ids(self) -> set[str]:
        return {e.id for e in self.items}


def evidence_from_result(text: str) -> dict[str, Any] | None:
    """Parse a tool result (as an MCP client sees it) back into a dict with its id."""
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("evidence_id"), str):
        return payload
    return None
