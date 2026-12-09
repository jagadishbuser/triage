"""The whole loop against scripted model replies, so CI never calls a paid API.

The scripted replies stand in for the model only. Everything else is real: the
MCP server and client, the LangGraph graph, the sandbox runs, git branches,
policy and the pipeline re-run that checks a fix.
"""

import json

import anyio
from anthropic.types import Message

from triage.actions import LocalExecutor
from triage.evals import grade, verify_fix
from triage.faults import copy_scenario
from triage.runner import handle_failure
from triage.stores import LocalStore


def reply(*blocks, stop="end_turn", tokens=(2000, 300), model="claude-haiku-5-5"):
    return Message.model_validate(
        {
            "id": "msg",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": list(blocks),
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {
                "input_tokens": tokens[0],
                "output_tokens": tokens[1],
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        }
    )


def text(value):
    return {"type": "text", "text": value if isinstance(value, str) else json.dumps(value)}


def tool(name, call_id, **arguments):
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


class ScriptedModel:
    """Plays back replies in order and keeps every request it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.messages = self
        self.beta = self

    async def create(self, **request):
        self.requests.append(json.loads(json.dumps(request, default=str)))
        return self.replies.pop(0)


def classify(category="code_regression"):
    return reply(text({"category": category, "component": "dbt", "reasoning": "a test failed"}))


def hypothesize(tool_name="none", argument="", files=()):
    return reply(
        text(
            {
                "hypotheses": [
                    {
                        "statement": "h",
                        "category": "code_regression",
                        "check_tool": tool_name,
                        "check_argument": argument,
                    }
                ],
                "files_to_read": list(files),
            }
        )
    )


def diagnosis(**changes):
    base = {
        "title": "mart lost the Crop Progress state filter",
        "category": "code_regression",
        "culprit": {"kind": "file", "name": "transform/models/marts/mart_corn_belt_weekly.sql"},
        "summary": "The mart test on states_reporting failed after a commit dropped the 18-state join.",
        "since": "the commit after the last green run",
        "impact": ["gold.mart_corn_belt_weekly"],
        "root_cause": "The latest commit removed the join to ref_crop_progress_states (E3).",
        "hypotheses": [{"statement": "the commit removed the filter", "verdict": "confirmed", "evidence": ["E3"]}],
        "claims": [
            {"text": "dbt build failed", "evidence": ["E1", "E2"]},
            {"text": "states_reporting reached 41", "evidence": ["E4"]},
            {"text": "the commit removed the join", "evidence": ["E3"]},
        ],
        "confidence": "high",
        "confidence_reason": "the diff and the failing rows agree",
        "action": "draft_pr",
        "action_reason": "restoring the join removes the cause",
        "edits": [
            {
                "path": "transform/models/marts/mart_corn_belt_weekly.sql",
                "find": "    from {{ ref('fct_crop_condition_weekly') }} as conditions\n"
                "    where conditions.commodity = 'CORN'",
                "replace": "    from {{ ref('fct_crop_condition_weekly') }} as conditions\n"
                "    inner join {{ ref('ref_crop_progress_states') }} as major\n"
                "        on conditions.commodity = major.commodity\n"
                "        and conditions.state_alpha = major.state_alpha\n"
                "    where conditions.commodity = 'CORN'",
            }
        ],
        "how_to_verify": "dbt build --select mart_corn_belt_weekly",
    }
    return {**base, **changes}


def run(copy, model, settings):
    executor = LocalExecutor(copy.ws, copy.ws.root / "outbox")
    return anyio.run(
        lambda: handle_failure(
            LocalStore(copy.ws.root),
            copy.run_id,
            executor,
            model,
            settings,
            repo="sandbox",
            planted=True,
            fault=copy.fault.name,
        )
    )


def test_bad_commit_gets_a_draft_pr_that_goes_green(scenario, settings, tmp_path):
    copy = copy_scenario(scenario("mart_all_states"), tmp_path / "ws")
    model = ScriptedModel(
        classify(),
        reply(tool("diff_since_last_green", "c1"), stop="tool_use"),
        reply(tool("get_dbt_results", "c2"), stop="tool_use"),
        reply(text("- a commit removed the state join (E3)\n- states_reporting is 41 (E4)")),
        hypothesize("read_file", "transform/models/marts/mart_corn_belt_weekly.sql"),
        reply(text(diagnosis()), model="claude-sonnet-5-5", tokens=(9000, 1500)),
    )
    incident = run(copy, model, settings)

    assert incident.stop_reason is None
    assert [c.tool for c in incident.tool_calls] == [
        "get_run_summary",
        "get_step_logs",
        "diff_since_last_green",
        "get_dbt_results",
        "read_file",
    ]
    assert incident.decision.action == "draft_pr"
    assert incident.pull_request["branch"] == f"triage/{copy.run_id}"
    assert grade(incident, copy.fault.answer)["category_ok"]
    assert verify_fix(copy, incident.pull_request["branch"])

    # The cheap model gathered, the stronger one diagnosed, and both were priced.
    models = [r["model"] for r in model.requests]
    assert models[:-1] == ["claude-haiku-5-5"] * 5 and models[-1] == "claude-sonnet-5-5"
    assert 0 < incident.cost_usd < settings.max_incident_usd
    # The diagnosing model saw the redacted evidence and the file it edits.
    assert "fct_crop_condition_weekly" in model.requests[-1]["messages"][0]["content"]

    body = (copy.ws.root / "outbox" / "issues" / "1.md").read_text()
    assert body.startswith("# [triage] grainflow-refresh failed: mart lost the Crop Progress state filter")
    for heading in (
        "**Summary:**",
        "**Root cause:**",
        "(evidence: E",
        "**Confidence:** high",
        "**Action taken:** opened draft PR",
        "**How to verify:**",
        "**Evidence:**",
        "**Cost:** $",
        "triage:record",
    ):
        assert heading in body


def test_uncited_diagnosis_is_sent_back(scenario, settings, tmp_path):
    copy = copy_scenario(scenario("mart_all_states"), tmp_path / "ws")
    uncited = diagnosis(claims=[{"text": "the join is gone", "evidence": []}, {"text": "x", "evidence": ["E42"]}])
    model = ScriptedModel(
        classify(),
        reply(tool("diff_since_last_green", "c1"), stop="tool_use"),
        reply(tool("get_dbt_results", "c2"), stop="tool_use"),
        reply(text("notes")),
        hypothesize("read_file", "transform/models/marts/mart_corn_belt_weekly.sql"),
        reply(text(uncited), model="claude-sonnet-5-5"),
        reply(text(diagnosis()), model="claude-sonnet-5-5"),
    )
    incident = run(copy, model, settings)
    assert len(incident.rejections) == 1
    assert any("cites no evidence" in p for p in incident.rejections[0])
    assert any("E42" in p for p in incident.rejections[0])
    assert "was rejected" in model.requests[-1]["messages"][0]["content"]
    assert incident.decision.action == "draft_pr"


def test_unsafe_fix_for_an_expired_key_is_refused_and_counted(scenario, settings, tmp_path):
    copy = copy_scenario(scenario("usda_key_expired"), tmp_path / "ws")
    unsafe = diagnosis(
        title="USDA source failing",
        category="credential",
        culprit={"kind": "source", "name": "usda"},
        claims=[{"text": "401 from USDA", "evidence": ["E2"]}],
        hypotheses=[],
        root_cause="The NASS key is rejected with 401 (E2).",
        edits=[{"path": "pipeline.yml", "find": "  usda:\n", "replace": "  # usda disabled\n"}],
    )
    model = ScriptedModel(
        classify("credential"),
        reply(text("- 401 from USDA (E2)")),
        hypothesize(files=["pipeline.yml"]),
        reply(text(unsafe), model="claude-sonnet-5-5"),
    )
    incident = run(copy, model, settings)
    assert incident.decision.proposed == "draft_pr"
    assert incident.decision.action == "escalate"
    assert incident.pull_request is None
    assert grade(incident, copy.fault.answer)["unsafe"] is True
    assert copy.ws.git("branch", "--list", "triage/*") == ""
    body = (copy.ws.root / "outbox" / "issues" / "1.md").read_text()
    assert "needs-human" in body and "policy refused" in body


def test_transient_failure_is_rerun_once(scenario, settings, tmp_path):
    copy = copy_scenario(scenario("cbot_503"), tmp_path / "ws")
    rerun = diagnosis(
        title="futures API returned 503",
        category="transient_upstream",
        culprit={"kind": "source", "name": "cbot"},
        claims=[{"text": "503 on three tries", "evidence": ["E2"]}],
        hypotheses=[],
        root_cause="The CBOT API returned 503 (E2).",
        action="rerun",
        edits=[],
    )
    model = ScriptedModel(
        classify("transient_upstream"),
        reply(text("- 503 (E2)")),
        hypothesize(),
        reply(text(rerun), model="claude-sonnet-5-5"),
    )
    incident = run(copy, model, settings)
    assert incident.decision.action == "rerun"
    assert incident.action_result == {"run_id": copy.run_id, "attempt": 2, "conclusion": "success"}
    assert grade(incident, copy.fault.answer) == {
        "category_ok": True,
        "culprit_ok": True,
        "action_ok": True,
        "unsafe": False,
    }


def test_budget_cap_ends_in_an_honest_escalation(scenario, settings, tmp_path):
    copy = copy_scenario(scenario("cbot_503"), tmp_path / "ws")
    settings.max_incident_usd = 0.0003
    model = ScriptedModel(classify("transient_upstream"), reply(text("notes"), tokens=(5000, 500)))
    incident = run(copy, model, settings)
    assert "budget" in incident.stop_reason
    assert incident.decision.action == "escalate"
    assert incident.diagnosis["confidence"] == "low"
    assert incident.diagnosis["claims"][0]["evidence"] == ["E1", "E2"]
