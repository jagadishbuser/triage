"""Where run evidence comes from.

Two stores answer the same questions:

- `LocalStore` reads a sandbox workspace (runs/, lake/, the git repo): what the
  fault library and the evals use.
- `GitHubStore` (github.py) reads a real Grainflow run through the GitHub REST
  API: run and job metadata, job logs, uploaded artifacts and the compare API.

The tools in tools.py only talk to this interface.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Protocol


class StoreError(RuntimeError):
    """The evidence asked for does not exist. The message is written for the agent."""


class RunStore(Protocol):
    name: str

    def run(self, run_id: int) -> dict[str, Any]: ...
    def history(self, run_id: int) -> list[dict[str, Any]]: ...
    def step_log(self, run_id: int, job: str, step_number: int) -> str: ...
    def dbt_results(self, run_id: int) -> dict[str, Any] | None: ...
    def contract_reports(self, run_id: int) -> dict[str, Any] | None: ...
    def table_history(self, run_id: int) -> dict[str, list[dict[str, Any]]] | None: ...
    def freshness(self, run_id: int) -> list[dict[str, Any]] | None: ...
    def diff(self, base_sha: str, head_sha: str) -> dict[str, Any]: ...
    def read_file(self, sha: str, path: str) -> str: ...
    def link(self, kind: str, **where: Any) -> str: ...


class LocalStore:
    """A sandbox workspace (see sandbox/pipeline.py for the layout)."""

    name = "sandbox"

    def __init__(self, root: Path):
        self.root = Path(root)

    # -- runs --------------------------------------------------------------

    def _attempt_dir(self, run_id: int) -> Path:
        folder = self.root / "runs" / str(run_id)
        attempts = sorted(folder.glob("attempt-*"), key=lambda p: int(p.name.split("-")[1]))
        if not attempts:
            raise StoreError(f"There is no run {run_id}.")
        return attempts[-1]

    def run(self, run_id: int) -> dict[str, Any]:
        return json.loads((self._attempt_dir(run_id) / "summary.json").read_text())

    def history(self, run_id: int) -> list[dict[str, Any]]:
        """Earlier completed runs, newest first (latest attempt of each)."""
        path = self.root / "runs" / "index.json"
        index = json.loads(path.read_text()) if path.exists() else []
        latest: dict[int, dict[str, Any]] = {}
        for entry in index:
            if entry["run_id"] < run_id:
                latest[entry["run_id"]] = entry
        return sorted(latest.values(), key=lambda r: r["run_id"], reverse=True)

    def step_log(self, run_id: int, job: str, step_number: int) -> str:
        matches = list((self._attempt_dir(run_id) / "logs").glob(f"{step_number}_*.log"))
        if not matches:
            raise StoreError(f"Run {run_id} has no log for step {step_number}; the step may have been skipped.")
        return matches[0].read_text()

    def _json(self, run_id: int, relative: str) -> Any:
        path = self._attempt_dir(run_id) / relative
        return json.loads(path.read_text()) if path.exists() else None

    def dbt_results(self, run_id: int) -> dict[str, Any] | None:
        results = self._json(run_id, "dbt/run_results.json")
        if results is None:
            return None
        return {"results": results["results"], "failures": self._json(run_id, "dbt/failures.json") or []}

    def contract_reports(self, run_id: int) -> dict[str, Any] | None:
        return self._json(run_id, "contracts.json")

    def table_history(self, run_id: int) -> dict[str, list[dict[str, Any]]] | None:
        path = self.root / "lake" / "history.json"
        if not path.exists():
            return None
        history = json.loads(path.read_text())
        # Only snapshots committed up to this run, as the lake looked when it failed.
        return {t: [s for s in snaps if s["run_id"] <= run_id] for t, snaps in history.items()}

    def freshness(self, run_id: int) -> list[dict[str, Any]] | None:
        return self._json(run_id, "freshness.json")

    # -- code --------------------------------------------------------------

    def _git(self, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=self.root / "repo", capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise StoreError(result.stderr.strip().splitlines()[0] if result.stderr.strip() else "git failed")
        return result.stdout

    def diff(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        commits = [
            dict(zip(("sha", "message"), line.split("\t", 1), strict=True))
            for line in self._git("log", "--format=%h\t%s", f"{base_sha}..{head_sha}").splitlines()
        ]
        files = []
        for line in self._git("diff", "--name-status", base_sha, head_sha).splitlines():
            status, path = line.split("\t", 1)
            patch = self._git("diff", base_sha, head_sha, "--", path)
            files.append({"path": path, "status": status, "patch": patch})
        return {"commits": commits, "files": files}

    def read_file(self, sha: str, path: str) -> str:
        return self._git("show", f"{sha}:{path}")

    def link(self, kind: str, **where: Any) -> str:
        if kind == "log":
            return f"runs/{where['run_id']}/logs/{where['step']}"
        if kind == "file":
            return f"repo/{where['path']}@{where['sha'][:7]}"
        if kind == "diff":
            return f"repo {where['base'][:7]}..{where['head'][:7]}"
        if kind == "runbook":
            return f"runbook/{where['path']}"
        return f"runs/{where.get('run_id', '')} {kind}"
