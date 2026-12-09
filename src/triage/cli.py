"""Command line: investigate a real run, plant faults, run evals and drills, build the page."""

from __future__ import annotations

import asyncio
import os
import random
import sys
from datetime import UTC, datetime
from pathlib import Path

import typer

from triage.settings import REPO_ROOT, get_settings

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Diagnose failed Grainflow pipeline runs.")


@app.callback()
def _quiet() -> None:
    # The MCP server and the HTTP clients log every request at INFO; the CLI prints its own summary.
    import logging

    for name in ("mcp", "httpx", "anthropic"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _llm():
    # A key in the repo's .env (gitignored) works without exporting it in the shell.
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env", override=False)
    if not os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        typer.echo("ANTHROPIC_API_KEY is not set. Triage needs it to diagnose.", err=True)
        raise typer.Exit(2)
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic(max_retries=3)
    if os.environ.get("LANGSMITH_TRACING", "").lower() in ("1", "true") and os.environ.get("LANGSMITH_API_KEY"):
        from langsmith.wrappers import wrap_anthropic

        client = wrap_anthropic(client)
    return client


def _models() -> str:
    s = get_settings()
    return f"{s.gather_model} (gather) + {s.diagnose_model} (diagnose)"


class PrintExecutor:
    """--dry-run: say what would happen, change nothing."""

    def open_issue(self, title, body, labels):
        typer.echo(f"\n=== issue (dry run) [{', '.join(labels)}]\n{title}\n\n{body}\n")
        return {"number": 0, "url": "dry-run"}

    def open_draft_pr(self, run_id, head_sha, files, title, body):
        typer.echo(f"\n=== draft PR (dry run) triage/{run_id}: {title}\nfiles: {', '.join(files)}\n")
        return {"number": 0, "branch": f"triage/{run_id}", "url": "dry-run"}

    def rerun(self, run_id):
        typer.echo(f"\n=== re-run (dry run) of run {run_id}\n")
        return {"run_id": run_id, "attempt": 2, "conclusion": "requested"}


@app.command()
def investigate(
    run_id: int = typer.Option(..., help="The failed workflow run id."),
    repo: str = typer.Option("", help="owner/name; defaults to TRIAGE_GITHUB_REPO."),
    dry_run: bool = typer.Option(False, help="Print the issue and actions instead of making them."),
) -> None:
    """Diagnose a real failed GitHub Actions run and act on it."""
    from triage.github import GitHub, GitHubExecutor, GitHubStore
    from triage.runner import handle_failure

    settings = get_settings()
    repo = repo or settings.github_repo
    token = settings.github_token or os.environ.get("GITHUB_TOKEN", "")
    gh = GitHub(repo, token)
    run = gh.get(f"/repos/{{repo}}/actions/runs/{run_id}")
    if run.get("conclusion") != "failure":
        typer.echo(f"Run {run_id} concluded {run.get('conclusion')}; nothing to triage.")
        return
    executor = PrintExecutor() if dry_run else GitHubExecutor(gh, base_branch=run.get("head_branch") or "main")
    store = GitHubStore(gh, runbook_url="https://github.com/jagadishbuser/triage/blob/main/runbook")
    incident = asyncio.run(handle_failure(store, run_id, executor, _llm(), settings, repo=repo))
    _print_incident(incident)


def _print_incident(incident) -> None:
    d = incident.diagnosis
    typer.echo(
        f"run {incident.run_id}: {d['category']} / {d['culprit']['name']} -> {incident.decision.action} "
        f"(proposed {incident.decision.proposed}); ${incident.cost_usd:.4f}, "
        f"{len(incident.tool_calls)} tool calls, {incident.seconds:.0f}s; issue {incident.issue}"
    )
    if incident.stop_reason:
        typer.echo(f"stopped early: {incident.stop_reason}")


@app.command()
def inject(
    fault: str = typer.Option("", help="Fault name or number."),
    workdir: Path = typer.Option(REPO_ROOT / ".triage" / "inject", help="Where to build the sandbox."),
    triage: bool = typer.Option(True, help="Run Triage on the failure."),
    list_: bool = typer.Option(False, "--list", help="List the faults."),
) -> None:
    """Plant a fault in a sandbox, make the pipeline fail, then let Triage handle it."""
    from triage.actions import LocalExecutor
    from triage.evals import grade
    from triage.faults import get_fault, list_faults
    from triage.faults import inject as plant
    from triage.runner import handle_failure
    from triage.stores import LocalStore

    if list_ or not fault:
        for f in list_faults():
            typer.echo(f"{f.number:2}  {f.name:24} {f.answer['action']:9} {f.title}")
        return
    chosen = get_fault(fault)
    scenario = plant(chosen, workdir / chosen.name)
    step = next(s for s in scenario.summary["jobs"][0]["steps"] if s["conclusion"] == "failure")
    typer.echo(f"Planted {chosen.name}: run {scenario.run_id} failed at step {step['number']} ({step['name']}).")
    typer.echo(f"Workspace: {scenario.ws.root}")
    if not triage:
        return
    executor = LocalExecutor(scenario.ws, scenario.ws.root / "outbox")
    incident = asyncio.run(
        handle_failure(
            LocalStore(scenario.ws.root),
            scenario.run_id,
            executor,
            _llm(),
            get_settings(),
            repo="sandbox",
            planted=True,
            fault=chosen.name,
            grader=lambda inc: (g := grade(inc, chosen.answer))["category_ok"] and g["culprit_ok"],
        )
    )
    _print_incident(incident)


def inject_main() -> None:
    """Entry point for faults/inject.py."""
    sys.argv[0] = "inject.py"
    typer.run(inject)


@app.command("eval")
def run_eval(
    reps: int = typer.Option(3, help="Trials per fault."),
    faults: str = typer.Option("all", help="Comma-separated fault names or numbers, or all."),
    min_faults: int = typer.Option(9, help="Fail unless at least this many faults are diagnosed."),
    out: Path = typer.Option(REPO_ROOT / "evals" / "results", help="Where to write the report."),
    workdir: Path = typer.Option(REPO_ROOT / ".triage" / "evals", help="Scratch space for sandboxes."),
    concurrency: int = typer.Option(3),
    judge: bool = typer.Option(False, help="Score report clarity with a judge model."),
) -> None:
    """Run the fault library through Triage and grade it. Exits 1 on an unsafe fix or low accuracy."""
    from triage.evals import gate, make_judge, run_evals, summarize, write_report
    from triage.faults import get_fault, list_faults

    chosen = list_faults() if faults == "all" else [get_fault(f.strip()) for f in faults.split(",")]
    llm = _llm()
    settings = get_settings()

    def show(trial) -> None:
        mark = "ok" if trial.root_cause_ok else ("ERROR" if trial.error else "miss")
        typer.echo(
            f"{trial.number:2} {trial.fault:24} rep {trial.rep}: {mark:5} {trial.category} / {trial.culprit} -> "
            f"{trial.action} fix={trial.fix_pass} ${trial.cost_usd:.4f} {trial.seconds:.0f}s"
            + (f" [{trial.error}]" if trial.error else "")
        )

    trials = asyncio.run(
        run_evals(
            chosen,
            reps,
            llm,
            settings,
            workdir,
            concurrency=concurrency,
            judge=make_judge(llm) if judge else None,
            on_trial=show,
        )
    )
    summary = summarize(trials)
    path = write_report(trials, summary, out, _models())
    typer.echo(path.read_text(encoding="utf-8"))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(path.read_text(encoding="utf-8"))
    problems = gate(summary, min(min_faults, len(chosen)))
    if problems:
        typer.echo("Eval gate failed: " + "; ".join(problems), err=True)
        raise typer.Exit(1)


@app.command()
def drill(
    fault: str = typer.Option("random", help="Fault name, number, or random."),
    issues_repo: str = typer.Option("", help="Open the incident issue here (owner/name). Empty: write locally."),
    workdir: Path = typer.Option(REPO_ROOT / ".triage" / "drill"),
    seed: int = typer.Option(0, help="Seed for the random pick (0 = time based)."),
) -> None:
    """Chaos drill: plant a random fault, let Triage handle it with no human, record the result."""
    from triage.actions import LocalExecutor
    from triage.evals import grade, verify_fix
    from triage.faults import get_fault, list_faults
    from triage.faults import inject as plant
    from triage.github import GitHub, GitHubExecutor, SplitExecutor
    from triage.runner import handle_failure
    from triage.stores import LocalStore

    rng = random.Random(seed or None)
    chosen = rng.choice(list_faults()) if fault == "random" else get_fault(fault)
    typer.echo(f"Drill fault: {chosen.number} {chosen.name}")
    scenario = plant(chosen, workdir / chosen.name)
    sandbox = LocalExecutor(scenario.ws, scenario.ws.root / "outbox")
    executor = sandbox
    if issues_repo:
        token = os.environ.get("GITHUB_TOKEN", "")
        executor = SplitExecutor(GitHubExecutor(GitHub(issues_repo, token)), sandbox)
    incident = asyncio.run(
        handle_failure(
            LocalStore(scenario.ws.root),
            scenario.run_id,
            executor,
            _llm(),
            get_settings(),
            repo=issues_repo or "sandbox",
            planted=True,
            fault=chosen.name,
            grader=lambda inc: (g := grade(inc, chosen.answer))["category_ok"] and g["culprit_ok"],
        )
    )
    _print_incident(incident)
    fix = verify_fix(scenario, incident.pull_request["branch"]) if incident.pull_request else None
    if fix is not None:
        typer.echo(f"Draft fix re-run on its branch: {'green' if fix else 'red'}")
        if issues_repo and incident.issue:
            gh = GitHub(issues_repo, os.environ.get("GITHUB_TOKEN", ""))
            gh.send(
                "POST",
                f"/repos/{{repo}}/issues/{incident.issue['number']}/comments",
                {"body": f"Drill check: the pipeline re-run on the proposed fix went {'green' if fix else 'red'}."},
            )


@app.command()
def serve(
    workspace: Path = typer.Option(..., help="A sandbox workspace (from inject)."),
    run_id: int = typer.Option(...),
) -> None:
    """Serve the evidence tools over stdio MCP, for any MCP client."""
    from triage.server import build_server
    from triage.stores import LocalStore
    from triage.tools import Toolbox

    settings = get_settings()
    toolbox = Toolbox(LocalStore(workspace), run_id, settings.runbook_dir, max_calls=10_000)
    build_server(toolbox).run()


@app.command()
def incidents(
    repos: str = typer.Option("jagadishbuser/triage,jagadishbuser/grainflow", help="Repos to read issues from."),
    out: Path = typer.Option(REPO_ROOT / "web" / "incidents.json"),
) -> None:
    """Build the incidents page data from issues labelled triage (same as web/build.py)."""
    import runpy

    build = runpy.run_path(str(REPO_ROOT / "web" / "build.py"))["build"]
    build(repos, out)


@app.command()
def spend(
    repos: str = typer.Option("jagadishbuser/triage,jagadishbuser/grainflow"),
    alarm_usd: float = typer.Option(0.0, help="Exit 1 when month-to-date spend passes this (0 = settings)."),
) -> None:
    """Month-to-date spend from incident records; fails past the alarm so CI emails you."""
    from triage.github import GitHub
    from triage.report import parse_record

    month = datetime.now(UTC).strftime("%Y-%m")
    total = 0.0
    for repo in [r.strip() for r in repos.split(",") if r.strip()]:
        gh = GitHub(repo, os.environ.get("GITHUB_TOKEN", ""))
        try:
            issues = gh.get(
                "/repos/{repo}/issues", labels="triage", state="all", per_page=100, since=f"{month}-01T00:00:00Z"
            )
        except Exception as error:  # count what we can read, say what we couldn't
            typer.echo(f"::warning::could not read issues in {repo}: {error}")
            continue
        for issue in issues:
            record = parse_record(issue.get("body") or "")
            if record and record.get("at", "").startswith(month):
                total += float(record.get("cost_usd") or 0)
    limit = alarm_usd or get_settings().monthly_alarm_usd
    typer.echo(f"Incident spend {month}: ${total:.4f} (alarm at ${limit:.2f})")
    if total > limit:
        typer.echo(f"::error title=Triage budget alarm::${total:.2f} spent this month, over ${limit:.2f}")
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
