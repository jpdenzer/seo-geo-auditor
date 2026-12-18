"""AI visibility: discovery questions, and measured mentions and citations in AI answers."""

from __future__ import annotations

import re
from collections import Counter

import httpx

from auditors.crawler import Site, bare_host
from auditors.search_visibility import now, suggest_keywords
from core.config import api_key, safe_error
from core.models import FAIL, PASS, WARNING, Finding, not_tested

CAT, GROUP = "ai_visibility", "AI answers"


def suggest_questions(site: Site, brand: str, limit: int = 6) -> list[str]:
    """Starting points for a person to edit. Most leave out the brand, so mentions are earned."""
    topics = [k for k in suggest_keywords(site, brand, limit=limit + 4) if k != brand.lower()]
    patterns = ("What are the best websites about {}?", "Where can I learn more about {}?",
                "Who writes about {}?", "What should I know about {}?",
                "Which people or organizations are known for {}?")
    questions = [p.format(t) for p, t in zip(patterns, topics)]
    return (questions + [f"What is {brand} known for?"])[-limit:]


def is_branded(question: str, brand: str, host: str) -> bool:
    return mentions(question, brand) or host in question.lower()


def mentions(text: str, name: str) -> bool:
    return bool(name) and bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I))


# --- Providers. Each returns {"text", "model", "sources", "raw"}; "sources" are cited URLs. ---

def _ask_anthropic(question: str, options: dict, model: str, key: str) -> dict:
    import anthropic

    client = anthropic.Anthropic(api_key=key, timeout=180)
    request = {
        "model": model, "max_tokens": options["max_output_tokens"],
        "output_config": {"effort": "medium"},
        "tools": [{"type": "web_search_20260318", "name": "web_search", "allowed_callers": ["direct"],
                   "max_uses": options["max_searches_per_question"]}],
    }
    messages = [{"role": "user", "content": question}]
    response = client.messages.create(**request, messages=messages)
    parts = [response]
    for _ in range(4):  # long searches pause; send the turn back to resume it
        if response.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": response.content})
        response = client.messages.create(**request, messages=messages)
        parts.append(response)
    if response.stop_reason in ("refusal", "pause_turn"):
        raise RuntimeError(f"The model did not finish an answer (stop reason: {response.stop_reason})")
    text, sources = "", []
    for part in parts:
        for block in part.content:
            if block.type == "text":
                text += block.text
                sources += [c.url for c in block.citations or [] if getattr(c, "url", None)]
    return {"text": text, "model": response.model, "sources": sources,
            "raw": [p.to_dict(mode="json") for p in parts]}


def _post(url: str, key: str, body: dict) -> dict:
    response = httpx.post(url, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=180)
    if response.status_code >= 400:
        raise RuntimeError(f"The provider returned status {response.status_code}: {response.text[:200]}")
    return response.json()


def parse_openai(data: dict) -> dict:
    text, sources = "", []
    for item in data.get("output") or []:
        for content in (item.get("content") or []) if item.get("type") == "message" else []:
            if content.get("type") == "output_text":
                text += content.get("text", "")
                sources += [a["url"] for a in content.get("annotations") or []
                            if a.get("type") == "url_citation" and a.get("url")]
    return {"text": text, "model": data.get("model", ""), "sources": sources, "raw": data}


def _ask_openai(question: str, options: dict, model: str, key: str) -> dict:
    return parse_openai(_post("https://api.openai.com/v1/responses", key, {
        "model": model, "input": question, "tools": [{"type": "web_search"}],
        "max_output_tokens": options["max_output_tokens"]}))


def parse_perplexity(data: dict) -> dict:
    choices = data.get("choices") or [{}]
    sources = [r["url"] for r in data.get("search_results") or [] if r.get("url")] or data.get("citations") or []
    return {"text": (choices[0].get("message") or {}).get("content") or "", "model": data.get("model", ""),
            "sources": list(sources), "raw": data}


def _ask_perplexity(question: str, options: dict, model: str, key: str) -> dict:
    return parse_perplexity(_post("https://api.perplexity.ai/chat/completions", key, {
        "model": model, "messages": [{"role": "user", "content": question}]}))


ASK = {"anthropic": _ask_anthropic, "openai": _ask_openai, "perplexity": _ask_perplexity}


def available_providers(config: dict) -> dict[str, str]:
    """Configured providers with a key: {id: label}."""
    return {name: p["label"] for name, p in config["ai_visibility"]["providers"].items()
            if name in ASK and api_key(p["key_env"])}


def suggested_names(text: str) -> list[str]:
    """Names an answer puts in bold or at the start of list items. A heuristic."""
    found = re.findall(r"\*\*([^*\n]{2,60})\*\*", text)
    found += re.findall(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+([A-Z][\w&.'’-]*(?:\s+[A-Z][\w&.'’-]*){0,4})\s*(?:[-–—:(]|$)", text)
    names = (re.sub(r"\[|\]|\(.*", "", n).strip(" :.,") for n in found)
    return [n for n in dict.fromkeys(names) if n[:1].isupper() and 1 <= len(n.split()) <= 5]


def audit(site: Site, config: dict, brand: str, questions: list[str], providers: list[str],
          competitors: list[str], cache=None, progress=lambda text: None) -> tuple[list[Finding], dict, list[dict]]:
    """Return (findings, data for the dashboard, raw responses)."""
    options = config["ai_visibility"]
    questions = list(dict.fromkeys(q.strip() for q in questions if q.strip()))[:options["max_questions"]]
    data = {"brand": brand, "questions": questions, "answers": [], "errors": [], "named": [],
            "cited_domains": [], "competitor_mentions": []}
    usable = [p for p in providers if p in available_providers(config)]
    pairs = (("ai_mentions", "Brand mentions in AI answers"), ("ai_citations", "Citations of this site in AI answers"))
    if not usable or not questions:
        reason = ("No AI provider was selected, or its API key is not set." if not usable
                  else "No discovery questions were given.")
        return [not_tested(id, CAT, GROUP, title, reason,
                           "Add a provider key to .env and select that provider for the audit.")
                for id, title in pairs], data, []

    raw = []
    for provider in usable:
        settings = options["providers"][provider]
        for question in questions:
            progress(f"Asking {settings['label']}: {question}")
            cache_key = f"ai {provider} {settings['model']} {question}"
            answer = cache.get(cache_key) if cache else None
            if answer is None:
                try:
                    answer = ASK[provider](question, options, settings["model"], api_key(settings["key_env"]))
                    if not answer["text"].strip():
                        raise RuntimeError("The answer was empty")
                except Exception as error:  # one failed call must not lose the audit
                    data["errors"].append({"provider": settings["label"], "question": question,
                                           "error": safe_error(error)})
                    continue
                answer["requested_at"] = now()
                if cache:
                    cache.put(cache_key, answer)
            sources = list(dict.fromkeys(answer["sources"]))
            raw.append({"kind": "ai", "provider": settings["label"], "model": answer["model"], "query": question,
                        "requested_at": answer["requested_at"], "source_urls": sources, "raw": answer["raw"]})
            data["answers"].append({
                "provider": settings["label"], "model": answer["model"], "question": question,
                "requested_at": answer["requested_at"], "text": answer["text"], "sources": sources,
                "branded": is_branded(question, brand, site.host),
                "mentioned": mentions(answer["text"], brand),
                "cited": any(bare_host(u) == site.host for u in sources),
                "competitors": [c for c in competitors if mentions(answer["text"], c)],
                "named": [n for n in suggested_names(answer["text"]) if not mentions(n, brand)]})
    return _summarize(site, data, competitors, pairs), data, raw


def _summarize(site: Site, data: dict, competitors: list[str], pairs) -> list[Finding]:
    answers = data["answers"]
    data["named"] = Counter(n for a in answers for n in a["named"]).most_common(15)
    data["cited_domains"] = Counter(
        d for a in answers for d in {bare_host(u) for u in a["sources"]} if d and d != site.host).most_common(15)
    data["competitor_mentions"] = [(c, sum(c in a["competitors"] for a in answers)) for c in competitors]
    # A question that names the brand all but guarantees a mention, so it is not scored.
    scored = [a for a in answers if not a["branded"]]
    failed = f" {len(data['errors'])} request(s) failed and are not counted." if data["errors"] else ""
    if not scored:
        reason = ("No usable answers to questions that leave out the brand name." + failed
                  + (f" First error: {data['errors'][0]['error']}" if data["errors"] else ""))
        return [not_tested(id, CAT, GROUP, title, reason) for id, title in pairs]
    models = ", ".join(sorted({f"{a['provider']} ({a['model']})" for a in scored}))
    findings = []
    for (id, title), field, verb, advice in zip(
            pairs, ("mentioned", "cited"), (f"mention “{data['brand']}”", f"cite {site.host}"),
            ("Publish clear, specific pages that answer these questions, and earn coverage on the sites listed as sources.",
             "Make the relevant pages easy to quote: direct answers, sources, dates and a named author.")):
        hits = sum(a[field] for a in scored)
        rate = 100 * hits / len(scored)
        findings.append(Finding(
            id, CAT, GROUP, title, PASS if rate >= 50 else WARNING if rate > 0 else FAIL,
            f"{hits} of {len(scored)} answers to questions without the brand name {verb}. Models: {models}.{failed}",
            "" if rate >= 50 else advice, score=round(rate, 1)))
    return findings
