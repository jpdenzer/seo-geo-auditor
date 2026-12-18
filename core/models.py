"""The audit data model."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

PASS, WARNING, FAIL, NOT_TESTED = "Pass", "Warning", "Fail", "Not Tested"
STATUSES = (FAIL, WARNING, PASS, NOT_TESTED)

MEASURED = "measured"    # observed directly, or returned by a named API
ESTIMATED = "estimated"  # produced by a heuristic; a person should judge it

CATEGORIES = {
    "technical_seo": "Technical SEO",
    "technical_geo": "Technical GEO",
    "performance": "Performance",
    "search_visibility": "Google visibility",
    "ai_visibility": "AI visibility",
}


@dataclass
class Finding:
    id: str
    category: str
    group: str
    title: str
    status: str
    evidence: str
    recommendation: str = ""
    basis: str = MEASURED
    urls: list[str] = field(default_factory=list)  # affected pages or resources
    score: float | None = None     # measured 0-100 value; overrides status credit
    affected_ratio: float = 1.0    # share of the pages checked that are affected

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"Unknown status: {self.status}")
        if not self.evidence.strip():
            raise ValueError(f"Finding {self.id} has no evidence")
        if self.status == NOT_TESTED:
            self.score = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def not_tested(id: str, category: str, group: str, title: str, reason: str, how: str = "") -> Finding:
    return Finding(id, category, group, title, NOT_TESTED, reason, how)


def ratio_finding(
    id: str, category: str, group: str, title: str, bad: list[str], total: int, *,
    noun: str, fail_ratio: float, detail: str = "", recommendation: str = "",
    basis: str = MEASURED, unit: str = "pages", max_status: str = FAIL,
) -> Finding:
    """Judge a per-page check by the share of pages affected."""
    if total == 0:
        return not_tested(id, category, group, title, f"No {unit} were available for this check.")
    if not bad:
        return Finding(id, category, group, title, PASS, f"0 of {total} {unit} {noun}.", basis=basis)
    ratio = min(1.0, len(bad) / total)
    status = FAIL if ratio > fail_ratio and max_status == FAIL else WARNING
    evidence = f"{len(bad)} of {total} {unit} {noun}."
    if detail:
        evidence += f" {detail}"
    return Finding(id, category, group, title, status, evidence, recommendation,
                   basis=basis, urls=bad, affected_ratio=ratio)
