"""The evidence tools. Read-only by construction: nothing here writes anywhere.

Each tool returns a dict that carries an `evidence_id`. The diagnosis must cite
those ids, so every claim in an incident report points at a tool result a
human can open. Results are redacted before they are returned, and a toolbox
refuses calls past its per-incident limit.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from triage.evidence import Ledger
from triage.redact import redact
from triage.stores import RunStore, StoreError


class ToolLimitReached(RuntimeError):
    pass


class ToolRejected(ValueError):
    """The request can't be served. The message is written for the agent."""


ERROR_LINE = re.compile(
    r"(?i)(##\[error\]|\berror\b|exception|traceback|\bfail(ed|ure)?\b|unauthori[sz]ed|forbidden|denied|"
    r"\b(4\d\d|5\d\d)\b [A-Z]|out ?of ?memory|timed? ?out|refused|violation|not found)"
)
NOT_AN_ERROR = re.compile(r"(?i)(\bPASS\b|ERROR=0|0 failed|failures: 0|Completed successfully)")
STACK_LINE = re.compile(r"^(\s+at |\s+File \"|Traceback|\w+(\.\w+)+(Error|Exception)\b)")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z ")
# Files the agent may never read, let alone change.
SECRET_PATH = re.compile(r"(?i)(^|/)(\.env[^/]*|.*\.(pem|key|p12|pfx)|.*secret.*|.*credential.*|id_rsa.*)$")

MAX_TAIL_LINES = 40
MAX_PATCH_CHARS = 4000
MAX_FILE_CHARS = 9000


class Toolbox:
    def __init__(self, store: RunStore, run_id: int, runbook_dir: Path, max_calls: int = 15):
        self.store = store
        self.run_id = run_id
        self.runbook_dir = Path(runbook_dir)
        self.max_calls = max_calls
        self.calls = 0
        self.ledger = Ledger()

    # -- plumbing ------------------------------------------------------------

    def _record(self, tool: str, arguments: dict[str, Any], title: str, link: str, data: dict[str, Any]) -> dict:
        evidence = self.ledger.add(tool, arguments, title, link, redact(data))
        return evidence.as_result()

    def _count(self) -> None:
        if self.calls >= self.max_calls:
            raise ToolLimitReached(
                f"The tool-call limit for this incident ({self.max_calls}) is reached. "
                "Diagnose from the evidence you already have."
            )
        self.calls += 1

    def _run(self, run_id: int | None) -> tuple[int, dict[str, Any]]:
        run_id = int(run_id or self.run_id)
        try:
            return run_id, self.store.run(run_id)
        except StoreError as error:
            raise ToolRejected(str(error)) from None

    # -- tools -----------------------------------------------------------------

    def get_run_summary(self, run_id: int | None = None) -> dict[str, Any]:
        self._count()
        run_id, run = self._run(run_id)
        failed_job = next((j for j in run["jobs"] if j["conclusion"] == "failure"), None)
        failed_step = None
        if failed_job:
            failed_step = next((s for s in failed_job["steps"] if s["conclusion"] == "failure"), None)
        history = self.store.history(run_id)
        green = next((r for r in history if r["conclusion"] == "success" and r["branch"] == run["branch"]), None)
        recent = [
            {"run_id": r["run_id"], "attempt": r.get("run_attempt", 1), "conclusion": r["conclusion"]}
            for r in history[:5]
        ]
        data = {
            "run_id": run_id,
            "run_attempt": run.get("run_attempt", 1),
            "workflow": run["workflow"],
            "event": run["event"],
            "inputs": run.get("inputs", {}),
            "branch": run["branch"],
            "head_sha": run["head_sha"],
            "head_commit_message": run.get("head_commit_message", ""),
            "conclusion": run["conclusion"],
            "started_at": run["started_at"],
            "completed_at": run["completed_at"],
            "failed_job": failed_job["name"] if failed_job else None,
            "failed_step": ({"number": failed_step["number"], "name": failed_step["name"]} if failed_step else None),
            "steps": [
                {"number": s["number"], "name": s["name"], "conclusion": s["conclusion"]}
                for j in run["jobs"]
                for s in j["steps"]
            ],
            "last_green_run": (
                {
                    "run_id": green["run_id"],
                    "head_sha": green["head_sha"],
                    "completed_at": green["completed_at"],
                }
                if green
                else None
            ),
            "recent_runs": recent,
            "stale_outputs": run.get("stale_outputs", []),
        }
        title = f"Run {run_id} summary: {run['conclusion']}"
        if failed_step:
            title += f" at step {failed_step['number']} ({failed_step['name']})"
        return self._record("get_run_summary", {"run_id": run_id}, title, self.store.link("run", run_id=run_id), data)

    def get_step_logs(self, step: str, run_id: int | None = None) -> dict[str, Any]:
        self._count()
        run_id, run = self._run(run_id)
        job, chosen = self._find_step(run, step)
        try:
            raw = self.store.step_log(run_id, job["name"], chosen["number"])
        except StoreError as error:
            raise ToolRejected(str(error)) from None
        lines = [TIMESTAMP.sub("", line) for line in raw.splitlines()]
        stamps = [m.group(0).strip() for m in map(TIMESTAMP.match, raw.splitlines()) if m]
        errors = [ln.strip() for ln in lines if ERROR_LINE.search(ln) and not NOT_AN_ERROR.search(ln)]
        stack = [ln.rstrip() for ln in lines if STACK_LINE.match(ln)]
        data = {
            "run_id": run_id,
            "job": job["name"],
            "step": {"number": chosen["number"], "name": chosen["name"], "conclusion": chosen["conclusion"]},
            "first_line_at": stamps[0] if stamps else None,
            "last_line_at": stamps[-1] if stamps else None,
            "lines_total": len(lines),
            "error_lines": _dedupe(errors)[:25],
            "stack_trace": stack[:20],
            "tail": [ln for ln in lines if ln.strip()][-MAX_TAIL_LINES:],
        }
        title = f"Run {run_id} step {chosen['number']} ({chosen['name']}) log"
        link = self.store.link("log", run_id=run_id, step=f"{chosen['number']}_{chosen.get('slug', '')}")
        return self._record("get_step_logs", {"run_id": run_id, "step": step}, title, link, data)

    def get_dbt_results(self, run_id: int | None = None) -> dict[str, Any]:
        self._count()
        run_id, _ = self._run(run_id)
        results = self.store.dbt_results(run_id)
        if results is None:
            data = {"run_id": run_id, "available": False, "note": "This run did not reach dbt."}
            return self._record("get_dbt_results", {"run_id": run_id}, f"Run {run_id}: no dbt results", "", data)
        counts: dict[str, int] = {}
        for r in results["results"]:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        samples = {f["test"]: f for f in results.get("failures", [])}
        problems = []
        for r in results["results"]:
            if r["status"] not in ("error", "fail"):
                continue
            entry = {
                "node": r["unique_id"],
                "status": r["status"],
                "message": (r.get("message") or "")[:600],
                "failures": r.get("failures"),
            }
            sample = samples.get(r["unique_id"])
            if sample:
                entry["failing_rows"] = sample.get("rows", [])[:5]
                if sample.get("source_rows"):
                    entry["source_rows_for_first_failing_key"] = sample["source_rows"][:6]
                if sample.get("model"):
                    entry["model"] = sample["model"]
            problems.append(entry)
        skipped = [r["unique_id"] for r in results["results"] if r["status"] == "skipped"]
        data = {
            "run_id": run_id,
            "available": True,
            "counts": counts,
            "failed": problems,
            "skipped": skipped[:20],
        }
        title = f"Run {run_id} dbt results: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
        return self._record("get_dbt_results", {"run_id": run_id}, title, self.store.link("dbt", run_id=run_id), data)

    def get_contract_violations(self, dataset: str) -> dict[str, Any]:
        self._count()
        reports = self.store.contract_reports(self.run_id)
        if reports is None:
            data = {
                "dataset": dataset,
                "available": False,
                "note": "This run did not reach contract validation.",
            }
            return self._record(
                "get_contract_violations", {"dataset": dataset}, f"No contract report for {dataset}", "", data
            )
        report = _pick(reports, dataset)
        if report is None:
            raise ToolRejected(f"No dataset {dataset!r}. Datasets: {', '.join(sorted(reports))}.")
        trend = []
        for past in self.store.history(self.run_id)[:4]:
            earlier = self.store.contract_reports(past["run_id"]) or {}
            if report["dataset"] in earlier:
                trend.append(
                    {
                        "run_id": past["run_id"],
                        "rejected": earlier[report["dataset"]]["rejected"],
                        "reject_pct": earlier[report["dataset"]]["reject_pct"],
                    }
                )
        data = {**report, "previous_runs": trend}
        title = (
            f"Contract report {report['dataset']}: {report['rejected']}/{report['received']} rejected "
            f"({report['reject_pct']}%)"
        )
        return self._record(
            "get_contract_violations",
            {"dataset": dataset},
            title,
            self.store.link("contracts", run_id=self.run_id),
            data,
        )

    def get_iceberg_history(self, table: str) -> dict[str, Any]:
        self._count()
        history = self.store.table_history(self.run_id)
        if history is None:
            raise ToolRejected("No table history is available for this run.")
        name = _match_table(history, table)
        if name is None:
            raise ToolRejected(f"No table {table!r}. Tables: {', '.join(sorted(history))}.")
        snapshots = history[name][-6:]
        shaped = []
        previous_schema = None
        for snap in snapshots:
            schema = [f"{c['name']} {c['type']}" for c in snap["schema"]]
            entry = {k: snap[k] for k in ("snapshot_id", "committed_at", "run_id", "operation")}
            entry |= {"added_records": snap["added_records"], "total_records": snap["total_records"]}
            if previous_schema is None:
                entry["schema"] = schema
            elif schema != previous_schema:
                entry["schema_diff"] = {
                    "added": [c for c in schema if c not in previous_schema],
                    "removed": [c for c in previous_schema if c not in schema],
                }
            previous_schema = schema
            shaped.append(entry)
        updated_this_run = bool(snapshots) and snapshots[-1]["run_id"] == self.run_id
        data = {
            "table": name,
            "snapshots": shaped,
            "updated_by_this_run": updated_this_run,
            "last_commit_at": snapshots[-1]["committed_at"] if snapshots else None,
        }
        title = f"Snapshot history of {name} ({len(shaped)} most recent)"
        return self._record(
            "get_iceberg_history", {"table": table}, title, self.store.link("history", table=name), data
        )

    def get_source_freshness(self, source: str = "all") -> dict[str, Any]:
        self._count()
        report = self.store.freshness(self.run_id)
        checked_in = self.run_id
        if report is None:
            # The run failed before the freshness check; show the last run that made it.
            for past in self.store.history(self.run_id):
                report = self.store.freshness(past["run_id"])
                if report is not None:
                    checked_in = past["run_id"]
                    break
        if report is None:
            raise ToolRejected("No freshness check has run yet.")
        rows = report if source in ("", "all") else [r for r in report if source.lower() in (r["source"], r["dataset"])]
        if not rows:
            raise ToolRejected(f"No source {source!r}. Sources: {', '.join(r['source'] for r in report)}.")
        data = {"checked_in_run": checked_in, "this_run_checked": checked_in == self.run_id, "sources": rows}
        breaches = [r["source"] for r in rows if r["status"] == "error"]
        title = f"Source freshness ({source}): " + (f"breached by {', '.join(breaches)}" if breaches else "no breach")
        return self._record(
            "get_source_freshness",
            {"source": source},
            title,
            self.store.link("freshness", run_id=checked_in),
            data,
        )

    def diff_since_last_green(self) -> dict[str, Any]:
        self._count()
        _, run = self._run(None)
        green = next(
            (
                r
                for r in self.store.history(self.run_id)
                if r["conclusion"] == "success" and r["branch"] == run["branch"]
            ),
            None,
        )
        if green is None:
            raise ToolRejected("There is no earlier green run on this branch to compare with.")
        diff = self.store.diff(green["head_sha"], run["head_sha"])
        files = []
        for f in diff["files"]:
            patch = f["patch"]
            if len(patch) > MAX_PATCH_CHARS:
                patch = patch[:MAX_PATCH_CHARS] + "\n[patch cut short]"
            files.append({"path": f["path"], "status": f["status"], "patch": patch})
        data = {
            "base_sha": green["head_sha"],
            "head_sha": run["head_sha"],
            "last_green_run": green["run_id"],
            "commits": diff["commits"],
            "files": files,
        }
        title = f"Diff since last green run {green['run_id']}: {len(diff['commits'])} commits, {len(files)} files"
        link = self.store.link("diff", base=green["head_sha"], head=run["head_sha"])
        return self._record("diff_since_last_green", {}, title, link, data)

    def search_runbook(self, query: str) -> dict[str, Any]:
        self._count()
        terms = {t for t in re.findall(r"[a-z0-9_]{3,}", query.lower())}
        scored = []
        for path in sorted(self.runbook_dir.glob("*.md")):
            for section in _sections(path.read_text()):
                words = re.findall(r"[a-z0-9_]{3,}", section.lower())
                score = sum(words.count(t) for t in terms)
                if score:
                    scored.append((score, path.name, section))
        scored.sort(key=lambda s: -s[0])
        matches = [{"file": name, "section": text[:1800], "score": score} for score, name, text in scored[:3]]
        data = {"query": query, "matches": matches}
        title = f"Runbook search {query!r}: {len(matches)} matches"
        link = self.store.link("runbook", path=matches[0]["file"] if matches else "")
        return self._record("search_runbook", {"query": query}, title, link, data)

    def read_file(self, path: str) -> dict[str, Any]:
        self._count()
        path = path.strip().lstrip("/").replace("\\", "/")
        if ".." in path.split("/") or SECRET_PATH.search(path):
            raise ToolRejected(f"{path} is off limits: it may hold secrets.")
        _, run = self._run(None)
        try:
            text = self.store.read_file(run["head_sha"], path)
        except StoreError as error:
            raise ToolRejected(f"Can't read {path} at {run['head_sha'][:7]}: {error}") from None
        cut = len(text) > MAX_FILE_CHARS
        data = {
            "path": path,
            "sha": run["head_sha"],
            "content": text[:MAX_FILE_CHARS] + ("\n[file cut short]" if cut else ""),
        }
        link = self.store.link("file", path=path, sha=run["head_sha"])
        return self._record("read_file", {"path": path}, f"{path} at {run['head_sha'][:7]}", link, data)

    # -- helpers ---------------------------------------------------------------

    def _find_step(self, run: dict[str, Any], step: str) -> tuple[dict, dict]:
        wanted = str(step).strip().lower()
        for job in run["jobs"]:
            for s in job["steps"]:
                names = {str(s["number"]), s["name"].lower(), str(s.get("slug", "")).lower()}
                if wanted in names:
                    return job, s
        for job in run["jobs"]:
            for s in job["steps"]:
                if wanted and wanted in s["name"].lower():
                    return job, s
        listing = "; ".join(f"{s['number']} {s['name']}" for j in run["jobs"] for s in j["steps"])
        raise ToolRejected(f"No step {step!r}. Steps: {listing}.")


def _dedupe(lines: list[str]) -> list[str]:
    seen = set()
    out = []
    for line in lines:
        if line not in seen:
            seen.add(line)
            out.append(line)
    return out


def _pick(reports: dict[str, Any], dataset: str) -> dict[str, Any] | None:
    wanted = dataset.strip().lower()
    for name, report in reports.items():
        if wanted in (name.lower(), str(report.get("source", "")).lower()):
            return report
    for name, report in reports.items():
        if wanted.replace("bronze.", "").rstrip("s") in name.lower():
            return report
    return None


def _match_table(history: dict[str, Any], table: str) -> str | None:
    wanted = table.strip().lower().removeprefix("lake.")
    if wanted in history:
        return wanted
    candidates = [t for t in history if t.split(".")[-1] == wanted.split(".")[-1]]
    return candidates[0] if len(candidates) == 1 else None


def _sections(text: str) -> list[str]:
    parts = re.split(r"(?m)^(?=## )", text)
    return [p.strip() for p in parts if p.strip().startswith("## ")]
