from triage.report import RECORD, parse_record


def test_record_round_trip():
    body = 'text\n<!-- triage:record {"run_id":7003,"kind":"planted","cost_usd":0.012} -->'
    assert parse_record(body) == {"run_id": 7003, "kind": "planted", "cost_usd": 0.012}
    assert parse_record("no record") is None
    assert RECORD.pattern
