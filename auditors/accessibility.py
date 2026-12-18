"""Accessibility checks that also help search engines understand pages."""

from __future__ import annotations

from auditors.crawler import Site, squash
from core.models import WARNING, Finding, not_tested, ratio_finding

CAT, GROUP = "technical_seo", "Accessibility"
VAGUE = {"click here", "here", "read more", "more", "learn more", "link", "this", "continue reading"}


def _has_name(tag) -> bool:
    if squash(tag.get_text(" ")) or tag.get("aria-label") or tag.get("aria-labelledby") or tag.get("title"):
        return True
    return any(squash(img.get("alt") or "") for img in tag.find_all("img")) or bool(tag.select_one("svg title"))


def audit(site: Site, config: dict) -> list[Finding]:
    fail_ratio = config["scoring"]["fail_ratio"]
    pages = site.pages
    images, missing = {}, {}
    for page in pages:
        for img in page.soup.find_all("img"):
            source = img.get("src") or img.get("data-src") or "(inline image)"
            if img.get("aria-hidden") == "true" or img.get("role") == "presentation":
                continue
            images[source[:300]] = page.url
            if img.get("alt") is None:  # alt="" correctly marks a decorative image
                missing[source[:300]] = page.url
    if images:
        example = f"Example: {next(iter(missing))[:150]} on {next(iter(missing.values()))}." if missing else ""
        alt = ratio_finding("image_alt", CAT, GROUP, "Image alt text", list(missing), len(images),
                            unit="distinct images", noun="have no alt attribute", detail=example,
                            fail_ratio=fail_ratio,
                            recommendation='Describe each informative image in its alt text. Use alt="" for '
                                           "decorative images.")
    else:
        alt = not_tested("image_alt", CAT, GROUP, "Image alt text", "The crawled pages contain no images.")

    no_lang = [p.url for p in pages if not (p.soup.html and (p.soup.html.get("lang") or "").strip())]
    lang = ratio_finding("html_lang", CAT, GROUP, "Page language", no_lang, len(pages),
                         noun="do not declare a language", fail_ratio=fail_ratio,
                         recommendation='Add a lang attribute, for example <html lang="en">.')

    vague, example = [], ""
    for page in pages:
        for tag in page.soup.find_all("a", href=True):
            text = squash(tag.get_text(" ")).lower().strip(" .»›→…")
            label = tag.get("aria-label")
            if not _has_name(tag) or (text in VAGUE and not label):
                vague.append(page.url)
                example = example or (f"Example: “{text}” links to {tag['href'][:120]}." if text
                                      else f"Example: a link to {tag['href'][:120]} has no text.")
                break
    link = ratio_finding("link_text", CAT, GROUP, "Link text", vague, len(pages),
                         noun="have links with empty or vague text", detail=example, fail_ratio=fail_ratio,
                         max_status=WARNING, recommendation="Use link text that names the destination.")

    with_fields, unlabeled = 0, []
    for page in pages:
        fields = [f for f in page.soup.select("input, select, textarea")
                  if (f.get("type") or "").lower() not in ("hidden", "submit", "button", "image", "reset")]
        if not fields:
            continue
        with_fields += 1
        targets = {label.get("for") for label in page.soup.find_all("label")}
        if any(not (f.get("aria-label") or f.get("aria-labelledby") or f.get("title")
                    or (f.get("id") and f["id"] in targets) or f.find_parent("label")) for f in fields):
            unlabeled.append(page.url)
    forms = (ratio_finding("form_labels", CAT, GROUP, "Form labels", unlabeled, with_fields,
                           unit="pages with form fields", noun="have a field without a label",
                           fail_ratio=fail_ratio, max_status=WARNING,
                           recommendation="Connect a <label> to every field.")
             if with_fields else
             not_tested("form_labels", CAT, GROUP, "Form labels", "The crawled pages contain no form fields."))
    return [alt, lang, link, forms]
