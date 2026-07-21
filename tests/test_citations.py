from csagent.agent.citations import extract_citations
from csagent.models import Citation


def ev(marker, source_id):
    return Citation(marker=marker, source_type="kb", source_id=source_id, snippet="s")


EVIDENCE = [ev("[1]", "a#0"), ev("[2]", "b#0"), ev("[3]", "c#0")]


def test_extracts_only_cited_markers_in_order_of_appearance():
    draft = "Ships in 5-8 days [2]. Freight is scheduled [1]. Again [2]."
    cited = extract_citations(draft, EVIDENCE)
    assert [c.marker for c in cited] == ["[2]", "[1]"]


def test_no_markers_returns_empty():
    assert extract_citations("No citations here.", EVIDENCE) == []


def test_marker_without_evidence_is_ignored():
    assert [c.marker for c in extract_citations("Made up [9].", EVIDENCE)] == []
