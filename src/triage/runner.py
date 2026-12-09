"""Handle one failed run end to end: investigate, act within policy, post the incident."""

from __future__ import annotations

import asyncio
from typing import Any

from triage import actions
from triage.agent import Incident, investigate
from triage.report import issue_body, issue_title, make_record, pr_body
from triage.server import build_server
from triage.settings import Settings
from triage.stores import RunStore
from triage.tools import Toolbox

PIPELINE_NAMES = {"sandbox": "grainflow-refresh"}


async def handle_failure(
    store: RunStore,
    run_id: int,
    executor: actions.Executor,
    llm: Any,
    settings: Settings,
    *,
    repo: str,
    planted: bool = False,
    fault: str | None = None,
    grader=None,
) -> Incident:
    toolbox = Toolbox(store, run_id, settings.runbook_dir, settings.max_tool_calls)
    incident = await investigate(build_server(toolbox), llm, settings, run_id)
    # Executors block (git, HTTP, a sandbox re-run), so keep them off the event loop.
    await asyncio.to_thread(act, incident, executor)
    summary = next(iter(incident.evidence.values()), {})
    pipeline = summary.get("workflow") or PIPELINE_NAMES.get(store.name, "grainflow")
    grade = grader(incident) if grader else None
    record = make_record(incident, repo=repo, pipeline=pipeline, planted=planted, fault=fault, grade=grade)
    labels = ["triage", "planted" if planted else "real"]
    if incident.decision.action == "escalate" or incident.action_result.get("conclusion") == "failure":
        labels.append("needs-human")
    if fault:
        labels.append(f"fault:{fault}")
    links = {e.id: e.link for e in toolbox.ledger.items}
    body = issue_body(incident, pipeline, links, record)
    incident.issue = await asyncio.to_thread(
        executor.open_issue, issue_title(pipeline, incident.diagnosis), body, labels
    )
    return incident


def act(incident: Incident, executor: actions.Executor) -> None:
    """Carry out the action policy allowed. Executors refuse anything outside it, too."""
    decision = incident.decision
    head_sha = next(iter(incident.evidence.values()), {}).get("head_sha", "")
    try:
        if decision.action == "draft_pr":
            files = actions.apply_edits(incident.files, incident.diagnosis["edits"])
            title = f"triage: {incident.diagnosis['title']}"[:120]
            incident.pull_request = executor.open_draft_pr(incident.run_id, head_sha, files, title, pr_body(incident))
        elif decision.action == "rerun":
            incident.action_result = executor.rerun(incident.run_id)
    except actions.ActionRefused as error:
        decision.reasons.append(f"Executor refused: {error}")
        decision.action = "escalate"
