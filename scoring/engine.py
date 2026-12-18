"""Transparent scoring: every number can be recomputed from the findings and config.yaml."""

from __future__ import annotations

from core.models import CATEGORIES, FAIL, NOT_TESTED, PASS, WARNING


def check_weight(finding: dict, config: dict) -> float:
    scoring = config["scoring"]
    return scoring["check_weights"].get(finding["id"], scoring["default_check_weight"])


def credit(finding: dict, config: dict) -> float:
    """Points from 0 to 100 earned by one tested check."""
    if finding["score"] is not None:
        return finding["score"]
    points = config["scoring"]["status_credit"]
    return {PASS: points["pass"], WARNING: points["warning"], FAIL: points["fail"]}[finding["status"]]


def score_audit(findings: list[dict], config: dict) -> dict:
    """Weighted averages. Not Tested checks and empty categories are left out, not counted as zero."""
    categories = {}
    for category, label in CATEGORIES.items():
        group = [f for f in findings if f["category"] == category]
        tested = [f for f in group if f["status"] != NOT_TESTED]
        weight = sum(check_weight(f, config) for f in tested)
        total = sum(check_weight(f, config) for f in group)
        score = sum(check_weight(f, config) * credit(f, config) for f in tested) / weight if weight else None
        categories[category] = {
            "label": label, "score": None if score is None else round(score, 1),
            "coverage": round(weight / total, 3) if total else 0.0,
            "weight": config["scoring"]["category_weights"][category],
            "counts": {s: sum(f["status"] == s for f in group) for s in (PASS, WARNING, FAIL, NOT_TESTED)}}
    scored = [c for c in categories.values() if c["score"] is not None]
    weight = sum(c["weight"] for c in scored)
    return {
        "overall": round(sum(c["score"] * c["weight"] for c in scored) / weight, 1) if weight else None,
        "included": [c["label"] for c in scored],
        "excluded": [c["label"] for c in categories.values() if c["score"] is None],
        "categories": categories}


def recommendations(findings: list[dict], config: dict) -> list[dict]:
    """Failing checks, ordered by how much each one costs the overall score."""
    weights = config["scoring"]["category_weights"]
    totals: dict[str, float] = {}
    for f in findings:
        if f["status"] != NOT_TESTED:
            totals[f["category"]] = totals.get(f["category"], 0) + check_weight(f, config)
    active = sum(weights[c] for c in totals)
    items = []
    for f in findings:
        if f["status"] not in (WARNING, FAIL) or not f["recommendation"]:
            continue
        gain = ((100 - credit(f, config)) * check_weight(f, config) / totals[f["category"]]
                * weights[f["category"]] / active)
        priority = "High" if gain >= 1.5 else "Medium" if gain >= 0.75 else "Low"
        items.append({"priority": priority, "title": f["title"], "category": CATEGORIES[f["category"]],
                      "action": f["recommendation"], "evidence": f["evidence"], "gain": round(gain, 1),
                      "finding_id": f["id"], "affected": len(f["urls"])})
    return sorted(items, key=lambda i: -i["gain"])


def compare(old: dict, new: dict) -> dict:
    """Differences between two saved audits of one site."""
    before = {f["id"]: f for f in old["findings"]}
    rank = {FAIL: 0, WARNING: 1, PASS: 2}
    changes = []
    for f in new["findings"]:
        was = before.get(f["id"])
        # Keyword checks are numbered, so also require the same title.
        if was and was["title"] == f["title"] and was["status"] != f["status"] \
                and NOT_TESTED not in (was["status"], f["status"]):
            changes.append({"title": f["title"], "category": CATEGORIES[f["category"]], "before": was["status"],
                            "after": f["status"],
                            "change": "Improved" if rank[f["status"]] > rank[was["status"]] else "Declined"})
    deltas = {}
    for key, category in new["scores"]["categories"].items():
        previous = old["scores"]["categories"].get(key, {}).get("score")
        deltas[key] = (None if previous is None or category["score"] is None
                       else round(category["score"] - previous, 1))
    return {"changes": changes, "deltas": deltas,
            "same_scope": (old["scores"]["included"] == new["scores"]["included"]
                           and old["settings"]["max_pages"] == new["settings"]["max_pages"])}
