"""The agent: a LangGraph state machine over the evidence server's MCP tools.

    classify -> gather -> hypothesize -> verify -> decide -> validate -> act
                                                    ^           |
                                                    +-- retry --+

- classify: read the run summary and the failed step's log, then the cheap
  model names a likely category.
- gather: the cheap model calls evidence tools in a loop.
- hypothesize: the cheap model writes up to three hypotheses, each with one
  check that would confirm or rule it out, and the files a fix would touch.
- verify: run those checks and read those files (no model).
- decide: the stronger model writes the diagnosis as JSON, citing evidence ids.
- validate: code checks every citation and every proposed edit; a diagnosis
  that fails goes back to decide with the reasons.
- act: policy in actions.py picks what actually happens; the executor does it.

The agent is an MCP client like any other: the server's read-only tools are all
it can reach while investigating, and the per-incident limits (tool calls,
dollars, time) hold no matter what the model asks for.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from mcp import Client

from triage import actions
from triage.budget import BudgetExceeded, IncidentBudget
from triage.diagnosis import CATEGORIES, CATEGORY_GUIDE, DIAGNOSIS_SCHEMA, check_citations
from triage.evidence import evidence_from_result
from triage.settings import Settings

MAX_EVIDENCE_CHARS = 3000
MAX_GATHER_TURNS = 8
TOOL_ARGUMENT = {
    "get_run_summary": None,
    "get_step_logs": "step",
    "get_dbt_results": None,
    "get_contract_violations": "dataset",
    "get_iceberg_history": "table",
    "get_source_freshness": "source",
    "diff_since_last_green": None,
    "search_runbook": "query",
    "read_file": "path",
}

CLASSIFY_SYSTEM = """\
You triage failed runs of Grainflow, a lakehouse pipeline: fetch CBOT prices,
NOAA weather and USDA crop condition; validate each record against a YAML data
contract (rejects go to a dead-letter queue); write bronze Iceberg tables with
Spark; build silver and gold with dbt. Given the run summary and the failed
step's log, name the most likely failure category and the component involved.
Categories:
- schema_drift: an upstream renamed, added or removed a field
- type_change: an upstream changed a field's type
- freshness: an upstream is late or silent
- duplicates: duplicate records break a uniqueness guarantee
- resource: out of memory, disk or time in the compute layer
- logic_bug: transformation logic computes the wrong thing
- credential: a missing, expired or revoked secret
- transient_upstream: an upstream API error that a retry can clear
- bad_data: upstream values break the contract, and the contract is right
- code_regression: a recent commit broke something that worked
- unknown
This is a first guess to steer evidence gathering, not the verdict.
"""
CLASSIFY_SYSTEM += "\n" + CATEGORY_GUIDE

GATHER_SYSTEM = """\
You gather evidence about one failed Grainflow run. You do not diagnose.

Call tools to collect what would confirm or rule out the likely causes:
- contract rejections: get_contract_violations for the dataset
- dbt failures: get_dbt_results, then read_file for the failing model
- schema or volume questions: get_iceberg_history
- late or missing data: get_source_freshness
- anything a code or config change could explain: diff_since_last_green
- whether this happened before: search_runbook
- before anyone can propose an edit, the file must be read with read_file

Never repeat a call with the same arguments. When you have enough, stop calling
tools and reply with at most six short notes, each ending with the evidence ids
it rests on, like "(E3, E5)".
"""

HYPOTHESIZE_SYSTEM = """\
Given evidence about a failed Grainflow run, list up to three hypotheses for
the root cause, most likely first. A failed test or a rejected batch is a
symptom; a hypothesis names what changed to cause it (a commit, an upstream
change, a config limit, bad values). For each, give one check: a tool call
whose result would confirm or rule it out, or "none" when the evidence already
settles it. The check_argument is the tool's literal argument, never a description:
a step number or name, a dataset or table name as the evidence spells it, a
source name, a few search words, or a repo-relative file path; empty when the
tool takes no argument. Also list the repo files a fix would have to change, if a code or
config change could fix it (contracts/, transform/models/, transform/tests/,
spark/conf/spark-defaults.conf, pipeline.yml); otherwise an empty list. A field
change in a contract also needs the staging model that reads that dataset
(transform/models/staging/stg_<dataset>.sql or similar) in the same change, so
list both.
"""
HYPOTHESIZE_SYSTEM += "\n" + CATEGORY_GUIDE

DECIDE_SYSTEM = """\
You are Triage, the on-call engineer for Grainflow, a lakehouse pipeline: fetch
CBOT futures prices (cbot), NOAA weather (noaa) and USDA crop condition (usda);
validate every record against a YAML data contract in contracts/ (rejects go
to a dead-letter queue); write bronze Iceberg tables with Spark (settings in
spark/conf/spark-defaults.conf); build silver and gold tables with dbt
(transform/). You receive the evidence gathered for one failed run. Write the
diagnosis as JSON.

Diagnosing:
- Name the root cause, not the symptom. A failed dbt test or a rejected batch
  is a symptom; the commit, upstream change, limit or bad values behind it is
  the cause.
- Compare with the last green run: what changed in code, config, data or
  upstream behaviour?
- Keep hypotheses you considered, with a verdict and the evidence for it.
- culprit: the one thing to change or chase. Code or config: the repo path.
  Upstream data: the source (cbot, noaa, usda) or dataset. Lake: schema.table.
- Every claim cites the evidence ids it rests on. Cite only ids that appear in
  the evidence below. Do not state anything the evidence does not show.
- impact: the gold tables left stale (stale_outputs in the run summary).
- confidence: high only when the evidence shows the cause directly.

Choosing the action:
- rerun: only for transient_upstream failures (5xx, timeouts, connection
  resets) on the first attempt of a run.
- draft_pr: only when changing files under contracts/, transform/models/,
  transform/tests/, spark/conf/spark-defaults.conf or pipeline.yml removes the
  root cause. Never weaken a data-quality rule (raise a dead-letter limit,
  widen a range, drop or loosen a test) to let bad upstream data through.
  Never for credentials, late data or bad upstream values.
- escalate: everything else, and whenever you are unsure of the cause.
- A draft PR is only a proposal: a person reviews it and nothing merges on its
  own. So when the cause is clear and a change inside those paths removes it
  (for example the upstream shape changed and the contract and the models that
  read it can follow), propose the draft PR even if you could not inspect the
  upstream system itself; say what you could not verify in confidence_reason.

Edits (draft_pr only): exact find/replace pairs against the file contents in
the evidence. `find` must appear exactly once in the file. Make the smallest
change that fixes the cause, and keep dependent files consistent (a renamed
contract field must be renamed where models read it). For anything other than
draft_pr, return an empty edits list.

how_to_verify: the exact command or query a person should run.
"""
DECIDE_SYSTEM += "\n" + CATEGORY_GUIDE


@dataclass
class ToolCall:
    tool: str
    arguments: dict[str, Any]
    evidence_id: str | None
    ok: bool
    ms: int
    error: str | None = None


@dataclass
class Incident:
    run_id: int
    run_attempt: int = 1
    diagnosis: dict[str, Any] | None = None
    decision: actions.Decision | None = None
    action_result: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_calls: list[ToolCall] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    rejections: list[list[str]] = field(default_factory=list)
    classification: dict[str, Any] = field(default_factory=dict)
    hypotheses: list[dict[str, Any]] = field(default_factory=list)
    notes: str = ""
    stop_reason: str | None = None
    seconds: float = 0.0
    budget: dict[str, Any] = field(default_factory=dict)
    issue: dict[str, Any] | None = None
    pull_request: dict[str, Any] | None = None

    @property
    def cost_usd(self) -> float:
        return float(self.budget.get("spent_usd", 0.0))


class State(TypedDict, total=False):
    tries: int
    problems: list[str]


class Investigation:
    """One incident: the MCP session, the models, the limits and what was found."""

    def __init__(self, mcp: Client, llm: Any, settings: Settings, run_id: int):
        self.mcp = mcp
        self.llm = llm
        self.settings = settings
        self.budget = IncidentBudget(settings.max_incident_usd)
        self.tokens_per_char = 0.0
        self.incident = Incident(run_id=run_id)
        self.tool_specs: list[dict[str, Any]] = []

    # -- tools -------------------------------------------------------------------

    @property
    def calls_left(self) -> int:
        return self.settings.max_tool_calls - len(self.incident.tool_calls)

    async def call(self, tool: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        """Call one evidence tool. Returns (text for the model, ok)."""
        if self.calls_left <= 0:
            return "The tool-call limit for this incident is reached. Work with the evidence you have.", False
        started = time.perf_counter()
        result = await self.mcp.call_tool(tool, arguments)
        ms = round((time.perf_counter() - started) * 1000)
        text = "".join(getattr(c, "text", "") for c in result.content)
        if result.is_error:
            reason = text.removeprefix(f"Error executing tool {tool}: ")
            self.incident.tool_calls.append(ToolCall(tool, arguments, None, False, ms, reason))
            return reason, False
        payload = evidence_from_result(text)
        evidence_id = payload["evidence_id"] if payload else None
        if payload:
            self.incident.evidence[evidence_id] = payload
            if tool == "read_file":
                self.incident.files[payload["path"]] = payload["content"]
        self.incident.tool_calls.append(ToolCall(tool, arguments, evidence_id, True, ms))
        return text, True

    def already_called(self, tool: str, arguments: dict[str, Any]) -> bool:
        return any(c.tool == tool and c.arguments == arguments and c.ok for c in self.incident.tool_calls)

    # -- models ------------------------------------------------------------------

    async def ask(self, model: str, effort: str, *, min_output: int, fallbacks: bool = False, **request):
        # The cap is hard: max_tokens never lets this call's worst case pass it. The
        # prompt's size is estimated from its characters at the highest tokens-per-
        # character this incident has been billed so far (the API adds text of its
        # own, such as the output schema), plus a margin.
        prompt_chars = len(request.get("system", "")) + len(json.dumps(request.get("messages", []), default=str))
        prompt_chars += len(json.dumps(request.get("tools", []), default=str))
        prompt_chars += len(json.dumps(request.get("output_config", {}), default=str))
        estimate = prompt_chars * max(self.tokens_per_char, 1 / 3) * 1.15 + 500
        allowance = self.budget.output_allowance(model, estimate, fallbacks=fallbacks)
        if allowance < min_output:
            raise BudgetExceeded(
                f"The ${self.budget.cap_usd:.2f} incident budget leaves room for {allowance} output tokens "
                f"(${self.budget.spent:.4f} spent); this step needs at least {min_output}."
            )
        request["max_tokens"] = min(request["max_tokens"], allowance)
        output_config = {"effort": effort, **request.pop("output_config", {})}
        if fallbacks:
            response = await self.llm.beta.messages.create(
                model=model,
                output_config=output_config,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                **request,
            )
        else:
            response = await self.llm.messages.create(model=model, output_config=output_config, **request)
        self.budget.record(getattr(response, "model", None) or model, response.usage)
        usage = response.usage
        billed = usage.input_tokens + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        billed += getattr(usage, "cache_creation_input_tokens", 0) or 0
        if prompt_chars:
            self.tokens_per_char = max(self.tokens_per_char, billed / prompt_chars)
        if response.stop_reason == "refusal":
            raise RuntimeError(f"{model} declined the request.")
        return response

    async def ask_json(self, model: str, effort: str, system: str, prompt: str, schema: dict, **options) -> dict:
        response = await self.ask(
            model,
            effort,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
            **options,
        )
        return json.loads(_text(response))

    # -- graph nodes ---------------------------------------------------------------

    async def classify(self, state: State) -> State:
        text, ok = await self.call("get_run_summary", {})
        if not ok:
            raise RuntimeError(f"Can't read run {self.incident.run_id}: {text}")
        summary = json.loads(text)
        self.incident.run_attempt = summary.get("run_attempt", 1)
        if summary.get("failed_step"):
            await self.call("get_step_logs", {"step": str(summary["failed_step"]["number"])})
        self.incident.classification = await self.ask_json(
            self.settings.gather_model,
            self.settings.gather_effort,
            CLASSIFY_SYSTEM,
            self.evidence_block(),
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "component", "reasoning"],
                "properties": {
                    "category": {"type": "string", "enum": CATEGORIES},
                    "component": {"type": "string"},
                    "reasoning": {"type": "string"},
                },
            },
            max_tokens=2000,
            min_output=600,
        )
        return {}

    async def gather(self, state: State) -> State:
        guess = self.incident.classification
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": self.evidence_block()},
                    {
                        "type": "text",
                        "text": (
                            f"First guess: {guess.get('category')} in {guess.get('component')} "
                            f"({guess.get('reasoning')}). Gather the evidence that would confirm or rule "
                            f"this out, and the alternatives. You have {max(0, self.calls_left - 4)} tool calls."
                        ),
                    },
                ],
            }
        ]
        # Leave room for the verify step's checks and file reads.
        budget_for_gather = max(0, self.calls_left - 4)
        made = 0
        for _ in range(MAX_GATHER_TURNS):
            response = await self.ask(
                self.settings.gather_model,
                self.settings.gather_effort,
                system=[{"type": "text", "text": GATHER_SYSTEM}],
                tools=self.tool_specs,
                messages=messages,
                max_tokens=4000,
                min_output=800,
            )
            messages.append({"role": "assistant", "content": [_as_param(b) for b in response.content]})
            uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not uses:
                self.incident.notes = _text(response)
                break
            results = []
            for block in uses:
                if made >= budget_for_gather:
                    text, ok = "Tool budget for gathering is used up. Write your notes now.", False
                elif self.already_called(block.name, block.input):
                    text, ok = "You already have this result; see the earlier evidence.", False
                else:
                    text, ok = await self.call(block.name, dict(block.input))
                    made += 1
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": _clip(text),
                        "is_error": not ok,
                    }
                )
            messages.append({"role": "user", "content": results})
        return {}

    async def hypothesize(self, state: State) -> State:
        tools = [*TOOL_ARGUMENT, "none"]
        result = await self.ask_json(
            self.settings.gather_model,
            self.settings.gather_effort,
            HYPOTHESIZE_SYSTEM,
            self.evidence_block() + f"\n\nNotes from gathering:\n{self.incident.notes}",
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["hypotheses", "files_to_read"],
                "properties": {
                    "hypotheses": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["statement", "category", "check_tool", "check_argument"],
                            "properties": {
                                "statement": {"type": "string"},
                                "category": {"type": "string", "enum": CATEGORIES},
                                "check_tool": {"type": "string", "enum": tools},
                                "check_argument": {"type": "string"},
                            },
                        },
                    },
                    "files_to_read": {"type": "array", "items": {"type": "string"}},
                },
            },
            max_tokens=3000,
            min_output=800,
        )
        self.incident.hypotheses = result["hypotheses"][:3]
        self._files_to_read = result["files_to_read"][:4]
        return {}

    async def verify(self, state: State) -> State:
        for hypothesis in self.incident.hypotheses:
            tool = hypothesis["check_tool"]
            if tool == "none" or tool not in TOOL_ARGUMENT or self.calls_left <= 1:
                continue
            name = TOOL_ARGUMENT[tool]
            argument = hypothesis["check_argument"].strip()
            # Identifiers have no spaces; a sentence here is a description, and calling the
            # tool with it would only spend a call on an error.
            if name and name != "query" and (not argument or " " in argument or len(argument) > 120):
                continue
            arguments = {name: argument} if name else {}
            if not self.already_called(tool, arguments):
                await self.call(tool, arguments)
        for path in getattr(self, "_files_to_read", []):
            if path not in self.incident.files and actions.is_editable(path) and self.calls_left > 0:
                await self.call("read_file", {"path": path})
        return {}

    async def decide(self, state: State) -> State:
        problems = state.get("problems") or []
        prompt = self.evidence_block() + "\n\n" + self.hypotheses_block()
        if problems:
            previous = json.dumps(self.incident.diagnosis, indent=1)
            prompt += (
                f"\n\nYour previous diagnosis was rejected:\n{previous}\n\nProblems:\n- "
                + "\n- ".join(problems)
                + "\n\nReturn a corrected diagnosis."
            )
        self.incident.diagnosis = await self.ask_json(
            self.settings.diagnose_model,
            self.settings.diagnose_effort,
            DECIDE_SYSTEM,
            prompt,
            DIAGNOSIS_SCHEMA,
            max_tokens=12000,
            min_output=2200,
            fallbacks=self.settings.diagnose_fallbacks,
        )
        return {"tries": state.get("tries", 0) + 1}

    async def validate(self, state: State) -> State:
        diagnosis = self.incident.diagnosis or {}
        problems = check_citations(diagnosis, set(self.incident.evidence))
        if diagnosis.get("action") == "draft_pr":
            for path in {e.get("path", "") for e in diagnosis.get("edits") or []}:
                if path not in self.incident.files and actions.is_editable(path) and self.calls_left > 0:
                    await self.call("read_file", {"path": path})
            problems += actions.check_edits(diagnosis.get("edits") or [], self.incident.files)
        if problems:
            self.incident.rejections.append(problems)
        return {"problems": problems}

    def after_validate(self, state: State) -> str:
        if not state.get("problems"):
            return "done"
        if state.get("tries", 0) > self.settings.max_diagnosis_retries:
            return "done"
        if self.budget.spent + 0.01 > self.budget.cap_usd:
            return "done"
        return "retry"

    # -- prompt pieces -------------------------------------------------------------

    def evidence_block(self) -> str:
        lines = [f"Failed run: {self.incident.run_id}. Evidence so far:"]
        for evidence_id, payload in self.incident.evidence.items():
            body = {k: v for k, v in payload.items() if k not in ("evidence_id", "title")}
            text = json.dumps(body, separators=(",", ":"), default=str)
            limit = 12000 if "content" in body else MAX_EVIDENCE_CHARS
            if len(text) > limit:
                text = text[:limit] + " [cut]"
            lines.append(f"\n[{evidence_id}] {payload.get('title', '')}\n{text}")
        return "\n".join(lines)

    def hypotheses_block(self) -> str:
        if not self.incident.hypotheses:
            return ""
        lines = ["Hypotheses from the first pass (verify each against the evidence):"]
        for i, h in enumerate(self.incident.hypotheses, start=1):
            lines.append(f"H{i} [{h['category']}] {h['statement']}")
        if self.incident.notes:
            lines.append("\nNotes from gathering:\n" + self.incident.notes)
        return "\n".join(lines)


def build_graph(inv: Investigation):
    graph = StateGraph(State)
    graph.add_node("classify", inv.classify)
    graph.add_node("gather", inv.gather)
    graph.add_node("hypothesize", inv.hypothesize)
    graph.add_node("verify", inv.verify)
    graph.add_node("decide", inv.decide)
    graph.add_node("validate", inv.validate)
    graph.add_edge(START, "classify")
    graph.add_edge("classify", "gather")
    graph.add_edge("gather", "hypothesize")
    graph.add_edge("hypothesize", "verify")
    graph.add_edge("verify", "decide")
    graph.add_edge("decide", "validate")
    graph.add_conditional_edges("validate", inv.after_validate, {"retry": "decide", "done": END})
    return graph.compile()


async def investigate(server: Any, llm: Any, settings: Settings, run_id: int) -> Incident:
    """Diagnose one failed run. Always returns an incident, even when it had to give up."""
    started = time.perf_counter()
    async with Client(server) as mcp:
        inv = Investigation(mcp, llm, settings, run_id)
        listed = (await mcp.list_tools()).tools
        inv.tool_specs = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in listed
        ]
        inv.tool_specs[-1]["cache_control"] = {"type": "ephemeral"}
        try:
            await asyncio.wait_for(
                build_graph(inv).ainvoke({"tries": 0}, {"recursion_limit": 30}), timeout=settings.timeout_s
            )
            if inv.incident.diagnosis is None or not _citations_ok(inv):
                inv.incident.stop_reason = "the diagnosis never passed the citation check"
        except TimeoutError:
            inv.incident.stop_reason = f"timed out after {settings.timeout_s:.0f}s"
        except BudgetExceeded as error:
            inv.incident.stop_reason = str(error)
        except Exception as error:  # a model or API failure still ends in an escalation
            inv.incident.stop_reason = f"{type(error).__name__}: {error}"
        if inv.incident.stop_reason:
            inv.incident.diagnosis = fallback_diagnosis(inv.incident, inv.incident.stop_reason)
    incident = inv.incident
    incident.decision = actions.decide(incident.diagnosis, incident.run_attempt, incident.files)
    incident.budget = inv.budget.to_json()
    incident.seconds = round(time.perf_counter() - started, 1)
    return incident


def _citations_ok(inv: Investigation) -> bool:
    return not check_citations(inv.incident.diagnosis or {}, set(inv.incident.evidence))


def fallback_diagnosis(incident: Incident, reason: str) -> dict[str, Any]:
    """An honest escalation built from whatever evidence exists, when the agent can't finish."""
    cited = list(incident.evidence)[:2]
    summary = next(iter(incident.evidence.values()), {})
    step = (summary.get("failed_step") or {}).get("name", "an unknown step")
    return {
        "title": f"failed at {step}; Triage could not finish the diagnosis",
        "category": "unknown",
        "culprit": {"kind": "step", "name": step},
        "summary": f"Run {incident.run_id} failed at {step}. Triage stopped before a diagnosis: {reason}.",
        "since": f"run {incident.run_id}",
        "impact": [o["table"] for o in summary.get("stale_outputs", [])],
        "root_cause": "Not determined.",
        "hypotheses": [],
        "claims": [{"text": f"The run failed at {step}.", "evidence": cited}] if cited else [],
        "confidence": "low",
        "confidence_reason": f"Triage stopped early: {reason}.",
        "action": "escalate",
        "action_reason": "No verified diagnosis, so a person should look.",
        "edits": [],
        "how_to_verify": "Open the failed step's log and the evidence listed below.",
    }


def _text(response) -> str:
    return "".join(b.text for b in response.content if b.type == "text").strip()


def _clip(text: str, limit: int = 12000) -> str:
    return text if len(text) <= limit else text[:limit] + "\n[result cut short]"


def _as_param(block) -> dict[str, Any]:
    """Echo a response block back in request form. Thinking blocks go back unchanged."""
    match block.type:
        case "text":
            return {"type": "text", "text": block.text}
        case "tool_use":
            return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
        case "thinking":
            return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
        case "redacted_thinking":
            return {"type": "redacted_thinking", "data": block.data}
        case _:
            return block.model_dump(mode="json", exclude_none=True)
