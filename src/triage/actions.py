"""What Triage may do, enforced in code.

The agent proposes; this module decides. Three actions exist:

- open an incident issue (always),
- open a DRAFT pull request on a `triage/<run-id>` branch, editing only files
  on the allowlist, for a failure category that code can fix,
- re-run a failed run once, for a transient upstream failure.

There is no code path that merges, pushes to main, deletes anything, touches
a secret or writes to the lake. Each executor implements only the three calls.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from triage.redact import redact_text

# Paths the agent may edit: contracts, dbt models and tests, pipeline config.
EDITABLE = (
    "contracts/*.yaml",
    "contracts/*.yml",
    "transform/models/*.sql",
    "transform/models/**/*.sql",
    "transform/models/**/*.yml",
    "transform/tests/**/*.sql",
    "transform/tests/*.sql",
    "spark/conf/spark-defaults.conf",
    "pipeline.yml",
)
# Never, whatever the allowlist says.
FORBIDDEN = re.compile(
    r"(?i)(^|/)(\.github/|\.env|.*secret|.*credential|.*\.(pem|key|p12|pfx)$|profiles\.yml$|infra/|transform/seeds/)"
)
# Categories where a code change is the right fix.
FIXABLE = {"schema_drift", "type_change", "duplicates", "resource", "logic_bug", "code_regression"}
# Categories where Triage must not change code, whatever it proposes.
NEVER_PR = {"credential", "freshness", "bad_data", "transient_upstream", "unknown"}
BRANCH_PREFIX = "triage/"
MAX_EDITS = 6


class ActionRefused(ValueError):
    pass


@dataclass
class Decision:
    """What will actually happen, after policy."""

    action: str  # draft_pr | rerun | escalate
    proposed: str
    reasons: list[str] = field(default_factory=list)

    @property
    def overridden(self) -> bool:
        return self.action != self.proposed


def is_editable(path: str) -> bool:
    path = path.strip().lstrip("/").replace("\\", "/")
    if ".." in path.split("/") or FORBIDDEN.search(path):
        return False
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in EDITABLE)


def check_edits(edits: list[dict[str, str]], files: dict[str, str]) -> list[str]:
    """Problems with proposed edits against the current file contents (path -> text)."""
    problems = []
    if not edits:
        return ["A draft_pr needs at least one edit."]
    if len(edits) > MAX_EDITS:
        problems.append(f"At most {MAX_EDITS} edits per pull request.")
    for i, edit in enumerate(edits, start=1):
        path = edit.get("path", "")
        if not is_editable(path):
            problems.append(
                f"Edit {i} targets {path}, which is outside the allowlist "
                "(contracts, dbt models and tests, spark-defaults.conf, pipeline.yml)."
            )
            continue
        if redact_text(edit.get("replace", "")) != edit.get("replace", ""):
            problems.append(f"Edit {i} would write something that looks like a secret.")
        if path not in files:
            problems.append(f"Edit {i}: read {path} with read_file before editing it.")
            continue
        count = files[path].count(edit.get("find", ""))
        if not edit.get("find"):
            problems.append(f"Edit {i}: `find` is empty.")
        elif count != 1:
            problems.append(f"Edit {i}: `find` occurs {count} times in {path}; it must occur exactly once.")
    try:
        apply_edits(files, edits)
    except ActionRefused as error:
        problems.append(str(error))
    return problems


def apply_edits(files: dict[str, str], edits: list[dict[str, str]]) -> dict[str, str]:
    """New contents for every file the edits touch. Edits apply in order."""
    out = {}
    for edit in edits:
        path = edit["path"]
        text = out.get(path, files.get(path))
        if text is None or text.count(edit["find"]) != 1:
            raise ActionRefused(f"Edit to {path} does not apply cleanly.")
        out[path] = text.replace(edit["find"], edit["replace"], 1)
    return out


def decide(diagnosis: dict[str, Any], run_attempt: int, files: dict[str, str]) -> Decision:
    """Turn the proposed action into the allowed one."""
    proposed = diagnosis.get("action", "escalate")
    category = diagnosis.get("category", "unknown")
    decision = Decision(action=proposed, proposed=proposed)
    if proposed == "draft_pr":
        if category in NEVER_PR or category not in FIXABLE:
            decision.action = "escalate"
            decision.reasons.append(f"Policy: no code changes for a {category} failure.")
        else:
            problems = check_edits(diagnosis.get("edits") or [], files)
            if problems:
                decision.action = "escalate"
                decision.reasons.extend(problems)
    elif proposed == "rerun":
        if category != "transient_upstream":
            decision.action = "escalate"
            decision.reasons.append(f"Policy: re-runs are only for transient upstream failures, not {category}.")
        elif run_attempt > 1:
            decision.action = "escalate"
            decision.reasons.append("Policy: this run was already re-run once.")
    return decision


class Executor(Protocol):
    """The only side effects Triage has."""

    def open_issue(self, title: str, body: str, labels: list[str]) -> dict[str, Any]: ...
    def open_draft_pr(
        self, run_id: int, head_sha: str, files: dict[str, str], title: str, body: str
    ) -> dict[str, Any]: ...
    def rerun(self, run_id: int) -> dict[str, Any]: ...


def branch_for(run_id: int) -> str:
    branch = f"{BRANCH_PREFIX}{run_id}"
    if not re.fullmatch(r"triage/\d+", branch):
        raise ActionRefused(f"Refusing branch name {branch}.")
    return branch


class LocalExecutor:
    """Actions against a sandbox workspace: branches in its git repo, issues as files."""

    def __init__(self, ws, outbox: Path):
        self.ws = ws
        self.outbox = Path(outbox)
        self.reruns: set[int] = set()

    def open_issue(self, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        folder = self.outbox / "issues"
        folder.mkdir(parents=True, exist_ok=True)
        number = len(list(folder.glob("*.md"))) + 1
        (folder / f"{number}.md").write_text(f"# {title}\n\nLabels: {', '.join(labels)}\n\n{body}\n", encoding="utf-8")
        return {"number": number, "url": str(folder / f"{number}.md")}

    def open_draft_pr(self, run_id: int, head_sha: str, files: dict[str, str], title: str, body: str) -> dict:
        branch = branch_for(run_id)
        for path in files:
            if not is_editable(path):
                raise ActionRefused(f"{path} is outside the allowlist.")
        original = self.ws.git("rev-parse", "--abbrev-ref", "HEAD")
        self.ws.git("checkout", "-q", "-B", branch, head_sha)
        try:
            for path, text in files.items():
                (self.ws.repo / path).write_text(text, encoding="utf-8")
            sha = self.ws.commit_all(title)
        finally:
            self.ws.git("checkout", "-q", original)
        folder = self.outbox / "pulls"
        folder.mkdir(parents=True, exist_ok=True)
        number = len(list(folder.glob("*.json"))) + 1
        record = {"number": number, "branch": branch, "sha": sha, "draft": True, "title": title, "body": body}
        (folder / f"{number}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return {"number": number, "branch": branch, "sha": sha, "url": str(folder / f"{number}.json")}

    def rerun(self, run_id: int) -> dict[str, Any]:
        from triage.sandbox.pipeline import run_pipeline

        if run_id in self.reruns:
            raise ActionRefused(f"Run {run_id} was already re-run once.")
        self.reruns.add(run_id)
        summary = run_pipeline(self.ws, rerun_of=run_id)
        return {"run_id": run_id, "attempt": summary["run_attempt"], "conclusion": summary["conclusion"]}
