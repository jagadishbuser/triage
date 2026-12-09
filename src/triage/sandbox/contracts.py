"""Validate upstream records against Grainflow's YAML data contracts.

The rules match Grainflow's producers: required fields, types, allowed values
and numeric bounds, plus `coerce` for numbers that arrive as strings. A record
that breaks any rule is rejected with every rule it broke; the caller sends it
to the dead-letter queue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

DUCKDB_TYPES = {
    "string": "VARCHAR",
    "double": "DOUBLE",
    "long": "BIGINT",
    "int": "INTEGER",
    "timestamp": "TIMESTAMPTZ",
    "date": "DATE",
}


@dataclass(frozen=True)
class Field:
    name: str
    type: str
    required: bool = False
    allowed: tuple[Any, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    coerce: bool = False


@dataclass(frozen=True)
class Contract:
    name: str
    version: int
    table: str
    partition_field: str
    partition_transform: str
    freshness_minutes: int
    fields: tuple[Field, ...]

    @property
    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]


@dataclass
class Verdict:
    accepted: list[dict[str, Any]] = field(default_factory=list)
    # Each rejected record with the (rule, message) pairs it broke.
    rejected: list[tuple[dict[str, Any], list[tuple[str, str]]]] = field(default_factory=list)


def load_contracts(folder: Path) -> dict[str, Contract]:
    contracts = {}
    for path in sorted(folder.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text())
        partition = raw.get("partition") or {}
        contracts[raw["name"]] = Contract(
            name=raw["name"],
            version=int(raw.get("version", 1)),
            table=raw["table"],
            partition_field=partition.get("field", ""),
            partition_transform=partition.get("transform", "identity"),
            freshness_minutes=int(raw.get("freshness_minutes", 60)),
            fields=tuple(
                Field(
                    name=f["name"],
                    type=f["type"],
                    required=bool(f.get("required", False)),
                    allowed=tuple(f["allowed"]) if f.get("allowed") is not None else None,
                    minimum=f.get("minimum"),
                    maximum=f.get("maximum"),
                    coerce=bool(f.get("coerce", False)),
                )
                for f in raw["fields"]
            ),
        )
    return contracts


def validate(contract: Contract, records: list[Any]) -> Verdict:
    verdict = Verdict()
    for record in records:
        if not isinstance(record, dict):
            verdict.rejected.append(({"_raw": record}, [("record is an object", "record is not an object")]))
            continue
        clean, broken = _check(contract, record)
        if broken:
            verdict.rejected.append((record, broken))
        else:
            verdict.accepted.append(clean)
    return verdict


def _check(contract: Contract, record: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    broken = [
        (f"unexpected field {key}", f"unexpected field {key}") for key in record if key not in contract.field_names
    ]
    clean: dict[str, Any] = {}
    for spec in contract.fields:
        value = record.get(spec.name)
        if value is None:
            if spec.required:
                broken.append((f"{spec.name} is required", f"{spec.name} is required"))
            clean[spec.name] = None
            continue
        value, problem = _typed(spec, value)
        if problem:
            broken.append((f"{spec.name} is a {spec.type}", problem))
            continue
        if spec.allowed is not None and not _is_allowed(value, spec.allowed):
            broken.append((f"{spec.name} allowed values", f"{spec.name}: {value!r} is not one of {list(spec.allowed)}"))
        if spec.minimum is not None and value < spec.minimum:
            broken.append(
                (
                    f"{spec.name} minimum {spec.minimum}",
                    f"{spec.name}: {value} is less than the minimum of {spec.minimum}",
                )
            )
        if spec.maximum is not None and value > spec.maximum:
            broken.append(
                (
                    f"{spec.name} maximum {spec.maximum}",
                    f"{spec.name}: {value} is greater than the maximum of {spec.maximum}",
                )
            )
        clean[spec.name] = value
    return clean, broken


def _typed(spec: Field, value: Any) -> tuple[Any, str | None]:
    kind = spec.type
    if kind == "string":
        return (value, None) if isinstance(value, str) else (value, f"{spec.name}: {value!r} is not a string")
    if kind in ("double", "long", "int"):
        if isinstance(value, str) and spec.coerce:
            try:
                value = float(value) if kind == "double" else int(value)
            except ValueError:
                return value, f"{spec.name}: {value!r} is not a {kind}"
        if isinstance(value, bool) or not isinstance(value, int | float):
            return value, f"{spec.name}: {value!r} is not a {kind}"
        if kind != "double" and isinstance(value, float) and not value.is_integer():
            return value, f"{spec.name}: {value!r} is not a {kind}"
        return (float(value) if kind == "double" else int(value)), None
    if kind == "timestamp":
        try:
            return datetime.fromisoformat(str(value)), None
        except ValueError:
            return value, f"{spec.name}: {value!r} is not a timestamp"
    if kind == "date":
        try:
            return date.fromisoformat(str(value)), None
        except ValueError:
            return value, f"{spec.name}: {value!r} is not a date"
    return value, f"{spec.name}: unknown type {kind}"


def _is_allowed(value: Any, allowed: tuple[Any, ...]) -> bool:
    if isinstance(value, str):
        return value.upper() in {str(a).upper() for a in allowed}
    return value in allowed
