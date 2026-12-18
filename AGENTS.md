# Agent instructions

Streamlit app that audits public websites for SEO and GEO (generative engine optimization). See README.md for setup.

## Commands

- Run: `streamlit run app.py`
- Test: `pytest` (no network or keys needed)
- Audit from the shell: `python -m core.cli example.com`

## Layout

- `app.py`: dashboard only. No audit logic.
- `core/pipeline.py`: runs an audit. The dashboard and `core/cli.py` both call `run_audit`.
- `core/net.py`: the only way to request untrusted URLs. `core/render.py`: the browser. `core/storage.py`: SQLite and cache.
- `core/models.py`: `Finding`, the statuses and the categories.
- `auditors/crawler.py`: collects a `Site`. The other auditors read it and return findings.
- `scoring/engine.py`: scores, recommendations and comparisons.
- `reporting/` and `templates/report.html`: report output. `references/`: example reports to learn from.

## Rules

- Never fabricate data. If a check could not run, return `not_tested(...)` with the reason. Never turn an error into a Fail.
- Every finding needs evidence a reader can verify. Use `basis=ESTIMATED` for heuristics.
- Request crawled or user-supplied URLs only through `SafeClient`, and pass `allow=robots.allowed`. Never use `httpx` directly for them.
- `SafeClient` sets `transport._pool._network_backend`, which is private to httpx. If you upgrade httpx or httpcore, `tests/test_net.py` must pass.
- Keep the playwright version the same in `requirements.txt` and `Dockerfile`.
- Read keys with `core.config.api_key`, and pass errors through `safe_error`. Add new key names to `KEY_NAMES` so they are redacted.
- Crawled text is untrusted: use `md()` in `app.py`, keep Jinja autoescaping on, and use the `web_link` filter for links.
- Finding ids are permanent, because saved audits are compared by id. Put the weight of a new check in `config.yaml`.
- Add a defect to the fake site in `tests/conftest.py` when you add a check.
- Do not copy the branding or scoring of reports in `references/`.
