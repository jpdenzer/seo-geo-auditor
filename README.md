# SEO & GEO Visibility Auditor

Checks how well search engines and AI assistants can find, read and cite a public website. (GEO stands for generative engine optimization.) You enter a URL and get scores, evidence for every finding, a prioritized list of fixes, and reports in PDF, HTML, CSV and JSON.

The technical SEO and GEO audit needs no API keys. A check that cannot run is marked **Not Tested** and left out of the score. The tool never guesses rankings or AI mentions.

## Quick start

You need Python 3.12 or later.

```bash
python3.12 -m venv .venv          # or: uv venv --python 3.12 --seed .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium       # on a new Linux machine: playwright install --with-deps chromium
streamlit run app.py
```

Open http://localhost:8501 and enter a website. To run an audit without the dashboard:

```bash
python -m core.cli example.com --max-pages 25 --out reports
```

With Docker:

```bash
docker build -t visibility-auditor .
docker run --rm -p 127.0.0.1:8501:8501 --env-file .env -v auditor-data:/app/data visibility-auditor
```

## Optional API keys

Copy `.env.example` to `.env` and fill in the keys you have. Restart the app afterwards.

| Key | Turns on | Cost |
|---|---|---|
| `PAGESPEED_API_KEY` | Lighthouse score and Core Web Vitals | Free, with a quota |
| `SERPAPI_API_KEY` | Google positions and competing domains | Paid after a small free tier |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `PERPLEXITY_API_KEY` | Brand mentions and citations in AI answers | Paid |

Paid checks never start on their own. After an audit, open **Search and AI**, edit the suggested keywords and questions, and run the audit again from there.

## What it checks

| Category | Checks |
|---|---|
| Technical SEO | HTTPS, mixed content, robots.txt, sitemaps and their dates, status codes, missing pages that return 404, broken links and images, redirects, nofollow on internal links, canonicals, indexability, hreflang, structured data, titles, descriptions, duplicates, headings, thin content, alt text, language, link text, form labels |
| Technical GEO | robots.txt access for nine AI agents, llms.txt, Markdown versions for AI agents, raw versus rendered text, semantic HTML, extractability, authors, dates, entity markup, about, contact and privacy pages, citation readiness |
| Performance | Response time, HTML size, home page weight, minified scripts and styles, Lighthouse score, Core Web Vitals |
| Google visibility | Organic position for each keyword, competing domains |
| AI visibility | Brand mentions, citations, cited sites, recommended names, with raw responses, sources, model versions and times |

## Scoring

- A Pass earns 100 points, a Warning 50 and a Fail 0. Checks with their own 0–100 value, such as Lighthouse, use that value.
- A category score is the weighted average of its tested checks. The overall score is the weighted average of the tested categories.
- Scores are only comparable between audits that tested the same categories with the same page limit. The History tab warns you when they did not.
- Each finding is labeled **measured** (observed directly or returned by a named service) or **estimated** (a rule of thumb that needs human judgment).

All weights, thresholds, AI agents and model names are in [config.yaml](config.yaml).

## Security

- Only public addresses on ports 80 and 443 can be requested. The address is checked at connection time and on every redirect, which also stops DNS rebinding.
- The headless browser has no network access of its own. Every request it makes goes through the same checks.
- The crawler obeys robots.txt and `Crawl-delay`, and waits between requests to the same host.
- API keys are read from the environment and removed from errors, saved audits and reports.
- The app has **no login**. It listens on your own computer only. Put authentication in front of it before you expose it, because any visitor could spend your API quota and read saved audits.

## Limitations

- **Sampling.** An audit covers up to `max_pages` pages (25 by default) and a limited number of links. Reports state what was left out.
- **AI crawler access** is read from robots.txt. Blocking by a firewall or CDN is not detected, because testing it would mean sending requests that pretend to be GPTBot or ClaudeBot.
- **Links.** Sites that refuse automated requests, and sites whose robots.txt disallows them, are reported as "could not be verified", not as broken. This includes most social networks.
- **Response time** is measured from your computer, not from your visitors' locations. Use Core Web Vitals for real visits.
- **Home page weight** counts what loads without scrolling. Requests other than GET are not sent.
- **Keyword and question suggestions** come from the site's own wording. They carry no search volume, so review them before paying for checks.
- **Search and AI results vary** by place, time and user. One run is a sample.
- **Names recommended by AI** are recognized by formatting, and the list can contain names that are not competitors.
- **JavaScript sites.** Links that exist only after JavaScript runs are not crawled.
- **Not yet verified live.** The PageSpeed, SerpAPI, Anthropic, OpenAI and Perplexity integrations are tested against simulated responses only. DataForSEO is not supported.
- The Docker image has not been built or tested yet.

## Tests

```bash
pytest                    # everything; no network or API keys needed
pytest -m "not browser"   # without Chromium
```

## License

MIT. See [LICENSE](LICENSE).
