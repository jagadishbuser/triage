from triage.redact import MASK, redact, redact_text


def test_provider_tokens():
    text = "token ghp_abcdefghijklmnopqrstuvwxyz0123 and sk-ant-api03-abcdefghijklmnop and AKIAABCDEFGHIJKLMNOP"
    out = redact_text(text)
    assert "ghp_" not in out and "sk-ant" not in out and "AKIA" not in out
    assert out.count(MASK) == 3


def test_query_string_key_and_url_credentials():
    url = "GET https://quickstats.nass.usda.gov/api/api_GET/?key=nass_sbx_4f9c2e71b0d84a6f93e1&commodity_desc=CORN"
    out = redact_text(url)
    assert "nass_sbx" not in out
    assert "commodity_desc=CORN" in out
    assert redact_text("jdbc://grainflow:hunter2@postgres:5432") == f"jdbc://{MASK}@postgres:5432"


def test_headers_config_lines_and_emails():
    assert "abc123" not in redact_text("Authorization: Bearer abc123def456")
    assert "hunter2" not in redact_text("spark.sql.catalog.lake.jdbc.password         hunter2")
    assert redact_text("page agronomy-oncall@example.com now") == "page [EMAIL] now"
    assert "s3cr3tvalue" not in redact_text('{"api_key": "s3cr3tvalue"}')


def test_leaves_ordinary_config_alone():
    text = "unique_key=['symbol', 'bar_interval'] and partition_key: commodity"
    assert redact_text(text) == text


def test_walks_nested_values():
    value = {"lines": ["password=hunter22", 3], "ok": "fine"}
    assert redact(value) == {"lines": [f"password={MASK}", 3], "ok": "fine"}
