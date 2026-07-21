from unittest.mock import patch

from csagent.guardrails.judge import judge_tone


def test_tone_pass():
    with patch("csagent.guardrails.judge.converse_json", return_value={"score": 0.9, "issues": []}):
        r = judge_tone("Sorry about the wait — here's what happens next.")
    assert r.name == "tone" and r.passed and r.score == 0.9


def test_tone_fail_lists_issues():
    with patch("csagent.guardrails.judge.converse_json",
               return_value={"score": 0.3, "issues": ["corporate phrasing"]}):
        r = judge_tone("We apologize for the inconvenience caused.")
    assert not r.passed and "corporate phrasing" in r.details


def test_tone_judge_error_flags():
    with patch("csagent.guardrails.judge.converse_json", side_effect=ValueError("boom")):
        r = judge_tone("x")
    assert not r.passed and "judge error" in r.details
