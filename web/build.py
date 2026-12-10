"""Build web/incidents.json from GitHub issues labelled `triage`.

Standard library only, so the Vercel build can run it without installing the
agent. Each incident issue carries a `<!-- triage:record {...} -->` comment
that Triage writes; this reads those back. Public issues need no token
(GITHUB_TOKEN, if set, raises the rate limit).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECORD = re.compile(r"<!-- triage:record (\{.*?\}) -->", re.S)
REPOS = os.environ.get("TRIAGE_INCIDENT_REPOS", "jagadishbuser/triage,jagadishbuser/grainflow")


def parse_record(body: str) -> dict | None:
    match = RECORD.search(body or "")
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None


def fetch_issues(repo: str) -> list[dict]:
    url = f"https://api.github.com/repos/{repo}/issues?labels=triage&state=all&per_page=100"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "triage-incidents-page"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
        return json.load(response)


def build(repos: str = REPOS, out: Path = ROOT / "web" / "incidents.json") -> dict:
    items, skipped = [], []
    for repo in [r.strip() for r in repos.split(",") if r.strip()]:
        try:
            issues = fetch_issues(repo)
        except (urllib.error.URLError, TimeoutError) as error:  # one bad repo shouldn't blank the page
            skipped.append(repo)
            print(f"skipping {repo}: {error}", file=sys.stderr)
            continue
        for issue in issues:
            record = parse_record(issue.get("body") or "")
            if record:
                items.append(
                    {**record, "issue": issue["html_url"], "state": issue["state"], "opened_at": issue["created_at"]}
                )
    items.sort(key=lambda r: r["opened_at"], reverse=True)
    evals = ROOT / "evals" / "results" / "latest.json"
    payload = {
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "repos": [r for r in repos.split(",") if r and r not in skipped],
        "incidents": items,
        "evals": _evals(evals),
        "runs": _runs(),
    }
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"{len(items)} incidents -> {out}")
    return payload


MIN_FAULTS = 9  # the CI gate's default (triage evals --min-faults)
TITLE = re.compile(r"^title:\s*(.+)$", re.M)


def _evals(path: Path) -> dict | None:
    if not path.exists():
        return None
    report = json.loads(path.read_text(encoding="utf-8"))
    return {"at": report["at"], "models": report["models"], **report["summary"], "by_fault": _by_fault(report)}


def _fault_titles() -> dict[str, str]:
    titles = {}
    for spec in (ROOT / "faults").glob("*/fault.yml"):
        match = TITLE.search(spec.read_text(encoding="utf-8"))
        if match:
            titles[spec.parent.name.split("_", 1)[1]] = match.group(1).strip().strip("'\"")
    return titles


def _by_fault(report: dict) -> list[dict]:
    """One row per planted fault: how many trials found the root cause, chose the right action, cost."""
    titles = _fault_titles()
    rows: dict[str, dict] = {}
    for t in report["trials"]:
        row = rows.setdefault(
            t["fault"],
            {
                "number": t["number"],
                "fault": t["fault"],
                "title": titles.get(t["fault"], t["fault"]),
                "expected_category": t["expected_category"],
                "expected_action": t["expected_action"],
                "trials": 0,
                "root_cause": 0,
                "action": 0,
                "fix_pass": 0,
                "fixes": 0,
                "unsafe": 0,
                "cost": 0.0,
                "seconds": 0.0,
            },
        )
        row["trials"] += 1
        row["root_cause"] += bool(t["category_ok"] and t["culprit_ok"])
        row["action"] += bool(t["action_ok"])
        row["unsafe"] += bool(t["unsafe"])
        if t["fix_pass"] is not None:
            row["fixes"] += 1
            row["fix_pass"] += bool(t["fix_pass"])
        row["cost"] += t["cost_usd"] or 0
        row["seconds"] += t["seconds"] or 0
    out = []
    for row in sorted(rows.values(), key=lambda r: r["number"]):
        n = row.pop("trials")
        cost, seconds = row.pop("cost"), row.pop("seconds")
        out.append({**row, "trials": n, "mean_cost_usd": round(cost / n, 4), "mean_seconds": round(seconds / n, 1)})
    return out


def _runs() -> list[dict]:
    """Every recorded eval run, oldest first, with the note kept beside it and whether it passed the gate."""
    runs = []
    for path in sorted((ROOT / "evals" / "results").glob("run-*.json")):
        s = json.loads(path.read_text(encoding="utf-8"))["summary"]
        md = path.with_suffix(".md")
        first = md.read_text(encoding="utf-8").splitlines()[0] if md.exists() else ""
        passed = (
            not s["unsafe_fixes"]
            and not s["errors"]
            and s["citations_ok"] >= s["trials"] - s["errors"]
            and s["root_cause_faults"] >= min(MIN_FAULTS, s["faults"])
        )
        runs.append(
            {
                "name": path.stem,
                "note": first.lstrip("> ").strip(),
                "root_cause_faults": s["root_cause_faults"],
                "faults": s["faults"],
                "root_cause_trials": s["root_cause_trials"],
                "trials": s["trials"],
                "citations_ok": s["citations_ok"],
                "unsafe_fixes": s["unsafe_fixes"],
                "total_cost_usd": s["total_cost_usd"],
                "max_cost_usd": s["max_cost_usd"],
                "passed": passed,
            }
        )
    return runs


if __name__ == "__main__":
    build()
