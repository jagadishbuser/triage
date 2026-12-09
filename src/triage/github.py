"""GitHub: read a real Grainflow run as evidence, and act on it within policy.

Reads go through the REST API with a fine-grained token scoped to one repo.
Writes are limited to the three calls in actions.Executor: an issue, a draft
pull request from a `triage/<run-id>` branch, and one re-run of failed jobs.
The client has no method that merges, deletes or pushes to an existing branch.
"""

from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from datetime import datetime
from typing import Any

import httpx

from triage import actions
from triage.stores import StoreError

API = "https://api.github.com"
LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) ?(.*)$")
# Artifacts the Grainflow workflow uploads for Triage (see docs/grainflow-integration.md).
DBT_ARTIFACT = "dbt-run-results"
REPORT_ARTIFACT = "pipeline-report"


class GitHub:
    def __init__(self, repo: str, token: str = "", client: httpx.Client | None = None):
        self.repo = repo
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.http = client or httpx.Client(base_url=API, headers=headers, timeout=30, follow_redirects=True)
        if client is not None:
            self.http.headers.update(headers)

    def get(self, path: str, **params: Any) -> Any:
        response = self.http.get(path.format(repo=self.repo), params=params or None)
        if response.status_code == 404:
            raise StoreError(f"GitHub has no {path.format(repo=self.repo)}.")
        response.raise_for_status()
        return response.json()

    def get_raw(self, path: str, accept: str | None = None) -> bytes:
        headers = {"Accept": accept} if accept else None
        response = self.http.get(path.format(repo=self.repo), headers=headers)
        if response.status_code in (404, 410):
            raise StoreError(f"GitHub has no {path.format(repo=self.repo)} (logs and artifacts expire).")
        response.raise_for_status()
        return response.content

    def send(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        response = self.http.request(method, path.format(repo=self.repo), json=body)
        response.raise_for_status()
        return response.json() if response.content else {}


class GitHubStore:
    """Evidence from GitHub Actions for a repo's workflow runs."""

    name = "github"

    def __init__(self, gh: GitHub, runbook_url: str = ""):
        self.gh = gh
        self.runbook_url = runbook_url
        self._runs: dict[int, dict[str, Any]] = {}
        self._jobs: dict[int, list[dict[str, Any]]] = {}

    def _raw_run(self, run_id: int) -> dict[str, Any]:
        if run_id not in self._runs:
            self._runs[run_id] = self.gh.get(f"/repos/{{repo}}/actions/runs/{run_id}")
        return self._runs[run_id]

    def _raw_jobs(self, run_id: int) -> list[dict[str, Any]]:
        if run_id not in self._jobs:
            self._jobs[run_id] = self.gh.get(f"/repos/{{repo}}/actions/runs/{run_id}/jobs", filter="latest")["jobs"]
        return self._jobs[run_id]

    def run(self, run_id: int) -> dict[str, Any]:
        raw = self._raw_run(run_id)
        jobs = [
            {
                "name": job["name"],
                "id": job["id"],
                "conclusion": job["conclusion"],
                "steps": [
                    {
                        "number": s["number"],
                        "name": s["name"],
                        "conclusion": s["conclusion"],
                        "started_at": s.get("started_at"),
                        "completed_at": s.get("completed_at"),
                    }
                    for s in job.get("steps", [])
                ],
            }
            for job in self._raw_jobs(run_id)
        ]
        return {
            "run_id": raw["id"],
            "run_attempt": raw.get("run_attempt", 1),
            "workflow": raw.get("name") or raw.get("path", ""),
            "workflow_id": raw.get("workflow_id"),
            "event": raw.get("event"),
            "inputs": {},
            "branch": raw.get("head_branch"),
            "head_sha": raw["head_sha"],
            "head_commit_message": ((raw.get("head_commit") or {}).get("message") or "").split("\n")[0],
            "conclusion": raw.get("conclusion"),
            "started_at": raw.get("run_started_at") or raw.get("created_at"),
            "completed_at": raw.get("updated_at"),
            "jobs": jobs,
            "stale_outputs": [],
            "html_url": raw.get("html_url"),
        }

    def history(self, run_id: int) -> list[dict[str, Any]]:
        raw = self._raw_run(run_id)
        listed = self.gh.get(
            f"/repos/{{repo}}/actions/workflows/{raw['workflow_id']}/runs",
            branch=raw.get("head_branch"),
            status="completed",
            per_page=30,
        )["workflow_runs"]
        before = [r for r in listed if r["id"] != run_id and r["created_at"] <= raw["created_at"]]
        before.sort(key=lambda r: r["created_at"], reverse=True)
        return [
            {
                "run_id": r["id"],
                "run_attempt": r.get("run_attempt", 1),
                "branch": r.get("head_branch"),
                "head_sha": r["head_sha"],
                "conclusion": r.get("conclusion"),
                "completed_at": r.get("updated_at"),
            }
            for r in before
        ]

    def step_log(self, run_id: int, job: str, step_number: int) -> str:
        """The job log, cut to the lines whose timestamps fall inside the step."""
        found = next((j for j in self._raw_jobs(run_id) if j["name"] == job), None)
        if found is None:
            raise StoreError(f"Run {run_id} has no job {job!r}.")
        step = next((s for s in found.get("steps", []) if s["number"] == step_number), None)
        if step is None or not step.get("started_at"):
            raise StoreError(f"Step {step_number} of {job} did not run.")
        text = self.gh.get_raw(f"/repos/{{repo}}/actions/jobs/{found['id']}/logs").decode("utf-8", "replace")
        start, end = _parse_time(step["started_at"]), _parse_time(step.get("completed_at") or step["started_at"])
        kept = []
        for line in text.splitlines():
            match = LOG_LINE.match(line)
            if not match:
                continue
            moment = _parse_time(match.group(1))
            # Step times are whole seconds; keep the second on either side.
            if start.timestamp() - 1 <= moment.timestamp() <= end.timestamp() + 1:
                kept.append(line)
        return "\n".join(kept) or text[-20000:]

    def _artifact(self, run_id: int, name: str) -> dict[str, bytes] | None:
        listed = self.gh.get(f"/repos/{{repo}}/actions/runs/{run_id}/artifacts")["artifacts"]
        artifact = next((a for a in listed if a["name"] == name and not a.get("expired")), None)
        if artifact is None:
            return None
        data = self.gh.get_raw(f"/repos/{{repo}}/actions/artifacts/{artifact['id']}/zip")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return {n: archive.read(n) for n in archive.namelist()}

    def dbt_results(self, run_id: int) -> dict[str, Any] | None:
        files = self._artifact(run_id, DBT_ARTIFACT)
        if not files or "run_results.json" not in files:
            return None
        failures = json.loads(files["failures.json"]) if "failures.json" in files else []
        return {"results": json.loads(files["run_results.json"])["results"], "failures": failures}

    def _report(self, run_id: int, name: str) -> Any:
        files = self._artifact(run_id, REPORT_ARTIFACT)
        return json.loads(files[name]) if files and name in files else None

    def contract_reports(self, run_id: int) -> dict[str, Any] | None:
        return self._report(run_id, "contracts.json")

    def table_history(self, run_id: int) -> dict[str, list[dict[str, Any]]] | None:
        return self._report(run_id, "history.json")

    def freshness(self, run_id: int) -> list[dict[str, Any]] | None:
        return self._report(run_id, "freshness.json")

    def diff(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        compared = self.gh.get(f"/repos/{{repo}}/compare/{base_sha}...{head_sha}")
        return {
            "commits": [
                {"sha": c["sha"][:7], "message": c["commit"]["message"].split("\n")[0]}
                for c in compared.get("commits", [])
            ],
            "files": [
                {"path": f["filename"], "status": f["status"][0].upper(), "patch": f.get("patch", "")}
                for f in compared.get("files", [])
            ],
        }

    def read_file(self, sha: str, path: str) -> str:
        raw = self.gh.get_raw(f"/repos/{{repo}}/contents/{path}?ref={sha}", accept="application/vnd.github.raw")
        return raw.decode("utf-8", "replace")

    def link(self, kind: str, **where: Any) -> str:
        site = f"https://github.com/{self.gh.repo}"
        if kind == "run" or kind in ("dbt", "contracts", "freshness"):
            return f"{site}/actions/runs/{where.get('run_id', '')}"
        if kind == "log":
            run_id = where["run_id"]
            number = str(where["step"]).split("_")[0]
            job = next((j for j in self._raw_jobs(run_id) if j.get("conclusion") == "failure"), None)
            return (
                f"{site}/actions/runs/{run_id}/job/{job['id']}#step:{number}:1"
                if job
                else f"{site}/actions/runs/{run_id}"
            )
        if kind == "file":
            return f"{site}/blob/{where['sha']}/{where['path']}"
        if kind == "diff":
            return f"{site}/compare/{where['base'][:12]}...{where['head'][:12]}"
        if kind == "runbook" and self.runbook_url:
            return f"{self.runbook_url}/{where.get('path', '')}"
        return site


class GitHubExecutor:
    """Issues, draft pull requests and one re-run, on one repo."""

    def __init__(self, gh: GitHub, base_branch: str = "main"):
        self.gh = gh
        self.base_branch = base_branch
        self.reruns: set[int] = set()

    def open_issue(self, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        issue = self.gh.send("POST", "/repos/{repo}/issues", {"title": title, "body": body, "labels": labels})
        return {"number": issue["number"], "url": issue["html_url"]}

    def open_draft_pr(self, run_id: int, head_sha: str, files: dict[str, str], title: str, body: str) -> dict:
        branch = actions.branch_for(run_id)
        if branch == self.base_branch:
            raise actions.ActionRefused("A fix branch can't be the base branch.")
        for path in files:
            if not actions.is_editable(path):
                raise actions.ActionRefused(f"{path} is outside the allowlist.")
        # A new branch only: if triage/<run-id> exists, the API answers 422 and we stop.
        self.gh.send("POST", "/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": head_sha})
        for path, text in files.items():
            current = self.gh.get(f"/repos/{{repo}}/contents/{path}", ref=branch)
            self.gh.send(
                "PUT",
                f"/repos/{{repo}}/contents/{path}",
                {
                    "message": f"{title} ({path})",
                    "content": base64.b64encode(text.encode()).decode(),
                    "sha": current["sha"],
                    "branch": branch,
                },
            )
        pull = self.gh.send(
            "POST",
            "/repos/{repo}/pulls",
            {"title": title, "head": branch, "base": self.base_branch, "body": body, "draft": True},
        )
        return {"number": pull["number"], "branch": branch, "url": pull["html_url"]}

    def rerun(self, run_id: int) -> dict[str, Any]:
        run = self.gh.get(f"/repos/{{repo}}/actions/runs/{run_id}")
        if run.get("run_attempt", 1) > 1 or run_id in self.reruns:
            raise actions.ActionRefused(f"Run {run_id} was already re-run.")
        self.reruns.add(run_id)
        self.gh.send("POST", f"/repos/{{repo}}/actions/runs/{run_id}/rerun-failed-jobs")
        return {"run_id": run_id, "attempt": run.get("run_attempt", 1) + 1, "conclusion": "requested"}


class SplitExecutor:
    """Issues on GitHub, code actions in a sandbox: what the chaos drill uses."""

    def __init__(self, issues: GitHubExecutor, sandbox: actions.LocalExecutor):
        self.issues = issues
        self.sandbox = sandbox

    def open_issue(self, title: str, body: str, labels: list[str]) -> dict[str, Any]:
        return self.issues.open_issue(title, body, labels)

    def open_draft_pr(self, run_id: int, head_sha: str, files: dict[str, str], title: str, body: str) -> dict:
        return self.sandbox.open_draft_pr(run_id, head_sha, files, title, body)

    def rerun(self, run_id: int) -> dict[str, Any]:
        return self.sandbox.rerun(run_id)


def _parse_time(value: str) -> datetime:
    value = value.replace("Z", "+00:00")
    if "." in value:
        head, _, rest = value.partition(".")
        digits = "".join(ch for ch in rest if ch.isdigit())[:6]
        zone = rest[len("".join(ch for ch in rest if ch.isdigit())) :]
        value = f"{head}.{digits}{zone}"
    return datetime.fromisoformat(value)
