"""SEO & GEO Visibility Auditor: the Streamlit dashboard. Start with: streamlit run app.py"""

from __future__ import annotations

import re

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from auditors.ai_visibility import available_providers
from core.config import api_key, load_config, safe_error
from core.models import CATEGORIES, STATUSES
from core.net import UnsafeURLError
from core.pipeline import AuditError, Options, run_audit
from core.storage import Storage
from reporting.charts import STATUS_COLORS, STATUS_ICONS
from reporting.export import audit_json, findings_csv
from reporting.html_generator import generate_html
from reporting.pdf_generator import generate_pdf
from scoring.engine import compare

BLUE = "#257de0"
BADGES = {"Pass": "green", "Warning": "orange", "Fail": "red", "Not Tested": "gray"}
CHART = {"displayModeBar": False}

st.set_page_config(page_title="SEO & GEO Visibility Auditor", page_icon="🔎", layout="wide")


@st.cache_resource
def get_storage() -> Storage:
    return Storage(load_config())


def md(text: str) -> str:
    """Show crawled text literally: no links, images or formatting from audited sites."""
    return re.sub(r"([\\`*_{}\[\]()#+!|<>~$:])", r"\\\1", str(text))


def points(value: float | None) -> str:
    return "Not tested" if value is None else f"{value:.0f}"


def lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def start_audit(url: str, options: Options) -> None:
    bar = st.progress(0.0, "Starting")
    try:
        audit = run_audit(url, load_config(), options, get_storage(),
                          lambda share, text: bar.progress(min(share, 1.0), md(text[:150])))
    except (UnsafeURLError, AuditError) as error:
        bar.empty()
        st.error(md(safe_error(error)))
        return
    except Exception as error:
        bar.empty()
        st.error(f"The audit stopped because of an unexpected error: {md(safe_error(error))}")
        return
    st.session_state.audit_id = audit["id"]
    st.rerun()


def bar_figure(labels: list[str], values: list[float], texts: list[str], maximum: float, hover: str) -> go.Figure:
    figure = go.Figure(go.Bar(
        x=values, y=labels, orientation="h", text=texts, textposition="outside", cliponaxis=False,
        marker={"color": BLUE, "cornerradius": 4}, width=0.5, hovertemplate=hover + "<extra></extra>"))
    figure.update_layout(height=44 * len(labels) + 40, margin={"l": 0, "r": 60, "t": 8, "b": 24}, showlegend=False)
    figure.update_xaxes(range=[0, maximum], fixedrange=True, zeroline=False)
    figure.update_yaxes(autorange="reversed", fixedrange=True, ticksuffix="  ")
    return figure


def show_overview(audit: dict) -> None:
    scores = audit["scores"]
    columns = [*st.columns(3), *st.columns(3)]
    columns[0].metric("Overall", points(scores["overall"]), border=True)
    for column, category in zip(columns[1:], scores["categories"].values()):
        column.metric(category["label"], points(category["score"]), border=True,
                      help=f"Weight {category['weight']}. {category['coverage']:.0%} of its checks, by weight, were tested.")
    if scores["excluded"]:
        st.caption(f"The overall score covers {', '.join(scores['included'])}. Not tested, so left out: "
                   f"{', '.join(scores['excluded'])}.")

    left, right = st.columns(2)
    with left:
        st.subheader("Score by category")
        tested = [c for c in scores["categories"].values() if c["score"] is not None]
        st.plotly_chart(bar_figure([c["label"] for c in tested], [c["score"] for c in tested],
                                   [points(c["score"]) for c in tested], 100, "%{y}: %{x:.1f} of 100"),
                        width="stretch", config=CHART)
    with right:
        st.subheader("Checks by result")
        figure = go.Figure()
        categories = list(scores["categories"].values())
        for status in STATUSES:
            figure.add_bar(
                name=f"{STATUS_ICONS[status]} {status}", y=[c["label"] for c in categories], orientation="h",
                x=[c["counts"][status] for c in categories], width=0.5,
                text=[c["counts"][status] or "" for c in categories], textangle=0,
                marker={"color": STATUS_COLORS[status], "line": {"width": 0}},
                hovertemplate=f"%{{y}}: %{{x}} {status}<extra></extra>")
        figure.update_layout(barmode="stack", height=260, margin={"l": 0, "r": 10, "t": 8, "b": 24},
                             legend={"orientation": "h", "y": 1.15, "traceorder": "normal"})
        figure.update_yaxes(autorange="reversed", fixedrange=True, ticksuffix="  ")
        figure.update_xaxes(fixedrange=True)
        st.plotly_chart(figure, width="stretch", config=CHART)

    st.subheader("Priorities")
    if not audit["recommendations"]:
        st.write("No failing checks were found.")
        return
    st.dataframe(pd.DataFrame([{"Priority": r["priority"], "Issue": r["title"], "Category": r["category"],
                                "What to do": r["action"], "Possible gain": r["gain"]}
                               for r in audit["recommendations"]]), hide_index=True,
                 column_config={"What to do": st.column_config.TextColumn(width="large")})
    st.caption("Possible gain is how many points the overall score would rise if the check passed fully. "
               "It does not predict traffic.")


def show_findings(audit: dict) -> None:
    with st.container(horizontal=True):
        categories = st.multiselect("Category", list(CATEGORIES), format_func=CATEGORIES.get, placeholder="All")
        statuses = st.multiselect("Result", list(STATUSES), placeholder="All")
    shown = [f for f in audit["findings"] if (not categories or f["category"] in categories)
             and (not statuses or f["status"] in statuses)]
    shown.sort(key=lambda f: STATUSES.index(f["status"]))
    st.caption(f"{len(shown)} of {len(audit['findings'])} checks")
    for f in shown:
        with st.container(border=True):
            basis = "" if f["status"] == "Not Tested" else f" · {f['basis']}"
            st.markdown(f":{BADGES[f['status']]}-badge[{STATUS_ICONS[f['status']]} {f['status']}] **{md(f['title'])}** "
                        f":gray[{CATEGORIES[f['category']]} · {f['group']}{basis}]")
            st.markdown(md(f["evidence"]))
            if f["recommendation"]:
                st.markdown(f"**{'To test this' if f['status'] == 'Not Tested' else 'Fix'}:** {md(f['recommendation'])}")
            if f["urls"]:
                with st.expander(f"Affected URLs ({len(f['urls'])})"):
                    st.dataframe(pd.DataFrame({"URL": f["urls"]}), hide_index=True)


def show_visibility(audit: dict, config: dict) -> None:
    st.subheader("Measure Google and AI visibility")
    st.write("The keywords and questions below are suggestions taken from the site's own text. Edit them to match "
             "what your audience asks.")
    providers = available_providers(config)
    has_search = bool(api_key("SERPAPI_API_KEY"))
    with st.form("visibility"):
        left, right = st.columns(2)
        brand = left.text_input("Brand name to look for", audit["brand"])
        competitors = right.text_input("Competitor names to look for, separated by commas")
        keywords = left.text_area("Target keywords, one per line", "\n".join(audit["search"]["keywords"]), height=230)
        questions = right.text_area("Discovery questions, one per line", "\n".join(audit["ai"]["questions"]), height=230)
        search = left.checkbox("Check Google positions (SerpAPI)", value=has_search, disabled=not has_search,
                               help="Needs SERPAPI_API_KEY in .env.")
        chosen = right.multiselect("AI providers to ask", list(providers), default=list(providers),
                                   format_func=providers.get, disabled=not providers,
                                   help="Needs at least one provider key in .env.")
        st.caption(f"These checks use your own paid API quota: up to {config['search_visibility']['result_pages']} "
                   "searches per keyword, and one search-enabled request per question and provider. "
                   "Questions that name the brand are asked but not scored.")
        submitted = st.form_submit_button("Run the audit with these", type="primary",
                                          disabled=not (has_search or providers))
    if not (has_search or providers):
        st.info("Add a SerpAPI or AI provider key to .env and restart the app to turn on these checks.")
    if submitted:
        start_audit(audit["url"], Options(
            max_pages=audit["settings"]["max_pages"], render=audit["settings"]["rendered_pages"] > 0, brand=brand,
            keywords=lines(keywords), questions=lines(questions), check_search=search, ai_providers=chosen,
            competitors=[c.strip() for c in competitors.split(",") if c.strip()]))

    results = audit["search"]["results"]
    if results:
        st.subheader("Google positions")
        st.dataframe(pd.DataFrame([{
            "Keyword": r["keyword"], "URL": r["url"], "Results checked": r["checked"],
            "Position": ("Not tested" if not r["tested"] else str(r["position"] or "Not found"))} for r in results]),
            hide_index=True)
    answers = audit["ai"]["answers"]
    if answers:
        st.subheader("AI answers")
        for a in answers:
            label = (f"{a['provider']} · {a['question']} · {'mentioned' if a['mentioned'] else 'not mentioned'}, "
                     f"{'cited' if a['cited'] else 'not cited'}")
            with st.expander(md(label)):
                st.caption(md(f"{a['model']} · {a['requested_at']}" + (" · names the brand, not scored" if a["branded"] else "")))
                st.markdown(md(a["text"]).replace("\n", "  \n"))
                if a["sources"]:
                    st.dataframe(pd.DataFrame({"Cited sources": a["sources"]}), hide_index=True)
    for error in audit["ai"]["errors"]:
        st.warning(md(f"{error['provider']} did not answer “{error['question']}”: {error['error']}"))


def show_competitors(audit: dict) -> None:
    ranked, ai = audit["search"]["competitors"], audit["ai"]
    if not ranked and not ai["answers"]:
        st.info("Competitors appear here after you run Google position or AI checks. Nothing is estimated without them.")
        return
    if ranked:
        tested = [r for r in audit["search"]["results"] if r["tested"]]
        own = sum(1 for r in tested if r["position"] and r["position"] <= 10)
        rows = [(f"{audit['host']} (this site)", own)] + [(c["domain"], c["keywords"]) for c in ranked]
        st.subheader("Keywords in Google's top 10")
        st.plotly_chart(bar_figure([r[0] for r in rows], [r[1] for r in rows], [str(r[1]) for r in rows],
                                   max(1, len(tested)), f"%{{y}}: %{{x}} of {len(tested)} keywords"),
                        width="stretch", config=CHART)
    if ai["answers"]:
        left, right = st.columns(2)
        with left:
            st.subheader("Sites cited in AI answers")
            st.dataframe(pd.DataFrame(ai["cited_domains"], columns=["Domain", "Answers"]), hide_index=True)
            if ai["competitor_mentions"]:
                st.subheader("Your named competitors")
                st.dataframe(pd.DataFrame(ai["competitor_mentions"], columns=["Name", "Answers"]), hide_index=True)
        with right:
            st.subheader("Names recommended (estimated)")
            st.caption("Picked out by formatting, so the list can include names that are not competitors.")
            st.dataframe(pd.DataFrame(ai["named"], columns=["Name", "Answers"]), hide_index=True)


def show_history(audit: dict) -> None:
    history = get_storage().list_audits(audit["host"])
    older = [h for h in history if h["id"] < audit["id"]]
    if not older:
        st.info("Audit this site again later to see how its scores change.")
        return
    points_in_time = [h for h in reversed(history) if h["overall"] is not None]
    figure = go.Figure(go.Scatter(
        x=[h["created_at"] for h in points_in_time], y=[h["overall"] for h in points_in_time], mode="lines+markers",
        line={"color": BLUE, "width": 2}, marker={"size": 9}, hovertemplate="%{x}<br>Score %{y:.1f}<extra></extra>"))
    figure.update_layout(height=280, margin={"l": 0, "r": 10, "t": 8, "b": 24}, hovermode="x")
    figure.update_yaxes(range=[0, 105], fixedrange=True)
    st.subheader("Overall score over time")
    st.plotly_chart(figure, width="stretch", config=CHART)

    chosen = st.selectbox("Compare with", older, format_func=lambda h: f"{h['created_at'][:16].replace('T', ' ')} UTC, "
                                                                     f"score {points(h['overall'])}")
    previous = get_storage().load_audit(chosen["id"])
    difference = compare(previous, audit)
    if not difference["same_scope"]:
        st.warning("These audits tested different categories or page limits, so their scores are not directly comparable.")
    columns = st.columns(len(CATEGORIES))
    for column, (key, category) in zip(columns, audit["scores"]["categories"].items()):
        column.metric(category["label"], points(category["score"]), difference["deltas"][key])
    if difference["changes"]:
        st.dataframe(pd.DataFrame(difference["changes"]).rename(columns=str.capitalize), hide_index=True)
    else:
        st.write("No check changed its result.")


@st.cache_resource
def browser_problem() -> str:
    """Why PDFs cannot be made, or an empty string if they can."""
    try:
        from pathlib import Path

        from playwright.sync_api import sync_playwright

        from core.render import in_thread

        def find() -> str:
            with sync_playwright() as playwright:
                return playwright.chromium.executable_path
        return "" if Path(in_thread(find)).exists() else "Chromium is not installed."
    except Exception as error:
        return f"The browser could not start: {safe_error(error)}"


@st.cache_data(max_entries=5, show_spinner=False)
def saved_audit_pdf(audit_id: int) -> bytes:
    """PDF of a saved audit. Cached, so a second download is instant."""
    return generate_pdf(get_storage().load_audit(audit_id))


def report_name(audit: dict) -> str:
    return f"{audit['host']}-{audit['created_at'][:10]}"


def pdf_button(label: str, make, audit: dict, key: str, primary: bool = False) -> None:
    """A download button that builds the PDF when it is clicked."""
    problem = browser_problem()
    st.download_button(
        label, make, f"{report_name(audit)}.pdf", "application/pdf", key=key, on_click="ignore",
        type="primary" if primary else "secondary", icon=":material/picture_as_pdf:", disabled=bool(problem),
        help=(f"{problem} Run “playwright install chromium”, then restart the app." if problem
              else "The PDF takes a few seconds to create."))


def show_reports(audit: dict) -> None:
    name = report_name(audit)
    earlier = [h for h in get_storage().list_audits(audit["host"]) if h["id"] < audit["id"]]
    comparison = None
    if earlier and st.checkbox("Include changes since the previous audit"):
        previous = get_storage().load_audit(earlier[0]["id"])
        comparison = {**compare(previous, audit), "since": previous["created_at"]}
    with st.container(horizontal=True):
        st.download_button("HTML report", generate_html(audit, comparison), f"{name}.html", "text/html")
        st.download_button("Findings (CSV)", findings_csv(audit), f"{name}.csv", "text/csv")
        st.download_button("Full data (JSON)", audit_json(audit, get_storage().raw_responses(audit["id"])),
                           f"{name}.json", "application/json")
        if comparison:
            pdf_button("PDF report", lambda: generate_pdf(audit, comparison), audit, "pdf_compared")
        else:
            pdf_button("PDF report", lambda: saved_audit_pdf(audit["id"]), audit, "pdf_tab")
    st.caption("The JSON file also contains the raw search and AI responses with their sources, models and times.")
    st.subheader("Pages read")
    st.dataframe(pd.DataFrame(audit["crawl"]["pages"]), hide_index=True)


def sidebar(config: dict) -> None:
    with st.sidebar:
        st.header("New audit")
        with st.form("new_audit"):
            url = st.text_input("Website", placeholder="example.com")
            pages = st.number_input("Maximum pages", 1, 500, config["crawler"]["max_pages"])
            render = st.checkbox("Use a browser", value=True,
                                 help="Compares raw and rendered HTML, and measures the weight of the home page.")
            psi = st.checkbox("Use PageSpeed Insights", value=bool(api_key("PAGESPEED_API_KEY")),
                              disabled=not api_key("PAGESPEED_API_KEY"),
                              help="Needs a free PAGESPEED_API_KEY in .env.")
            fresh = st.checkbox("Ignore cached pages", help="Pages are otherwise reused for "
                                f"{config['cache']['ttl_seconds'] // 60} minutes.")
            submitted = st.form_submit_button("Run audit", type="primary")
        if submitted:
            start_audit(url, Options(max_pages=int(pages), render=render, use_psi=psi, fresh=fresh))
        history = get_storage().list_audits()
        if history:
            st.header("Saved audits")
            for item in history[:15]:
                label = f"{item['host']} · {item['created_at'][:10]} · {points(item['overall'])}"
                if st.button(label, key=f"open_{item['id']}", type="tertiary"):
                    st.session_state.audit_id = item["id"]
                    st.rerun()


def main() -> None:
    config = load_config()
    st.title("SEO & GEO Visibility Auditor")
    sidebar(config)
    audit_id = st.session_state.get("audit_id")
    audit = get_storage().load_audit(audit_id) if audit_id else None
    if not audit:
        st.write("Enter a public website in the sidebar to check how well search engines and AI assistants can find, "
                 "read and cite it. The technical audit needs no API keys.")
        return
    st.markdown(f"**{md(audit['url'])}** :gray[{audit['created_at'][:16].replace('T', ' ')} UTC · "
                f"{audit['crawl']['pages_read']} pages read]")
    with st.container(horizontal=True):
        pdf_button("Download PDF report", lambda: saved_audit_pdf(audit["id"]), audit, "pdf_top", primary=True)
        st.download_button("Download HTML report", generate_html(audit), f"{report_name(audit)}.html", "text/html",
                           key="html_top", on_click="ignore", icon=":material/description:")
    tabs = st.tabs(["Overview", "Findings", "Search and AI", "Competitors", "History", "Reports"])
    with tabs[0]:
        show_overview(audit)
    with tabs[1]:
        show_findings(audit)
    with tabs[2]:
        show_visibility(audit, config)
    with tabs[3]:
        show_competitors(audit)
    with tabs[4]:
        show_history(audit)
    with tabs[5]:
        show_reports(audit)


main()
