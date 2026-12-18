"""Google visibility: keyword suggestions and measured positions through SerpAPI."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone

import httpx

from auditors.crawler import Site, bare_host
from core.config import api_key, safe_error
from core.models import FAIL, PASS, WARNING, Finding, not_tested

CAT, GROUP = "search_visibility", "Google positions"
SERPAPI_URL = "https://serpapi.com/search.json"
STOPWORDS = set("""a about above after again all also am an and any are as at be because been before being below
between both but by can come could did do does doing down during each few find for from further get go had has have
having he her here hers him his how i if in into is it its just let like ll make may me more most my new no nor not
now of off on once one only or other our out over own page per re read s same see she should so some such t than that
the their them then there these they this those through to too two under until up us use using ve very was way we were
what when where which while who whom why will with would you your archives archive category categories tag tags post
posts home menu search skip content comment comments reply leave blog contact welcome website site uncategorized
january february march april may june july august september october november december previous next older newer""".split())
EMAIL = re.compile(r"\S+@\S+\.\S+")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def detect_brand(site: Site) -> str:
    """Best guess at the brand name, for a person to confirm."""
    home = site.home
    fallback = site.host.split(".")[0]
    if not home:
        return fallback
    candidates = [home.meta("og:site_name")]
    for wanted in ("WebSite", "Organization", "Person"):
        for node in home.json_ld[0]:
            kind = node.get("@type")
            if wanted in (kind if isinstance(kind, list) else [kind]) and isinstance(node.get("name"), str):
                candidates.append(node["name"])
    candidates += re.split(r"\s+[-–—|•:]\s+", home.title)
    return next((c.strip() for c in candidates if c and 2 <= len(c.strip()) <= 60 and not EMAIL.search(c)), fallback)


def suggest_keywords(site: Site, brand: str, limit: int = 10) -> list[str]:
    """Phrases that recur in titles, headings and descriptions. No search volume is implied."""
    brand_words = set(re.findall(r"[^\W_]+", brand.lower()))
    scores: Counter[str] = Counter()
    for page in site.indexable:
        seen: Counter[str] = Counter()
        fields = [(page.title, 3), (page.meta("description"), 2)]
        fields += [(text, 3 if level == 1 else 1) for level, text in page.headings if level <= 3]
        for text, weight in fields:
            for part in re.split(r"[^\w\s'’-]|\s[-–—]\s", text.lower()):  # phrases do not cross punctuation
                words = re.findall(r"[^\W_][\w'’-]*", part)
                for size in (2, 3):
                    for i in range(len(words) - size + 1):
                        phrase = words[i:i + size]
                        if (any(len(w) < 2 or w in STOPWORDS or w.isdigit() for w in phrase)
                                or set(phrase) & brand_words or len(set(phrase)) < size):
                            continue
                        key = " ".join(phrase)
                        seen[key] = max(seen[key], weight * (1.2 if size == 3 else 1))
        scores.update(seen)
    chosen: list[str] = []
    for phrase, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0])):
        if not any(phrase in other or other in phrase for other in chosen):
            chosen.append(phrase)
        if len(chosen) == limit - 1:
            break
    return [brand.lower(), *chosen]


def _search(keyword: str, page: int, options: dict, key: str, cache) -> dict:
    params = {"engine": "google", "q": keyword, "gl": options["country"], "hl": options["language"],
              "start": page * 10}
    if options.get("location"):
        params["location"] = options["location"]
    cache_key = "serpapi " + repr(sorted(params.items()))
    data = cache.get(cache_key) if cache else None
    if data is None:
        response = httpx.get(SERPAPI_URL, params={**params, "api_key": key}, timeout=60)
        if response.status_code >= 400:
            try:
                reason = response.json().get("error", "")
            except ValueError:
                reason = ""
            raise RuntimeError(f"SerpAPI returned status {response.status_code}. {reason}")
        data = response.json()
        error = data.get("error", "")
        if error and "hasn't returned any results" not in error:
            raise RuntimeError(f"SerpAPI error: {error}")
        data["_requested_at"] = now()
        if cache:
            cache.put(cache_key, data)
    return data


def parse_results(pages: list[dict]) -> list[dict]:
    """Organic results in order, numbered across pages."""
    results = []
    for data in pages:
        for item in data.get("organic_results") or []:
            if item.get("link"):
                results.append({"position": len(results) + 1, "url": item["link"],
                                "domain": bare_host(item["link"]), "title": item.get("title", "")})
    return results


def position_score(position: int | None, config: dict) -> float:
    for rule in config["scoring"]["position_points"]:
        if position and position <= rule["max_position"]:
            return rule["points"]
    return 0


def audit(site: Site, config: dict, keywords: list[str], enabled: bool,
          cache=None) -> tuple[list[Finding], dict, list[dict]]:
    """Return (findings, data for the dashboard, raw responses)."""
    options = config["search_visibility"]
    keywords = list(dict.fromkeys(k.strip() for k in keywords if k.strip()))[:options["max_keywords"]]
    data = {"keywords": keywords, "results": [], "competitors": [], "country": options["country"],
            "language": options["language"], "location": options.get("location", "")}
    key = api_key("SERPAPI_API_KEY")
    args = ("google_positions", CAT, GROUP, "Google search positions")
    if not enabled or not key or not keywords:
        reason = ("No Google searches were requested for this audit." if not enabled
                  else "SERPAPI_API_KEY is not set." if not key else "No target keywords were given.")
        return [not_tested(*args, reason, "Set SERPAPI_API_KEY in .env, choose keywords, and turn on "
                                          "Google position checks.")], data, []
    findings, raw = [], []
    domains: Counter[str] = Counter()
    for index, keyword in enumerate(keywords):
        finding_args = (f"google_position_{index + 1}", CAT, GROUP, f"Position for “{keyword}”")
        pages: list[dict] = []
        try:
            for number in range(options["result_pages"]):
                page = _search(keyword, number, options, key, cache)
                pages.append(page)
                raw.append({"kind": "search", "provider": "SerpAPI (Google)", "model": None, "query": keyword,
                            "requested_at": page.get("_requested_at", now()), "raw": page,
                            "source_urls": [r["url"] for r in parse_results([page])]})
                if not page.get("organic_results"):
                    break
        except (httpx.HTTPError, RuntimeError, ValueError) as error:
            findings.append(not_tested(*finding_args, f"The search failed: {safe_error(error)}"))
            data["results"].append({"keyword": keyword, "position": None, "url": "", "checked": 0, "tested": False})
            continue
        results = parse_results(pages)
        mine = next((r for r in results if r["domain"] == site.host), None)
        position = mine["position"] if mine else None
        domains.update({r["domain"] for r in results[:10] if r["domain"] != site.host})
        data["results"].append({"keyword": keyword, "position": position, "url": mine["url"] if mine else "",
                                "checked": len(results), "tested": True, "top": results[:10],
                                "requested_at": pages[0].get("_requested_at", "")})
        points = position_score(position, config)
        findings.append(Finding(
            *finding_args, PASS if points >= 70 else WARNING if points > 0 else FAIL,
            (f"Organic position {position}: {mine['url']}" if mine
             else f"{site.host} is not among the first {len(results)} organic results")
            + f" (SerpAPI, country {options['country']}, language {options['language']}, "
              f"{pages[0].get('_requested_at', '')}).",
            "" if points >= 70 else "Improve or create a page that answers this search, and link to it internally.",
            score=points))
    tested = sum(r["tested"] for r in data["results"])
    data["competitors"] = [{"domain": d, "keywords": n, "share": n / tested} for d, n in domains.most_common(10)]
    return findings, data, raw
