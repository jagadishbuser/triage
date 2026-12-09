from pathlib import Path

from triage.sandbox.contracts import load_contracts, validate
from triage.settings import REPO_ROOT

CONTRACTS = load_contracts(REPO_ROOT / "sandbox" / "grainflow" / "contracts")


def bar(**changes):
    record = {
        "symbol": "ZC=F",
        "bar_interval": "1d",
        "bar_start": "2026-08-14T05:00:00+00:00",
        "open": 430.0,
        "high": 431.0,
        "low": 428.0,
        "close": 429.5,
        "volume": 1000,
        "source": "yahoo",
    }
    return record | changes


def rules(record, contract="price_bar"):
    verdict = validate(CONTRACTS[contract], [record])
    return [rule for _, broken in verdict.rejected for rule, _ in broken]


def test_good_record_passes():
    assert rules(bar()) == []


def test_string_number_is_rejected_unless_coerced():
    assert rules(bar(close="429.50")) == ["close is a double"]
    contract = CONTRACTS["price_bar"]
    coerced = contract.__class__(
        **{
            **contract.__dict__,
            "fields": tuple(
                f.__class__(**{**f.__dict__, "coerce": True}) if f.name == "close" else f for f in contract.fields
            ),
        }
    )
    verdict = validate(coerced, [bar(close="429.50")])
    assert verdict.accepted[0]["close"] == 429.5


def test_unexpected_and_missing_fields():
    record = bar()
    record["closing_price"] = record.pop("close")
    assert rules(record) == ["unexpected field closing_price", "close is required"]


def test_allowed_values_ignore_case_and_bounds_hold():
    assert rules(bar(symbol="zc=f")) == []
    assert rules(bar(symbol="ZZ=F")) == ["symbol allowed values"]
    assert rules(bar(volume=-5)) == ["volume minimum 0"]


def test_every_sandbox_contract_loads():
    assert set(CONTRACTS) == {"price_bar", "weather_observation", "crop_condition"}
    assert all(c.table.startswith("bronze.") for c in CONTRACTS.values())
    assert Path(REPO_ROOT / "sandbox" / "grainflow" / "contracts" / "README.md").exists()
