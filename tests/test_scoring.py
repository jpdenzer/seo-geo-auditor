import pytest

from core.models import FAIL, NOT_TESTED, PASS, WARNING, Finding, not_tested, ratio_finding
from scoring.engine import compare, recommendations, score_audit


def finding(id, status, category="technical_seo", score=None):
    return Finding(id, category, "G", id, status, "evidence", "advice", score=score).to_dict()


def test_weighted_average(config):
    config["scoring"]["check_weights"] = {"a": 3, "b": 1}
    scores = score_audit([finding("a", PASS), finding("b", FAIL)], config)
    assert scores["categories"]["technical_seo"]["score"] == 75 and scores["overall"] == 75


def test_not_tested_is_left_out_instead_of_counted_as_zero(config):
    scores = score_audit([finding("a", PASS), finding("b", NOT_TESTED),
                          finding("c", NOT_TESTED, "ai_visibility")], config)
    assert scores["overall"] == 100 and scores["categories"]["technical_seo"]["coverage"] == 0.5
    assert "AI visibility" in scores["excluded"]


def test_measured_value_replaces_status_credit(config):
    scores = score_audit([finding("a", WARNING, "performance", 83)], config)
    assert scores["categories"]["performance"]["score"] == 83


def test_nothing_tested_gives_no_score(config):
    assert score_audit([finding("a", NOT_TESTED)], config)["overall"] is None


def test_gain_equals_the_real_change_in_score(config):
    before = [finding("a", FAIL), finding("b", PASS), finding("c", WARNING, "technical_geo")]
    gain = {r["finding_id"]: r["gain"] for r in recommendations(before, config)}
    after = [finding("a", PASS), *before[1:]]
    change = score_audit(after, config)["overall"] - score_audit(before, config)["overall"]
    assert gain["a"] == pytest.approx(change, abs=0.15)


def test_compare(config):
    def audit(status):
        findings = [finding("a", status)]
        return {"findings": findings, "scores": score_audit(findings, config), "settings": {"max_pages": 5}}

    result = compare(audit(FAIL), audit(PASS))
    assert result["changes"][0]["change"] == "Improved" and result["deltas"]["technical_seo"] == 100
    assert result["deltas"]["ai_visibility"] is None and result["same_scope"]


def test_findings_need_evidence():
    with pytest.raises(ValueError):
        Finding("a", "technical_seo", "G", "T", PASS, " ")


def test_ratio_finding():
    def judge(bad, total, **kwargs):
        return ratio_finding("a", "technical_seo", "G", "T", ["u"] * bad, total, noun="x", fail_ratio=0.25, **kwargs).status

    assert (judge(0, 10), judge(1, 10), judge(5, 10), judge(0, 0)) == (PASS, WARNING, FAIL, NOT_TESTED)
    assert judge(5, 10, max_status=WARNING) == WARNING
    assert not_tested("a", "technical_seo", "G", "T", "why").score is None
