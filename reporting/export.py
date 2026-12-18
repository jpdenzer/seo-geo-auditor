"""CSV and JSON exports."""

from __future__ import annotations

import json

import pandas as pd

from core.config import redact
from core.models import CATEGORIES


def _spreadsheet_safe(value):
    """Stop spreadsheets from running crawled text as a formula."""
    if isinstance(value, str) and value.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def findings_csv(audit: dict) -> bytes:
    rows = [{"id": f["id"], "category": CATEGORIES[f["category"]], "group": f["group"], "check": f["title"],
             "status": f["status"], "basis": f["basis"], "score": f["score"], "evidence": f["evidence"],
             "recommendation": f["recommendation"], "affected_urls": "\n".join(f["urls"])}
            for f in redact(audit["findings"])]
    table = pd.DataFrame([{k: _spreadsheet_safe(v) for k, v in row.items()} for row in rows])
    return table.to_csv(index=False).encode("utf-8-sig")  # the BOM lets Excel detect UTF-8


def audit_json(audit: dict, raw_responses: list[dict] | None = None) -> bytes:
    data = {**audit, "provider_responses": raw_responses or []}
    return json.dumps(redact(data), indent=2, ensure_ascii=False).encode()
