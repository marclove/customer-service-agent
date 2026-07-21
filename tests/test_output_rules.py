from csagent.guardrails.output_rules import run_output_rules
from csagent.models import Citation

CITED = [Citation(marker="[1]", source_type="kb", source_id="returns-policy#0", snippet="s")]
GOOD = ("Sorry about the wait. Your return is within our 30-day window [1], so "
        "I've included the next steps below. You'll get a prepaid label by email "
        "within one business day. — The Aurelia Home Support Team. ")


def by_name(results):
    return {r.name: r for r in results}


def test_good_draft_passes_all_rules():
    results = by_name(run_output_rules(GOOD, CITED, "en"))
    assert all(r.passed for r in results.values()), results


def test_missing_citations_fails():
    r = by_name(run_output_rules("A fine draft with no markers at all, " * 3, [], "en"))
    assert not r["citations_present"].passed


def test_promise_language_fails():
    draft = "I've issued a refund of $500 to your card [1]." + " More words here." * 10
    r = by_name(run_output_rules(draft, CITED, "en"))
    assert not r["no_promises"].passed
    assert "issued a refund" in r["no_promises"].details


def test_competitor_mention_fails():
    draft = GOOD + " You could also try West Elm."
    assert not by_name(run_output_rules(draft, CITED, "en"))["no_competitors"].passed


def test_length_bounds():
    assert not by_name(run_output_rules("Too short [1].", CITED, "en"))["length_bounds"].passed
    assert not by_name(run_output_rules("word [1] " + "pad " * 900, CITED, "en"))["length_bounds"].passed


def test_non_english_inquiry_flags_language_match():
    r = by_name(run_output_rules(GOOD, CITED, "fr"))
    assert not r["language_match"].passed
    assert "fr" in r["language_match"].details
