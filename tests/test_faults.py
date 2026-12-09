import yaml

from triage.faults import list_faults


def test_library_has_ten_faults_with_answer_keys():
    faults = list_faults()
    assert [f.number for f in faults] == list(range(1, 11))
    for fault in faults:
        assert fault.answer["action"] in ("draft_pr", "rerun", "escalate")
        assert fault.answer["culprits"]
    escalate = {f.name for f in faults if f.answer["action"] == "escalate"}
    assert escalate == {"noaa_late", "usda_key_expired", "noaa_dlq_spike"}


def test_every_fault_really_fails_where_it_should(scenario):
    for fault in list_faults():
        expected = yaml.safe_load((fault.folder / "fault.yml").read_text())["fails_at"]
        s = scenario(fault.name)
        failed = [step["slug"] for step in s.summary["jobs"][0]["steps"] if step["conclusion"] == "failure"]
        assert failed == [expected], fault.name
