"""The GitHub backend against API responses recorded from a real Grainflow run.

Run 40004300871 is a real CI failure on Grainflow's main branch (2026-10-23):
the commit that limited the corn belt mart to Crop Progress states also added a
seed, and the lineage test still expected the old asset set. Author and email
fields were stripped from the recordings.
"""

import json
from pathlib import Path

import httpx
import pytest

from triage.actions import ActionRefused
from triage.github import GitHub, GitHubExecutor, GitHubStore
from triage.settings import REPO_ROOT
from triage.tools import Toolbox

FIXTURES = Path(__file__).parent / "fixtures" / "github"
RUN = 40004300871
JOB = 120588163123
REPO = "/repos/jagadishbuser/grainflow"


def recorded(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    routes = {
        f"{REPO}/actions/runs/{RUN}": "run_40004300871.json",
        f"{REPO}/actions/runs/{RUN}/jobs": "jobs_40004300871.json",
        f"{REPO}/actions/workflows/394354567/runs": "workflow_runs_394354567.json",
    }
    if path in routes:
        return httpx.Response(200, json=json.loads((FIXTURES / routes[path]).read_text()))
    if path == f"{REPO}/actions/jobs/{JOB}/logs":
        return httpx.Response(200, text=(FIXTURES / "job_120588163123.log").read_text(encoding="utf-8"))
    if path.startswith(f"{REPO}/compare/"):
        return httpx.Response(200, json=json.loads((FIXTURES / "compare.json").read_text()))
    if path == f"{REPO}/actions/runs/{RUN}/artifacts":
        return httpx.Response(200, json={"artifacts": []})
    return httpx.Response(404, json={"message": "Not Found"})


@pytest.fixture
def store():
    client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(recorded))
    return GitHubStore(GitHub("jagadishbuser/grainflow", client=client))


def test_tools_over_a_real_failed_run(store):
    box = Toolbox(store, RUN, REPO_ROOT / "runbook")
    summary = box.get_run_summary()
    assert summary["failed_job"] == "python"
    assert summary["failed_step"] == {"number": 9, "name": "Tests"}
    assert summary["last_green_run"]["run_id"] == 40003206879

    logs = box.get_step_logs("Tests")
    assert any("test_bronze_feeds_silver_feeds_gold" in line for line in logs["error_lines"])
    assert box.ledger.items[-1].link.endswith("#step:9:1")

    diff = box.diff_since_last_green()
    paths = {f["path"] for f in diff["files"]}
    assert "transform/models/marts/mart_corn_belt_weekly.sql" in paths
    assert diff["commits"][0]["message"].startswith("Limit the corn belt mart")

    dbt = box.get_dbt_results()
    assert dbt["available"] is False


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if request.method == "GET" and "/contents/" in request.url.path:
            return httpx.Response(200, json={"sha": "blob123"})
        if request.method == "GET" and "/actions/runs/" in request.url.path:
            return httpx.Response(200, json={"id": 1, "run_attempt": 1})
        if request.url.path.endswith("/pulls"):
            return httpx.Response(201, json={"number": 12, "html_url": "https://github.com/x/pull/12"})
        if request.url.path.endswith("/issues"):
            return httpx.Response(201, json={"number": 5, "html_url": "https://github.com/x/issues/5"})
        return httpx.Response(201, json={})


def executor(recorder):
    client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(recorder))
    return GitHubExecutor(GitHub("jagadishbuser/grainflow", client=client))


def test_draft_pr_only_on_a_new_triage_branch():
    recorder = Recorder()
    pr = executor(recorder).open_draft_pr(7003, "abc123", {"contracts/price_bar.yaml": "new"}, "triage: fix", "body")
    assert pr["branch"] == "triage/7003"
    methods = [(m, p) for m, p, _ in recorder.calls]
    assert methods[0] == ("POST", f"{REPO}/git/refs")
    assert recorder.calls[0][2] == {"ref": "refs/heads/triage/7003", "sha": "abc123"}
    put = next(c for c in recorder.calls if c[0] == "PUT")
    assert put[2]["branch"] == "triage/7003"
    pull = next(c for c in recorder.calls if c[1].endswith("/pulls"))
    assert pull[2]["draft"] is True and pull[2]["base"] == "main"
    # Nothing merges, deletes or force-updates.
    assert not any(m in ("DELETE", "PATCH") or "merge" in p for m, p, _ in recorder.calls)


def test_executor_refuses_paths_outside_the_allowlist_and_second_reruns():
    recorder = Recorder()
    gh = executor(recorder)
    with pytest.raises(ActionRefused):
        gh.open_draft_pr(7003, "abc", {".github/workflows/ci.yml": "x"}, "t", "b")
    assert recorder.calls == []
    gh.rerun(1)
    with pytest.raises(ActionRefused):
        gh.rerun(1)
    assert sum(p.endswith("rerun-failed-jobs") for _, p, _ in recorder.calls) == 1
