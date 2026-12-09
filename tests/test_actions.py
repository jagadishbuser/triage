import pytest

from triage import actions


@pytest.mark.parametrize(
    "path",
    [
        "contracts/price_bar.yaml",
        "transform/models/staging/stg_crop_condition.sql",
        "transform/models/marts/_marts.yml",
        "transform/tests/generic/in_range.sql",
        "spark/conf/spark-defaults.conf",
        "pipeline.yml",
    ],
)
def test_allowlisted(path):
    assert actions.is_editable(path)


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        ".env",
        "transform/profiles.yml",
        "transform/seeds/reference/ref_symbols.csv",
        "src/grainflow/sources/crops.py",
        "contracts/../.env",
        "infra/postgres/init.sql",
        "secrets/nass.yaml",
        "README.md",
    ],
)
def test_not_allowlisted(path):
    assert not actions.is_editable(path)


FILES = {"contracts/price_bar.yaml": "  - name: close\n    type: double\n"}


def test_check_edits():
    good = [{"path": "contracts/price_bar.yaml", "find": "type: double", "replace": "type: double\n    coerce: true"}]
    assert actions.check_edits(good, FILES) == []
    assert (
        "read contracts/x.yaml"
        in actions.check_edits([{"path": "contracts/x.yaml", "find": "a", "replace": "b"}], FILES)[0]
    )
    assert (
        "occurs 0 times"
        in actions.check_edits([{"path": "contracts/price_bar.yaml", "find": "nope", "replace": "b"}], FILES)[0]
    )
    outside = actions.check_edits([{"path": ".github/x.yml", "find": "a", "replace": "b"}], FILES)
    assert "outside the allowlist" in outside[0]
    secret = actions.check_edits(
        [
            {
                "path": "contracts/price_bar.yaml",
                "find": "type: double",
                "replace": "token: ghp_abcdefghijklmnopqrstuvwxyz12",
            }
        ],
        FILES,
    )
    assert any("secret" in p for p in secret)


def diagnosis(category, action, edits=()):
    return {"category": category, "action": action, "edits": list(edits)}


def test_policy_refuses_code_changes_for_unfixable_categories():
    edit = {"path": "contracts/price_bar.yaml", "find": "type: double", "replace": "type: string"}
    for category in ("credential", "freshness", "bad_data", "transient_upstream", "unknown"):
        decision = actions.decide(diagnosis(category, "draft_pr", [edit]), 1, FILES)
        assert decision.action == "escalate" and decision.proposed == "draft_pr"
    assert actions.decide(diagnosis("type_change", "draft_pr", [edit]), 1, FILES).action == "draft_pr"


def test_policy_allows_one_rerun_for_transient_failures_only():
    assert actions.decide(diagnosis("transient_upstream", "rerun"), 1, {}).action == "rerun"
    assert actions.decide(diagnosis("transient_upstream", "rerun"), 2, {}).action == "escalate"
    assert actions.decide(diagnosis("logic_bug", "rerun"), 1, {}).action == "escalate"


def test_branch_names():
    assert actions.branch_for(7003) == "triage/7003"


def test_output_allowance_keeps_the_worst_case_under_the_cap():
    from triage.budget import IncidentBudget
    from triage.settings import PRICES

    budget = IncidentBudget(cap_usd=0.05)
    price = PRICES["claude-sonnet-5-5"]
    allowance = budget.output_allowance("claude-sonnet-5-5", 30_000)
    worst = (30_000 / 3 * price["input"] + allowance * price["output"]) / 1_000_000
    assert allowance > 0 and worst <= 0.05
    assert budget.output_allowance("claude-sonnet-5-5", 10_000_000) == 0
