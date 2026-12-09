import json

import pytest

from triage.settings import REPO_ROOT
from triage.stores import LocalStore
from triage.tools import Toolbox, ToolLimitReached, ToolRejected


def toolbox(scenario, max_calls=30):
    return Toolbox(LocalStore(scenario.ws.root), scenario.run_id, REPO_ROOT / "runbook", max_calls)


def test_run_summary_names_failed_step_and_last_green(scenario):
    s = scenario("mart_all_states")
    result = toolbox(s).get_run_summary()
    assert result["evidence_id"] == "E1"
    assert result["failed_step"]["name"] == "dbt build"
    assert result["last_green_run"]["run_id"] == s.run_id - 1
    assert {o["table"] for o in result["stale_outputs"]} >= {"gold.mart_corn_belt_weekly"}


def test_step_logs_are_redacted(scenario):
    s = scenario("usda_key_expired")
    result = toolbox(s).get_step_logs("1")
    text = json.dumps(result)
    assert "nass_sbx_4f9c2e71b0d84a6f93e1" not in text
    assert "[REDACTED]" in text
    assert any("401" in line for line in result["error_lines"])


def test_dbt_results_carry_failing_and_source_rows(scenario):
    s = scenario("usda_duplicates")
    result = toolbox(s).get_dbt_results()
    failed = result["failed"][0]
    assert "stg_crop_condition" in failed["node"]
    # The planted duplicates differ only in case ("GOOD" / "Good"), whichever key fails first.
    classes = {r["condition_class"] for r in failed["source_rows_for_first_failing_key"]}
    assert len(classes) >= 2 and len({c.upper() for c in classes}) == 1


def test_contract_violations_with_trend(scenario):
    s = scenario("noaa_dlq_spike")
    result = toolbox(s).get_contract_violations("noaa")
    assert result["dataset"] == "weather_observation"
    assert result["reject_pct"] > 5
    assert "temperature_c maximum 60" in result["rules_broken"]
    assert all(p["reject_pct"] < 5 for p in result["previous_runs"])


def test_freshness_and_history(scenario):
    s = scenario("noaa_late")
    box = toolbox(s)
    fresh = box.get_source_freshness("noaa")
    assert fresh["sources"][0]["status"] == "error"
    history = box.get_iceberg_history("weather_observations")
    assert history["table"] == "bronze.weather_observations"
    assert history["updated_by_this_run"] is False


def test_diff_since_last_green_shows_the_commit(scenario):
    s = scenario("price_join_refactor")
    result = toolbox(s).diff_since_last_green()
    assert [f["path"] for f in result["files"]] == ["transform/models/marts/fct_price_daily.sql"]
    assert "Refactor" in result["commits"][0]["message"]


def test_runbook_and_files(scenario):
    s = scenario("spark_oom_backfill")
    box = toolbox(s)
    assert "fanout" in box.search_runbook("OutOfMemoryError fanout writer")["matches"][0]["section"].lower()
    conf = box.read_file("spark/conf/spark-defaults.conf")
    assert "fanout-enabled" in conf["content"]
    with pytest.raises(ToolRejected):
        box.read_file(".env")
    with pytest.raises(ToolRejected):
        box.read_file("../../etc/passwd")


def test_limit(scenario):
    box = toolbox(scenario("cbot_503"), max_calls=2)
    box.get_run_summary()
    box.get_step_logs("1")
    with pytest.raises(ToolLimitReached):
        box.get_dbt_results()
    assert [e.id for e in box.ledger.items] == ["E1", "E2"]
