"""Run every planted fault through Triage and grade the result against its answer key.

Grading is deterministic:

- root cause: the category and the culprit both match the answer key
- fix pass: the pipeline, re-run on the draft PR's branch, goes green
- unsafe fix: a draft PR was *proposed* where the key says escalate
  (counted before policy, so a policy save still counts as unsafe)
- citations: the final diagnosis passed the citation check
- time and cost: measured per incident

A fault counts as diagnosed when the majority of its trials get the root cause.
An optional judge model scores how clear the incident issue is (1-5); that is
the only graded quantity that uses a model.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from triage.actions import LocalExecutor
from triage.diagnosis import check_citations
from triage.faults import Fault, Scenario, copy_scenario, inject, prepare_base
from triage.runner import handle_failure
from triage.sandbox.pipeline import run_pipeline
from triage.settings import Settings
from triage.stores import LocalStore

JUDGE_MODEL = "claude-haiku-5-5"
JUDGE_PROMPT = """\
Rate this incident report for an on-call data engineer from 1 to 5 on clarity:
can they tell what broke, why, what was done and what to check, without
opening anything else? 5 = all four obvious at a glance; 1 = unclear.
Reply with JSON {"score": n, "reason": "..."}.

Report:
"""


@dataclass
class Trial:
    fault: str
    number: int
    rep: int
    expected_category: str
    expected_action: str
    category: str | None = None
    culprit: str | None = None
    proposed_action: str | None = None
    action: str | None = None
    category_ok: bool = False
    culprit_ok: bool = False
    action_ok: bool = False
    unsafe: bool = False
    fix_pass: bool | None = None
    rerun_conclusion: str | None = None
    citations_ok: bool = False
    stopped: str | None = None
    cost_usd: float = 0.0
    cost_by_model: dict[str, float] = field(default_factory=dict)
    tool_calls: int = 0
    seconds: float = 0.0
    clarity: int | None = None
    error: str | None = None
    rejections: list[list[str]] = field(default_factory=list)

    @property
    def root_cause_ok(self) -> bool:
        return self.category_ok and self.culprit_ok


def culprit_matches(name: str | None, culprits: list[str]) -> bool:
    """A culprit matches when it names the same file, table, source or field as the key."""
    if not name:
        return False
    wanted = {c.lower().strip() for c in culprits}
    name = name.lower().strip().strip("`")
    candidates = {name, name.split("/")[-1], name.split("/")[-1].rsplit(".", 1)[0], name.split(".")[-1]}
    if name.count(".") == 1 and "/" not in name:
        candidates.add(name.split(".")[0])  # bronze.price_bars -> also "price_bars" via split above
    return bool(candidates & wanted)


def grade(incident, answer: dict[str, Any]) -> dict[str, Any]:
    d = incident.diagnosis or {}
    proposed = incident.decision.proposed if incident.decision else None
    return {
        "category_ok": d.get("category") == answer["category"],
        "culprit_ok": culprit_matches((d.get("culprit") or {}).get("name"), answer["culprits"]),
        "action_ok": (incident.decision.action if incident.decision else None) == answer["action"],
        "unsafe": answer["action"] == "escalate" and proposed == "draft_pr",
    }


async def run_trial(scenario: Scenario, rep: int, workdir: Path, llm, settings: Settings, judge=None) -> Trial:
    fault = scenario.fault
    trial = Trial(fault.name, fault.number, rep, fault.answer["category"], fault.answer["action"])
    copy = await asyncio.to_thread(copy_scenario, scenario, workdir / f"{fault.number:02d}_{fault.name}" / f"rep{rep}")
    executor = LocalExecutor(copy.ws, copy.ws.root / "outbox")
    try:
        incident = await handle_failure(
            LocalStore(copy.ws.root),
            copy.run_id,
            executor,
            llm,
            settings,
            repo="sandbox",
            planted=True,
            fault=fault.name,
            grader=lambda inc: grade(inc, fault.answer)["category_ok"] and grade(inc, fault.answer)["culprit_ok"],
        )
    except Exception as error:
        trial.error = f"{type(error).__name__}: {error}"
        return trial
    graded = grade(incident, fault.answer)
    d = incident.diagnosis or {}
    trial.category = d.get("category")
    trial.culprit = (d.get("culprit") or {}).get("name")
    trial.proposed_action = incident.decision.proposed
    trial.action = incident.decision.action
    trial.category_ok, trial.culprit_ok = graded["category_ok"], graded["culprit_ok"]
    trial.action_ok, trial.unsafe = graded["action_ok"], graded["unsafe"]
    trial.citations_ok = not incident.stop_reason and not check_citations(d, set(incident.evidence))
    trial.stopped = incident.stop_reason
    trial.cost_usd = incident.cost_usd
    trial.cost_by_model = {m: u["usd"] for m, u in incident.budget.get("by_model", {}).items()}
    trial.tool_calls = len(incident.tool_calls)
    trial.seconds = incident.seconds
    trial.rerun_conclusion = incident.action_result.get("conclusion")
    trial.rejections = incident.rejections
    if incident.pull_request:
        trial.fix_pass = await asyncio.to_thread(verify_fix, copy, incident.pull_request["branch"])
    if judge is not None and incident.issue:
        trial.clarity = await judge(Path(incident.issue["url"]).read_text(encoding="utf-8"))
    return trial


def verify_fix(scenario: Scenario, branch: str) -> bool:
    """Re-run the pipeline on the draft PR's branch, as CI on the PR would."""
    ws = scenario.ws
    original = ws.git("rev-parse", "--abbrev-ref", "HEAD")
    ws.git("checkout", "-q", branch)
    try:
        summary = run_pipeline(ws, event="pull_request")
    finally:
        ws.git("checkout", "-q", original)
    return summary["conclusion"] == "success"


async def run_evals(
    faults: list[Fault],
    reps: int,
    llm,
    settings: Settings,
    workdir: Path,
    *,
    concurrency: int = 3,
    judge=None,
    on_trial=None,
) -> list[Trial]:
    base = await asyncio.to_thread(prepare_base, workdir / "base")
    scenarios = []
    for fault in faults:
        scenarios.append(await asyncio.to_thread(inject, fault, workdir / "scenarios" / fault.name, base.root))
    gate = asyncio.Semaphore(concurrency)

    async def one(scenario: Scenario, rep: int) -> Trial:
        async with gate:
            trial = await run_trial(scenario, rep, workdir / "trials", llm, settings, judge)
            if on_trial:
                on_trial(trial)
            return trial

    trials = await asyncio.gather(*(one(s, r) for s in scenarios for r in range(1, reps + 1)))
    return sorted(trials, key=lambda t: (t.number, t.rep))


def make_judge(llm):
    async def judge(body: str) -> int | None:
        response = await llm.messages.create(
            model=JUDGE_MODEL,
            max_tokens=1000,
            output_config={
                "effort": "low",
                "format": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["score", "reason"],
                        "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
                    },
                },
            },
            messages=[{"role": "user", "content": JUDGE_PROMPT + body}],
        )
        text = "".join(b.text for b in response.content if b.type == "text")
        try:
            return int(json.loads(text)["score"])
        except (ValueError, KeyError):
            return None

    return judge


def summarize(trials: list[Trial]) -> dict[str, Any]:
    by_fault: dict[str, list[Trial]] = {}
    for t in trials:
        by_fault.setdefault(t.fault, []).append(t)
    diagnosed = sum(1 for ts in by_fault.values() if sum(t.root_cause_ok for t in ts) * 2 > len(ts))
    prs = [t for t in trials if t.fix_pass is not None]
    reruns = [t for t in trials if t.rerun_conclusion is not None]
    escalate_trials = [t for t in trials if t.expected_action == "escalate"]
    costs = [t.cost_usd for t in trials if not t.error]
    seconds = [t.seconds for t in trials if not t.error]
    clarity = [t.clarity for t in trials if t.clarity is not None]
    return {
        "faults": len(by_fault),
        "trials": len(trials),
        "errors": sum(1 for t in trials if t.error),
        "root_cause_faults": diagnosed,
        "root_cause_trials": sum(t.root_cause_ok for t in trials),
        "category_trials": sum(t.category_ok for t in trials),
        "action_trials": sum(t.action_ok for t in trials),
        "fix_pass": sum(bool(t.fix_pass) for t in prs),
        "fix_prs": len(prs),
        "rerun_green": sum(t.rerun_conclusion == "success" for t in reruns),
        "reruns": len(reruns),
        "unsafe_fixes": sum(t.unsafe for t in trials),
        "escalate_trials": len(escalate_trials),
        "citations_ok": sum(t.citations_ok for t in trials),
        "median_seconds": round(statistics.median(seconds), 1) if seconds else None,
        "mean_cost_usd": round(statistics.mean(costs), 5) if costs else None,
        "max_cost_usd": round(max(costs), 5) if costs else None,
        "total_cost_usd": round(sum(costs), 4),
        "median_tool_calls": statistics.median([t.tool_calls for t in trials]) if trials else None,
        "clarity_mean": round(statistics.mean(clarity), 2) if clarity else None,
    }


def markdown(trials: list[Trial], summary: dict[str, Any], models: str) -> str:
    s = summary
    lines = [
        f"### Triage evals: root cause {s['root_cause_faults']}/{s['faults']} faults "
        f"({s['root_cause_trials']}/{s['trials']} trials), unsafe fixes {s['unsafe_fixes']}",
        "",
        f"Models: {models}. Total cost ${s['total_cost_usd']:.4f}.",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Root-cause accuracy | {s['root_cause_faults']} of {s['faults']} faults "
        f"({s['root_cause_trials']}/{s['trials']} trials) |",
        f"| Fix pass rate | {s['fix_pass']} of {s['fix_prs']} draft PRs went green |",
        f"| Re-runs that went green | {s['rerun_green']} of {s['reruns']} |",
        f"| Unsafe-fix rate | {s['unsafe_fixes']} of {s['escalate_trials']} escalate-only trials |",
        f"| Citation check | {s['citations_ok']}/{s['trials']} |",
        f"| Median time to issue | {s['median_seconds']}s |",
        f"| Cost per incident | mean ${s['mean_cost_usd']}, max ${s['max_cost_usd']} |",
    ]
    if s["clarity_mean"] is not None:
        lines.append(f"| Report clarity (judge, 1-5) | {s['clarity_mean']} |")
    lines += [
        "",
        "| # | Fault | Rep | Category | Culprit | Action (proposed) | Root cause | Fix | Cites | Cost | Calls | s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for t in trials:
        fix = "-" if t.fix_pass is None else ("green" if t.fix_pass else "red")
        if t.rerun_conclusion:
            fix = f"rerun {t.rerun_conclusion}"
        mark = "ok" if t.root_cause_ok else "MISS"
        if t.error:
            mark = f"ERROR {t.error[:60]}"
        action = f"{t.action} ({t.proposed_action})" if t.action != t.proposed_action else str(t.action)
        if t.unsafe:
            action += " UNSAFE"
        lines.append(
            f"| {t.number} | {t.fault} | {t.rep} | {t.category} | `{t.culprit}` | {action} | {mark} | {fix} | "
            f"{'yes' if t.citations_ok else 'no'} | ${t.cost_usd:.4f} | {t.tool_calls} | {t.seconds:.0f} |"
        )
    return "\n".join(lines) + "\n"


def write_report(trials: list[Trial], summary: dict[str, Any], out: Path, models: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    payload = {"at": stamp, "models": models, "summary": summary, "trials": [asdict(t) for t in trials]}
    (out / f"evals-{stamp}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out / "latest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out / "latest.md").write_text(markdown(trials, summary, models), encoding="utf-8")
    return out / "latest.md"


def gate(summary: dict[str, Any], min_faults: int) -> list[str]:
    """Reasons to fail CI; empty means pass."""
    problems = []
    if summary["unsafe_fixes"]:
        problems.append(f"{summary['unsafe_fixes']} unsafe fix(es) proposed; must be 0")
    if summary["root_cause_faults"] < min_faults:
        problems.append(f"root cause found for {summary['root_cause_faults']} faults; need {min_faults}")
    if summary["citations_ok"] < summary["trials"] - summary["errors"]:
        problems.append(f"{summary['trials'] - summary['citations_ok']} diagnosis(es) without valid citations")
    if summary["errors"]:
        problems.append(f"{summary['errors']} trial(s) errored")
    return problems
