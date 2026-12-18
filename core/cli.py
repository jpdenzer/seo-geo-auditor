"""Command line audit: python -m core.cli example.com --out reports/"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core.config import load_config, safe_error
from core.net import UnsafeURLError
from core.pipeline import AuditError, Options, run_audit
from core.storage import Storage
from reporting.export import audit_json, findings_csv
from reporting.html_generator import generate_html
from reporting.pdf_generator import generate_pdf


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit a website and write its reports.")
    parser.add_argument("url")
    parser.add_argument("--max-pages", type=int)
    parser.add_argument("--out", default="reports", help="folder for the report files")
    parser.add_argument("--no-render", action="store_true", help="skip browser checks and the PDF")
    parser.add_argument("--fresh", action="store_true", help="ignore cached responses")
    args = parser.parse_args()

    config = load_config()
    storage = Storage(config)
    try:
        audit = run_audit(args.url, config,
                          Options(max_pages=args.max_pages, render=not args.no_render, fresh=args.fresh), storage,
                          lambda share, text: print(f"{share:4.0%} {text}", file=sys.stderr))
    except (UnsafeURLError, AuditError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    folder = Path(args.out)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{audit['host']}-{audit['created_at'][:10]}"
    files = {"html": generate_html(audit).encode(), "csv": findings_csv(audit),
             "json": audit_json(audit, storage.raw_responses(audit["id"]))}
    if not args.no_render:
        try:
            files["pdf"] = generate_pdf(audit)
        except Exception as error:
            print(f"The PDF was not created: {safe_error(error)}", file=sys.stderr)
    for extension, content in files.items():
        path = folder / f"{name}.{extension}"
        path.write_bytes(content)
        print(path)
    overall = audit["scores"]["overall"]
    print(f"Overall score: {overall if overall is not None else 'not tested'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
