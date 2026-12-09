"""What an incident costs, a hard cap per incident, and a monthly alarm.

Same pattern as Silo's budget: count real token usage from every response,
price it from a table, and refuse the next call once the cap is reached.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from triage.settings import PRICES


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    calls: int = 0

    def add(self, usage: Any) -> None:
        """Add an Anthropic `Usage` object from one response."""
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        self.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.calls += 1

    def cost(self, model: str) -> float:
        price = price_for(model)
        return (
            self.input_tokens * price["input"]
            + self.output_tokens * price["output"]
            + self.cache_write_tokens * price["cache_write"]
            + self.cache_read_tokens * price["cache_read"]
        ) / 1_000_000


def price_for(model: str) -> dict[str, float]:
    if model in PRICES:
        return PRICES[model]
    # An unknown model (say a fallback) is billed at the most expensive known rate,
    # so the cap errs on the side of stopping early.
    return max(PRICES.values(), key=lambda p: p["output"])


@dataclass
class IncidentBudget:
    """Spend for one incident, by model, with a hard cap."""

    cap_usd: float
    by_model: dict[str, Usage] = field(default_factory=dict)

    @property
    def spent(self) -> float:
        return sum(u.cost(m) for m, u in self.by_model.items())

    def record(self, model: str, usage: Any) -> float:
        before = self.spent
        self.by_model.setdefault(model, Usage()).add(usage)
        return self.spent - before

    def check(self, reserve_usd: float = 0.0) -> None:
        """Raise if spending `reserve_usd` more would pass the cap."""
        if self.spent + reserve_usd > self.cap_usd:
            raise BudgetExceeded(
                f"The ${self.cap_usd:.2f} incident budget would be exceeded "
                f"(${self.spent:.4f} spent, next step needs up to ${reserve_usd:.4f})."
            )

    def output_allowance(self, model: str, prompt_chars: int, *, fallbacks: bool = False) -> int:
        """Output tokens the next call can spend without passing the cap.

        The prompt is costed at 3 characters a token (English and JSON run closer
        to 4, so this overestimates), and a call that may be answered by a fallback
        model is priced at the most expensive known rate. Used as max_tokens, this
        makes the cap hard: the worst case of the call fits in what is left.
        """
        price = max(PRICES.values(), key=lambda p: p["output"]) if fallbacks else price_for(model)
        left = self.cap_usd - self.spent - prompt_chars / 3 * price["input"] / 1_000_000
        return max(0, int(left * 1_000_000 / price["output"]))

    def to_json(self) -> dict[str, Any]:
        return {
            "spent_usd": round(self.spent, 6),
            "cap_usd": self.cap_usd,
            "by_model": {m: {**asdict(u), "usd": round(u.cost(m), 6)} for m, u in self.by_model.items()},
        }


class SpendLedger:
    """Spend per UTC month in a small JSON file, for the monthly alarm."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def record(self, usd: float, kind: str) -> None:
        with self._lock:
            ledger = self._read()
            month = ledger.setdefault(_month(), {})
            month[kind] = round(month.get(kind, 0.0) + usd, 6)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(ledger, indent=2))

    def month_to_date(self) -> float:
        return sum(self._read().get(_month(), {}).values())

    def _read(self) -> dict[str, dict[str, float]]:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return {}


def _month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")
