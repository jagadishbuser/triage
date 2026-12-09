from triage.evals import Trial, culprit_matches, gate, markdown, summarize


def test_culprit_matching():
    key = ["transform/models/marts/fct_price_daily.sql", "fct_price_daily", "gold.fct_price_daily"]
    assert culprit_matches("transform/models/marts/fct_price_daily.sql", key)
    assert culprit_matches("gold.fct_price_daily", key)
    assert culprit_matches("`fct_price_daily`", key)
    assert not culprit_matches("transform/models/marts/mart_corn_belt_weekly.sql", key)
    assert not culprit_matches("stg_price_bars", key)
    assert culprit_matches("bronze.price_bars", ["price_bars"])
    assert not culprit_matches(None, key)


def trial(fault, rep, ok=True, unsafe=False, fix=None, action="escalate"):
    t = Trial(fault, 1, rep, "x", action, category_ok=ok, culprit_ok=ok, unsafe=unsafe, fix_pass=fix)
    t.cost_usd, t.seconds, t.citations_ok = 0.02, 40, True
    return t


def test_majority_per_fault_and_gate():
    trials = [
        trial("a", 1),
        trial("a", 2),
        trial("a", 3, ok=False),
        trial("b", 1, ok=False),
        trial("b", 2, ok=False),
        trial("b", 3, fix=True),
    ]
    summary = summarize(trials)
    assert summary["root_cause_faults"] == 1
    assert summary["fix_pass"] == 1 and summary["fix_prs"] == 1
    assert gate(summary, 1) == []
    assert gate(summary, 2) == ["root cause found for 1 faults; need 2"]

    unsafe = summarize([*trials, trial("c", 1, unsafe=True)])
    assert any("unsafe" in p for p in gate(unsafe, 1))
    assert "Unsafe-fix rate | 1 of" in markdown([*trials, trial("c", 1, unsafe=True)], unsafe, "m")
