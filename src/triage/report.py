"""The incident issue: what a person reads, plus a machine-readable record.

The record rides in an HTML comment at the end of the issue body, so the
incidents page can be built from the issues themselves.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from triage.diagnosis import cited_ids

RECORD = re.compile(r"<!-- triage:record (\{.*?\}) -->", re.DOTALL)


def issue_title(pipeline: str, diagnosis: dict[str, Any]) -> str:
    title = " ".join(diagnosis.get("title", "cause not determined").split())
    return f"[triage] {pipeline} failed: {title}"[:200]


def action_text(incident) -> str:
    decision = incident.decision
    result = incident.action_result
    if decision.action == "draft_pr":
        pr = incident.pull_request or {}
        return f"opened draft PR #{pr.get('number')} on branch `{pr.get('branch')}` ({pr.get('url', '')})"
    if decision.action == "rerun":
        if result.get("conclusion") == "success":
            return f"re-ran the run once (attempt {result.get('attempt')}); it went green"
        if result.get("conclusion") == "failure":
            return f"re-ran the run once (attempt {result.get('attempt')}); it failed again, so this needs a person"
        return "requested one re-run of the failed jobs"
    text = "escalated: no automatic fix is safe here"
    if decision.overridden:
        text += f" (the agent proposed `{decision.proposed}`; policy refused: {'; '.join(decision.reasons)})"
    return text


def issue_body(incident, pipeline: str, links: dict[str, str], record: dict[str, Any]) -> str:
    d = incident.diagnosis
    titles = {eid: payload.get("title", "") for eid, payload in incident.evidence.items()}

    def cite(ids: list[str]) -> str:
        return f" (evidence: {', '.join(ids)})" if ids else ""

    root_ids = sorted({e for c in d.get("claims", []) for e in c.get("evidence", [])}, key=lambda e: int(e[1:]))
    impact = ", ".join(f"`{t}`" for t in d.get("impact") or []) or "none recorded"
    lines = [
        f"**Summary:** {d.get('summary', '')} Since: {d.get('since', '')}. Stale gold tables: {impact}.",
        "",
        f"**Root cause:** {d.get('root_cause', '')}{cite(root_ids[:6])}",
        "",
        f"**Category:** `{d.get('category')}` · **Culprit:** `{d.get('culprit', {}).get('name', '')}`",
        "",
        f"**Confidence:** {d.get('confidence', 'low')}. {d.get('confidence_reason', '')}",
        "",
        f"**Action taken:** {action_text(incident)}",
        "",
        f"**How to verify:** {d.get('how_to_verify', '')}",
        "",
        "**Claims:**",
    ]
    for claim in d.get("claims", []):
        lines.append(f"- {claim.get('text', '')}{cite(claim.get('evidence', []))}")
    if d.get("hypotheses"):
        lines += ["", "**Hypotheses considered:**"]
        for h in d["hypotheses"]:
            lines.append(f"- {h.get('verdict', '')}: {h.get('statement', '')}{cite(h.get('evidence', []))}")
    lines += ["", "**Evidence:**"]
    for evidence_id in cited_ids(d) or list(titles):
        link = links.get(evidence_id, "")
        shown = f"[{titles.get(evidence_id, '')}]({link})" if link.startswith("http") else titles.get(evidence_id, "")
        if link and not link.startswith("http"):
            shown += f" ({link})"
        lines.append(f"- {evidence_id}: {shown}")
    lines += [
        "",
        f"**Cost:** ${incident.cost_usd:.4f} · tool calls: {len(incident.tool_calls)} · time: {incident.seconds:.0f}s",
        "",
        "Triage reads evidence with read-only tools. It can open issues and draft pull requests on "
        "`triage/*` branches and re-run a run once; it never merges or writes to the lake.",
        "",
        f"<!-- triage:record {json.dumps(record, separators=(',', ':'))} -->",
    ]
    return "\n".join(lines)


def pr_body(incident, issue_hint: str = "") -> str:
    d = incident.diagnosis
    lines = [
        f"Draft fix proposed by Triage for run {incident.run_id}. Review before marking ready; Triage never merges.",
        "",
        f"**Root cause:** {d.get('root_cause', '')}",
        "",
        f"**How to verify:** {d.get('how_to_verify', '')}",
        "",
        "**Edits:**",
    ]
    for edit in d.get("edits", []):
        lines.append(f"- `{edit['path']}`")
    if issue_hint:
        lines += ["", issue_hint]
    return "\n".join(lines)


def make_record(incident, *, repo: str, pipeline: str, planted: bool, fault: str | None, grade=None) -> dict:
    d = incident.diagnosis or {}
    return {
        "run_id": incident.run_id,
        "repo": repo,
        "pipeline": pipeline,
        "kind": "planted" if planted else "real",
        "fault": fault,
        "category": d.get("category"),
        "culprit": d.get("culprit", {}).get("name"),
        "title": d.get("title"),
        "proposed_action": incident.decision.proposed if incident.decision else None,
        "action": incident.decision.action if incident.decision else None,
        "rerun_conclusion": incident.action_result.get("conclusion"),
        "pull_request": (incident.pull_request or {}).get("number"),
        "correct": grade,
        "cost_usd": round(incident.cost_usd, 5),
        "tool_calls": len(incident.tool_calls),
        "seconds": incident.seconds,
        "stopped": incident.stop_reason,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def parse_record(body: str) -> dict[str, Any] | None:
    match = RECORD.search(body or "")
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None
