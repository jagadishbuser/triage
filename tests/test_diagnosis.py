from triage.diagnosis import check_citations, cited_ids


def test_every_claim_needs_known_evidence():
    known = {"E1", "E2", "E3"}
    good = {"claims": [{"text": "a", "evidence": ["E1"]}, {"text": "b", "evidence": ["E2", "E3"]}]}
    assert check_citations(good, known) == []
    assert cited_ids(good) == ["E1", "E2", "E3"]

    uncited = {"claims": [{"text": "a", "evidence": []}]}
    assert any("cites no evidence" in p for p in check_citations(uncited, known))

    unknown = {"claims": [{"text": "a", "evidence": ["E9"]}], "root_cause": "see E12"}
    problems = check_citations(unknown, known)
    assert any("E9" in p for p in problems) and any("E12" in p for p in problems)

    assert check_citations({"claims": []}, known)
