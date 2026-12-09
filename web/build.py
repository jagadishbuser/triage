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
    }
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"{len(items)} incidents -> {out}")
    return payload


def _evals(path: Path) -> dict | None:
    if not path.exists():
        return None
    report = json.loads(path.read_text())
    return {"at": report["at"], "models": report["models"], **report["summary"]}


if __name__ == "__main__":
    build()
