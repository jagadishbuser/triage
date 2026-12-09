"""The diagnosis the agent must produce, and the checks it must pass.

A diagnosis is rejected (and sent back with the reasons) when a claim has no
citation, cites an evidence id that does not exist, or proposes an action the
policy in actions.py would refuse. The checks are code, not prompt.
"""

from __future__ import annotations

from typing import Any

from triage.evidence import EVIDENCE_ID

CATEGORIES = [
    "schema_drift",  # an upstream renamed, added or removed a field
    "type_change",  # an upstream changed a field's type
    "freshness",  # an upstream is late or silent
    "duplicates",  # duplicate records break a uniqueness guarantee
    "resource",  # out of memory, disk or time in the compute layer
    "logic_bug",  # transformation logic computes the wrong thing
    "credential",  # a missing, expired or revoked secret
    "transient_upstream",  # an upstream API error that a retry can clear
    "bad_data",  # upstream sent values that break the contract; the contract is right
    "code_regression",  # a recent commit broke something that worked
    "unknown",
]
ACTIONS = ["draft_pr", "rerun", "escalate"]

# What the models see. The order breaks ties: pick the first category that fits.
CATEGORY_GUIDE = """Categories (when more than one fits, pick the first in this list that does):
- credential: a missing, expired or revoked secret (401/403 from a source).
- transient_upstream: a source API error a retry can clear (5xx, timeout, reset).
- freshness: a source is late or silent; nothing in the data or code is wrong.
- code_regression: a commit since the last green run introduced the failure,
  whatever kind of bug it is. The diff shows the change.
- schema_drift: a source renamed, added or removed a field.
- type_change: a source changed a field's type.
- duplicates: duplicate or near-duplicate records break a uniqueness guarantee,
  with no commit behind it, even if the dedup logic could be stronger.
- bad_data: a source sent values that break a rule that is right.
- resource: out of memory, disk or time in the compute layer.
- logic_bug: transformation logic computes the wrong thing, and no recent
  commit introduced it (it was wrong before and new data exposed it).
- unknown: the evidence does not settle it.
"""

_EVIDENCE_LIST = {"type": "array", "items": {"type": "string"}}

DIAGNOSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "title",
        "category",
        "culprit",
        "summary",
        "since",
        "impact",
        "root_cause",
        "hypotheses",
        "claims",
        "confidence",
        "confidence_reason",
        "action",
        "action_reason",
        "edits",
        "how_to_verify",
    ],
    "properties": {
        "title": {"type": "string", "description": "One-line root cause, under 90 characters."},
        "category": {"type": "string", "enum": CATEGORIES},
        "culprit": {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "name"],
            "properties": {
                "kind": {"type": "string", "enum": ["file", "table", "source", "step", "config", "dataset"]},
                "name": {
                    "type": "string",
                    "description": "Repo path, table (schema.table), source (cbot/noaa/usda), step or dataset.",
                },
            },
        },
        "summary": {"type": "string", "description": "What broke, in two sentences."},
        "since": {"type": "string", "description": "When it started: run id and time, or commit."},
        "impact": {"type": "array", "items": {"type": "string"}, "description": "Gold tables now stale."},
        "root_cause": {"type": "string"},
        "hypotheses": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["statement", "verdict", "evidence"],
                "properties": {
                    "statement": {"type": "string"},
                    "verdict": {"type": "string", "enum": ["confirmed", "rejected", "unverified"]},
                    "evidence": _EVIDENCE_LIST,
                },
            },
        },
        "claims": {
            "type": "array",
            "description": "Every factual statement the diagnosis relies on, each with evidence ids.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "evidence"],
                "properties": {"text": {"type": "string"}, "evidence": _EVIDENCE_LIST},
            },
        },
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "confidence_reason": {"type": "string"},
        "action": {"type": "string", "enum": ACTIONS},
        "action_reason": {"type": "string"},
        "edits": {
            "type": "array",
            "description": "For draft_pr only: exact find/replace edits. Empty otherwise.",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["path", "find", "replace"],
                "properties": {
                    "path": {"type": "string"},
                    "find": {"type": "string", "description": "Exact text that occurs once in the file."},
                    "replace": {"type": "string"},
                },
            },
        },
        "how_to_verify": {"type": "string", "description": "The exact check a human should run."},
    },
}


def check_citations(diagnosis: dict[str, Any], known_ids: set[str]) -> list[str]:
    """Problems with the diagnosis's citations; an empty list means it passes."""
    problems = []
    claims = diagnosis.get("claims") or []
    if not claims:
        problems.append("The diagnosis has no claims. State the facts it relies on, each with evidence ids.")
    for i, claim in enumerate(claims, start=1):
        ids = claim.get("evidence") or []
        if not ids:
            problems.append(f"Claim {i} ({claim.get('text', '')[:60]!r}) cites no evidence.")
        for evidence_id in ids:
            if evidence_id not in known_ids:
                problems.append(f"Claim {i} cites {evidence_id}, which does not exist.")
    for i, hypothesis in enumerate(diagnosis.get("hypotheses") or [], start=1):
        for evidence_id in hypothesis.get("evidence") or []:
            if evidence_id not in known_ids:
                problems.append(f"Hypothesis {i} cites {evidence_id}, which does not exist.")
        if hypothesis.get("verdict") != "unverified" and not hypothesis.get("evidence"):
            problems.append(f"Hypothesis {i} is {hypothesis.get('verdict')} without evidence.")
    # Ids written inline in prose must exist too.
    for field_name in ("root_cause", "summary", "confidence_reason", "action_reason"):
        for evidence_id in EVIDENCE_ID.findall(diagnosis.get(field_name) or ""):
            if evidence_id not in known_ids:
                problems.append(f"{field_name} mentions {evidence_id}, which does not exist.")
    if not any(c.get("evidence") for c in claims if c.get("evidence")):
        problems.append("No claim is backed by evidence.")
    return problems


def cited_ids(diagnosis: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for claim in diagnosis.get("claims") or []:
        ids.extend(claim.get("evidence") or [])
    for field_name in ("root_cause", "summary"):
        ids.extend(EVIDENCE_ID.findall(diagnosis.get(field_name) or ""))
    return sorted(set(ids), key=lambda e: int(e[1:]))
