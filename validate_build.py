"""Post-build validation harness — a regression ORACLE for the AI-in-Health Evidence Monitor.

Runs AFTER build.py has classified, ranked and RENDERED a build. The guiding principle: never validate
the page against itself. For every important number or classification, the expected value is derived
INDEPENDENTLY from the final canonical item set, then compared with what the build computed and with
what the page actually rendered.

Deterministic (no LLM), non-blocking (the caller always publishes), defensive (a broken check can never
abort the build). Two severities: ERROR (near-certain defect) and WARN (soft fit / display concern).

Layered, in dependency order — later layers are skipped if item integrity has already failed, because
their results would be misleading noise:

  1. E — Evidence / item integrity        (schema, ids, urls, dates, routes)
  2. S — Scope / classification integrity  (drug/vet/materials leaks, commentary, research fit)
  3. F — Facet integrity                   (every facet value is actually filterable)
  4. H — Home invariants                   (featured story, metric tiles, ranking)
  5. A — Analysis invariants               (counts, gates, denominators, reconciliations)
  6. R — Render / source reconciliation    (the rendered page exposes the canonical values)
  7. Z — Empty-state invariants            (empty states appear iff a section is genuinely empty)
  8. X — Cross-page invariants             (a tag never drifts from its rule)
"""

from __future__ import annotations
import html as _html
import json
import re
from datetime import datetime, timezone, timedelta

WARN_EMAIL_THRESHOLD = 4        # email fires on ANY error, or on this many warnings
_CLOCK_SKEW_DAYS = 1            # a date within this many days ahead of the build is not "future"
_LINK_SAMPLE = 8               # external URLs sampled for reachability per build (keeps the build fast)
_GNEWS_MAX_PCT = 15            # warn if more than this % of published items still use unresolved google URLs
# Publishers that block datacenter IPs at their own domain (Cloudflare 403), so CI can ONLY read them via
# Google News — their gnews share is irreducible (a native feed would 403). The E12 prevalence warning is
# about *reducible* gnews reliance (publishers we could move to a native feed), so these are excluded from
# the threshold test while still reported in the total. Kept in sync with the gnews notes in the private configuration.
_GNEWS_IP_BLOCKED = {"mobihealthnews", "healthcare it news", "massdevice"}
_STALE_DAYS = 45              # a dated item materially older than this (vs build) is unusually old for a daily feed
_STALE_MAX = 6               # warn only if MORE than this many items are stale (a few slow native feeds are fine)
_IMPLAUSIBLE_YEAR = 2015     # a published date before this is almost certainly a parse error, not a real date
_REVIEW_QUEUE_MAX = 15       # cap the human-review queue so the report/email stays scannable
_EVAL_MAX_AGE_DAYS = 14      # public eval reports / an unpromoted review older than this → WARN (A-08, A-21)
_REPORT_DATE_RE = re.compile(r"\A\s*#[^\n]*?(\d{4}-\d{2}-\d{2})")   # the TITLE line only


def _iso(s):
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def corrections_issues(log, changelog_text, version):
    """2.77 — a taxonomy bump must ship a corrections entry (corrections.json) and a CHANGELOG entry naming it.
    Returns [(code, title, detail)] (warnings)."""
    out = []
    if not any(str(e.get("taxonomy")) == str(version) for e in (log or {}).get("entries", [])):
        out.append(("K01_corrections_missing", f"no corrections entry for taxonomy {version}",
                    "Add the changes of this taxonomy to corrections.json (date, page, facet, what, why)."))
    if not re.search(rf"^## .*\(taxonomy {re.escape(str(version))}\b", changelog_text or "", re.M):
        out.append(("K02_changelog_missing", f"no CHANGELOG entry for taxonomy {version}",
                    "Add a CHANGELOG heading '(taxonomy X: ...)' for this taxonomy."))
    return out


def publish_patterns(workflow_text):
    """The docs/ paths the daily workflow publishes: the docs/ arguments of its `git add` lines (a trailing "/" is a
    folder, "*" a glob)."""
    pats = []
    for line in (workflow_text or "").splitlines():
        s = line.strip()
        if s.startswith("git add "):
            pats += [a for a in s.split()[2:] if a.startswith("docs/")]
    return pats


def is_published(rel, pats):
    """True when the repo path `rel` (docs/...) is covered by one of the workflow's publish patterns."""
    import fnmatch
    for p in pats:
        if p.endswith("/"):
            if rel.startswith(p):
                return True
        elif "*" in p:
            if fnmatch.fnmatchcase(rel, p) and rel.count("/") == p.count("/"):
                return True
        elif rel == p:
            return True
    return False


def reports_switch_issues(enabled, docs, rendered=""):
    """[problem] for the monthly reports switch: off, there is no docs/reports/ folder and no page links to one; on, the
    report pages exist, the counts they state equal the rows behind them, and every page has the tab."""
    from pathlib import Path
    d = Path(docs) / "reports" if docs else None
    link = re.search(r'href="(?:\.\./)*reports/|data-tab="reports"', rendered or "")
    if not enabled:
        return (["docs/reports/ exists while the reports are off"] if d and d.exists() else []) + (
            ["a page links to the reports while they are off"] if link else [])
    import json as _json, reports
    out = [] if link or not rendered else ["no page links to the reports"]
    pages = sorted(d.glob("[0-9]*/index.html")) if d and d.exists() else []
    if not pages:
        return out + ["no report pages"]
    for p in pages:
        files = sorted(p.parent.glob("*-v*.json"), key=lambda f: reports.version_key(f.stem.split("-v")[1]))
        if not files:
            out.append(f"{p.parent.name}: no data file")
            continue
        r = _json.loads(files[-1].read_text(encoding="utf-8"))
        out += reports.issues(r)
        if reports.figures(r) not in p.read_text(encoding="utf-8"):
            out.append(f"{p.parent.name}: the page's figures differ from its data file")
    return out


# 2026-12-21: report links that are a body's own page while the detection log holds a news or news-search record of the
# same development (each was checked by hand when the report was made). Any other report link needs a record.
REPORT_OFFICIAL_PAGES = frozenset({
    "https://www.fda.gov/medical-devices/digital-health-center-excellence/considerations-regulation-generative-ai-enabled-medical-devices-discussion-paper-and-request",
    "https://www.gov.uk/government/publications/national-commission-into-the-regulation-of-ai-in-healthcare-recommendations-for-a-future-regulatory-framework",
    "https://www.federalregister.gov/d/2026-19704",
    "https://www.who.int/news/item/21-09-2026-new-who-report-calls-for-stronger-ethics-oversight-of-ai-related-health-research",
    "https://www.gov.uk/government/publications/government-response-to-the-national-commissions-recommendations-on-the-regulation-of-ai-in-healthcare",
    "https://www.gov.uk/government/publications/mhra-strategy-2030",
    "https://www.fda.gov/medical-devices/robotic-medical-devices/evaluating-benefit-risk-robotic-medical-devices-autonomous-or-remote-teleoperation-capabilities",
    "https://www.gov.uk/government/publications/artificial-intelligence-ai-in-social-care",
})


def report_link_issues(docs, B, records):
    """[problem] for each published report link that does not match its item record: the link to FDA's list must be
    B.FDA_AI_LIST_PAGE; an FDA list row links its device by number (B.fda_device_url); every other link (payment rules
    and provisions, regulatory items, studies) is an address in the detection log (a #section of a logged document
    counts), or one of REPORT_OFFICIAL_PAGES. None when there are no records to compare with (not checked)."""
    import json as _json
    from pathlib import Path
    if records is None:
        return None
    rec = {u.rstrip("/") for u in records}
    base = {u.split("#")[0] for u in rec}
    out = []
    for f in sorted((Path(docs) / "reports").glob("*/*-v*.json")):
        r = _json.loads(f.read_text(encoding="utf-8"))
        name = f"{r['month']} version {r['version']}"
        if r["fda_list"]["url"] != B.FDA_AI_LIST_PAGE:
            out.append(f"{name}: the link to FDA\u2019s list is not FDA_AI_LIST_PAGE ({r['fda_list']['url']})")
        out += [f"{name}: FDA list row {x['number']} links {x['url']}" for x in r["fda_list"]["rows"]
                if x["url"] != B.fda_device_url(x["number"])]
        links = ([x["url"] for x in r["payment"]] + [q["url"] for x in r["payment"] for q in x["provisions"]]
                 + [x["url"] for x in r["regulatory"] + r.get("economic", []) + r.get("trials", [])])
        for u in links:
            v = u.rstrip("/")
            if v not in rec and v.split("#")[0] not in base and u not in REPORT_OFFICIAL_PAGES:
                out.append(f"{name}: no item record for {u}")
    return out


def jurisdiction_count_issues(pages):
    """[problem] when the published jurisdiction counts ("N jurisdictions or groups") differ between or within pages,
    use another noun, or are missing from the Coverage, Methods or Analysis page. `pages`: {file name: html}."""
    import html as _h
    found, out = {}, []
    for fn, page in pages.items():
        body = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
        txt = re.sub(r"\s+", " ", _h.unescape(re.sub(r"<[^>]+>", " ", body)))
        for m in re.finditer(r"\b(\d+) jurisdictions?\b( or groups\b)?", txt):
            found.setdefault(fn, []).append(int(m.group(1)))
            if not m.group(2):
                out.append(f"{fn}: '{txt[m.start():m.end() + 25]}' is not 'N jurisdictions or groups'")
    if len({n for ns in found.values() for n in ns}) > 1:
        out.append("counts differ: " + "; ".join(f"{fn} {sorted(set(ns))}" for fn, ns in sorted(found.items())))
    out += [f"{fn}: no jurisdiction count" for fn in ("coverage.html", "methods.html", "analysis.html")
            if fn in pages and fn not in found]
    return out


def footer_link_issues(pages, docs_dir, pats):
    """[(page, href, problem)] for each internal footer link whose target is not written under docs_dir or not in
    the publish list (a link the live site would answer with 404)."""
    from pathlib import Path
    out = []
    for fn, h in sorted(pages.items()):
        if "<footer" not in h:
            continue
        foot = h.split("<footer", 1)[1].split("</footer>", 1)[0]
        for href in dict.fromkeys(re.findall(r'href="([^"]+)"', foot)):
            if re.match(r"(?:[a-z][a-z0-9+.-]*:|//|#)", href, re.I):
                continue
            path = href.split("#", 1)[0].split("?", 1)[0]
            if not path:
                continue
            if not (Path(docs_dir) / path).is_file():
                out.append((fn, href, "not written"))
            elif not is_published("docs/" + path, pats):
                out.append((fn, href, "not in the publish list"))
    return out


_ACC_FIG_RE = re.compile(r"classification accuracy:? \d+% \(95% CI[^)]*\)", re.I)


def accuracy_taxonomy_issues(st, rendered_text=""):
    """2.77 — the accuracy figure must state the taxonomy it was measured on: the stats must carry it, and every
    quoted figure in the rendered text must be followed by 'measured on taxonomy X'. Returns [(code, title, detail)]
    (errors)."""
    out = []
    if st and not st.get("taxonomy"):
        out.append(("T01_accuracy_taxonomy_missing", "the accuracy figure has no measured-on taxonomy",
                    "Record taxonomy_version in the review template the figure comes from."))
    for m in _ACC_FIG_RE.finditer(rendered_text or ""):
        if "measured on taxonomy " not in m.group(0):
            out.append(("T01_accuracy_taxonomy_missing", "an accuracy figure is quoted without its taxonomy",
                        m.group(0)[:120]))
            break
    return out


def eval_freshness_issues(root, today, max_age=_EVAL_MAX_AGE_DAYS):
    """The eval loop must not go silently stale (it did: reports from Sep, a review template from Oct 6 never
    promoted). Pure + file-based so it runs every build and is unit-testable. Returns [(code, title, detail)].
      Q01_eval_report_stale — precision_report.md / recall_report.md title date older than `max_age` days
                              (or no date at all).
      Q02_review_unpromoted — the newest review template (its `generated` date) is older than `max_age` and no
                              promote (review_metrics.jsonl) is dated on/after it. Legacy templates carry no
                              date; with none dated, the last promote itself must be within `max_age`."""
    import os, glob
    out = []
    for name in ("precision_report.md", "recall_report.md"):
        p = os.path.join(root, name)
        if not os.path.exists(p):
            continue
        m = _REPORT_DATE_RE.search(open(p, encoding="utf-8").read(4000))
        d = _iso(m.group(1)) if m else None
        if d is None or (today - d).days > max_age:
            age = "undated" if d is None else f"dated {d}, {(today - d).days} days old"
            out.append(("Q01_eval_report_stale", f"{name} is stale ({age})",
                        f"Public eval report older than {max_age} days. Re-run "
                        + ("run_precision.py" if name.startswith("precision") else "evals/run_recall.py")
                        + " and commit the refreshed report."))
    promotes = []
    p = os.path.join(root, "review_metrics.jsonl")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            try:
                d = _iso(json.loads(line).get("date"))
            except ValueError:
                d = None
            if d:
                promotes.append(d)
    last_promote = max(promotes) if promotes else None
    gen = []
    for t in glob.glob(os.path.join(root, "review_template*.json")):
        try:
            d = _iso((json.load(open(t, encoding="utf-8")) or {}).get("generated"))
        except (ValueError, OSError):
            d = None
        if d:
            gen.append((d, os.path.basename(t)))
    if gen:
        newest, name = max(gen)
        if (today - newest).days > max_age and (last_promote is None or last_promote < newest):
            out.append(("Q02_review_unpromoted",
                        f"Review template {name} ({newest}) unpromoted for {(today - newest).days} days",
                        "Fill the verdicts and run promote_reviews.py (human step), or the precision trend freezes."))
    elif last_promote is None or (today - last_promote).days > max_age:
        since = "never" if last_promote is None else f"last on {last_promote}, {(today - last_promote).days} days ago"
        out.append(("Q02_review_unpromoted", f"No review promoted in {max_age}+ days ({since})",
                    "The weekly review loop has stalled: sample, review and promote (EVALUATION.md runbook)."))
    return out

# Item-integrity ERROR codes — if any of these fire, the aggregate layers (H/A/R/Z/X) are skipped.
_INTEGRITY_CODES = {"E01_missing_field", "E02_bad_url", "E03_duplicate_id", "E04_duplicate_url",
                    "E05_future_date", "E06_bad_stage", "E08_filename_title"}

_KNOWN_ETYPES = {
    "AI governance", "Acquisition", "Budget impact", "Commentary", "Company strategy",
    "Consultation / policy", "Deployment", "Economic evaluation", "Enforcement / safety",
    "Executive move", "Funding round", "HEOR / value", "HTA perspective", "HTA report",
    "Industry analysis", "Industry news", "Journal study", "Legal / litigation", "Market access",
    "Market signal", "Meta-analysis", "Methodology", "News", "Partnership",
    "Payment policy", "Coverage determination", "Coding", "Coverage or payment (unspecified)",     # 2.76 split
    "Reported authorisation (unconfirmed)", "Professional-body guidance",                          # 2.76
    "Policy signal", "Preprint", "Primary evidence", "Product launch", "RCT", "Real-world evidence",
    "Regulatory authorisation", "Regulatory guidance", "Regulatory programme", "Review",
    "Rule / legislation", "Secondary evidence", "Study protocol", "Systematic review",
    "Trial registry", "Value framework",
}
_SPECIALTY_TOPIC = {
    "Oncology": "oncology-ai", "Cardiology": "cardiology-ai",
    "Radiology & imaging": "radiology-imaging-ai", "Mental health": "mental-health-ai",
}
# Stage ↔ evidence-type coherence (audit finding, 2026-08-12): News/VC/commercial items must not sit in
# an evidence stage; studies must not sit in commercial/regulatory/access stages; regulatory/coverage
# types must be in their own stage. Each rule = (etype-set, forbidden-stage-set, code, message).
_EVIDENCE_STAGES = {"clinical", "research", "heor"}
_COHERENCE_RULES = (
    ({"News", "Industry news", "Industry analysis", "Funding round", "Product launch", "Partnership",
      "Executive move", "Acquisition", "Company strategy"}, _EVIDENCE_STAGES,
     "C01_news_in_evidence", "News/commercial item in an evidence stage"),
    ({"Trial registry", "RCT", "Journal study", "Systematic review", "Meta-analysis",
      "Real-world evidence", "Study protocol"}, {"industry", "regulation", "access"},
     "C02_study_outside_evidence", "Study/trial item outside an evidence stage"),
    ({"Regulatory authorisation", "Reported authorisation (unconfirmed)", "Regulatory guidance",
      "Regulatory programme", "Rule / legislation", "Enforcement / safety"}, {"clinical", "research", "heor", "industry"},
     "C03_regulatory_misplaced", "Regulatory item outside the regulation stage"),
    ({"Payment policy", "Coverage determination", "Coding", "Coverage or payment (unspecified)"},
     {"clinical", "research", "heor", "industry"},
     "C04_coverage_misplaced", "Coverage item outside the access stage"),
    ({"HEOR / value", "HTA perspective", "Value framework", "Budget impact"},
     {"clinical", "research", "industry", "regulation", "access"},
     "C05_heor_misplaced", "HEOR/value item outside the HEOR stage"),
)
_STRENGTH_VOCAB = {"Primary evidence", "Secondary evidence", "Policy signal", "Market signal", "Commentary"}
_MATERIALITY_VOCAB = {"", "news_commentary", "new_evidence", "formal_regulatory_decision", "formal_hta_recommendation",
                      "coverage_or_payment_change", "adoption_procurement", "proposed_decision",
                      "other"}                                                           # taxonomy 2.63 / 2.67
_RELEVANCE_VOCAB = {"Direct clinical", "Healthcare operations", "Biomedical research", "Adjacent AI", "General AI"}
_MODALITY_VOCAB = {"", "Imaging AI", "Generative AI / LLM", "Clinical decision support", "Digital therapeutic",
                   "Predictive ML", "Remote monitoring", "Robotics", "Drug discovery AI"}
_MATURITY_VOCAB = {"", "Discovery", "Retrospective", "Prospective", "Randomised", "Real-world", "Synthesis",
                   "Economic model", "HTA", "Value", "Value evidence", "Methodology", "Trial registration",   # 2.76
                   "Not stated"}


class Issue:
    __slots__ = ("level", "page", "code", "title", "detail")

    def __init__(self, level, page, code, title, detail=""):
        self.level, self.page, self.code, self.title, self.detail = level, page, code, title, detail


class Report:
    def __init__(self, meta):
        self.meta = meta
        self.issues: list[Issue] = []
        self.snapshot: dict = {}
        self.checks_run = 0
        self._skipped: set = set()          # canonical layer letters that did NOT run (≠ passed)
        self.layers_skipped: list[str] = []  # finalised, ordered, from _skipped at the end of the run
        self.review_queue: list[dict] = []   # low-confidence items surfaced for human review (not defects)

    def err(self, page, code, title, detail=""):
        self.issues.append(Issue("ERROR", page, code, title, detail))

    def warn(self, page, code, title, detail=""):
        self.issues.append(Issue("WARN", page, code, title, detail))

    @property
    def errors(self):
        return [i for i in self.issues if i.level == "ERROR"]

    @property
    def warnings(self):
        return [i for i in self.issues if i.level == "WARN"]

    @property
    def email_trigger(self):
        return len(self.errors) > 0 or len(self.warnings) >= WARN_EMAIL_THRESHOLD

    def status_dict(self):
        return {
            "ok": len(self.issues) == 0,
            "email_trigger": self.email_trigger,
            "n_errors": len(self.errors),
            "n_warnings": len(self.warnings),
            "generated_at": self.meta.get("generated_at"),
            "taxonomy_version": self.meta.get("taxonomy_version"),
            "codes": sorted({i.code for i in self.issues}),
            "layers_skipped": self.layers_skipped,
        }

    def console_summary(self):
        sk = f" · skipped: {','.join(self.layers_skipped)}" if self.layers_skipped else ""
        return (f"validation: {len(self.errors)} error(s), {len(self.warnings)} warning(s)"
                f" — email={'YES' if self.email_trigger else 'no'}{sk}")

    def _snapshot_lines(self):
        s = self.snapshot
        if not s:
            return []
        st = s.get("stages", {})
        return [
            "## Build summary", "",
            f"- **Items:** {s.get('n_items','?')} "
            f"(Research {st.get('research',0)} · Clinical {st.get('clinical',0)} · "
            f"Regulatory {st.get('regulation',0)} · HEOR {st.get('heor',0)} · "
            f"Access {st.get('access',0)} · Industry {st.get('industry',0)})",
            f"- **Featured story:** {s.get('featured','—')}",
            f"- **Authorisation gate:** {s.get('authorisations',0)} · **Coverage gate:** {s.get('coverage',0)}",
            f"- **Trials:** {s.get('trials',0)} ({s.get('econ',0)} with an economic endpoint) · "
            f"**HTA & value:** {s.get('hta_value',0)}",
            f"- **Checks run:** {self.checks_run} layers"
            + (f" · skipped after integrity failure: {', '.join(self.layers_skipped)}" if self.layers_skipped else ""),
            "",
        ]

    def to_markdown(self):
        m = self.meta
        out = [f"# Build validation — {m.get('taxonomy_version','?')}",
               f"_🕒 Built {_fmt_ts(m.get('generated_at',''))} · {m.get('n_items','?')} items · "
               f"{len(self.errors)} error(s), {len(self.warnings)} warning(s)_", ""]
        if self.meta.get("selftest_banner"):
            out.insert(2, f"> 🧪 **{self.meta['selftest_banner']}**\n")
        out += self._snapshot_lines()
        if not self.issues:
            out.append("✅ **All checks passed.** Home, Evidence and Analysis reconcile with the rendered "
                       "page; no scope leaks; empty states consistent; every tag matches its rule.")
        else:
            for level, bucket in (("ERROR", self.errors), ("WARN", self.warnings)):
                if not bucket:
                    continue
                out.append(f"## {level}s ({len(bucket)})\n")
                for i in bucket:
                    out.append(f"- **[{i.page}] {i.title}**  `({i.code})`")
                    if i.detail:
                        out.append(f"  \n  {i.detail}")
                out.append("")
        out += self._review_lines_md()
        return "\n".join(out)

    def _review_lines_md(self):
        """The human-review queue — the classifier's least-certain calls, for active surveillance.
        Shown even on a clean build (it is surveillance, not a defect list)."""
        if not self.review_queue:
            return []
        out = [f"## 🔎 Human review queue ({len(self.review_queue)})",
               "_Low-confidence classifications to eyeball — NOT defects. Confirm each label; a wrong one "
               "is a candidate for the rolling gold, a representative edge case for the regression gold._", ""]
        for r in self.review_queue:
            reg = f" · {r['region']}" if r.get("region") else ""
            out.append(f"- **{r['title']}** — _{r['publisher']}_  \n"
                       f"  `{r['stage']} · {r['source_type']} · {r['evidence_type']} · {r['strength']}{reg}`  \n"
                       f"  reasons: {'; '.join(r['reasons'])}"
                       + (f"  \n  {r['url']}" if r.get("url") else ""))
        out.append("")
        return out

    def to_html(self):
        m = self.meta
        banner = ""
        if m.get("selftest_banner"):
            banner = (f'<div style="background:#fff4e5;border:1px solid #e0a300;border-radius:8px;'
                      f'padding:10px 14px;margin:0 0 12px;font-size:14px">🧪 <b>{_html.escape(m["selftest_banner"])}</b></div>')
        _err_color = "#137333" if not self.errors else "#b3261e"          # green at 0, red otherwise
        _warn_color = "#8a6d00" if self.warnings else "#137333"           # amber when present, else green
        head = (banner
                + f'<h2 style="margin:0 0 4px">Build validation — {_html.escape(str(m.get("taxonomy_version","?")))}</h2>'
                f'<p style="margin:0 0 12px;color:#555">🕒 Built {_html.escape(_fmt_ts(m.get("generated_at","")))} · '
                f'{m.get("n_items","?")} items · <b style="color:{_err_color}">{len(self.errors)} error(s)</b>, '
                f'<b style="color:{_warn_color}">{len(self.warnings)} warning(s)</b></p>')
        s = self.snapshot
        if s:
            st = s.get("stages", {})
            head += (f'<div style="background:#f7f7f7;border-radius:8px;padding:10px 14px;margin:0 0 14px;'
                     f'font-size:14px;line-height:1.6"><b>Build summary</b><br>'
                     f'Items: <b>{s.get("n_items","?")}</b> (Research {st.get("research",0)} · '
                     f'Clinical {st.get("clinical",0)} · Regulatory {st.get("regulation",0)} · '
                     f'HEOR {st.get("heor",0)} · Access {st.get("access",0)} · Industry {st.get("industry",0)})<br>'
                     f'Featured: <b>{_html.escape(str(s.get("featured","—")))}</b><br>'
                     f'Authorisation gate: <b>{s.get("authorisations",0)}</b> · '
                     f'Coverage gate: <b>{s.get("coverage",0)}</b> · Trials: {s.get("trials",0)} '
                     f'({s.get("econ",0)} econ) · HTA &amp; value: {s.get("hta_value",0)}</div>')
        if not self.issues:
            body = '<p style="color:#137333"><b>✅ All checks passed.</b></p>'
        else:
            rows = []
            for i in self.issues:
                color = "#b3261e" if i.level == "ERROR" else "#8a6d00"
                rows.append(f'<tr><td style="padding:6px 10px;color:{color};font-weight:600">{i.level}</td>'
                            f'<td style="padding:6px 10px;white-space:nowrap">{_html.escape(i.page)}</td>'
                            f'<td style="padding:6px 10px"><b>{_html.escape(i.title)}</b>'
                            f'<div style="color:#555;font-size:13px">{_html.escape(i.detail)}</div></td>'
                            f'<td style="padding:6px 10px;color:#888;font-family:monospace;font-size:12px">'
                            f'{_html.escape(i.code)}</td></tr>')
            body = ('<table style="border-collapse:collapse;font-family:system-ui,Arial;font-size:14px">'
                    '<thead><tr style="background:#f2f2f2">'
                    '<th style="padding:6px 10px;text-align:left">Level</th>'
                    '<th style="padding:6px 10px;text-align:left">Page</th>'
                    '<th style="padding:6px 10px;text-align:left">Issue</th>'
                    '<th style="padding:6px 10px;text-align:left">Code</th></tr></thead><tbody>'
                    + "".join(rows) + '</tbody></table>')
        return head + body + self._review_html()

    def _review_html(self):
        """Human-review queue as an HTML block (shown even on a clean build — surveillance, not defects)."""
        if not self.review_queue:
            return ""
        rows = []
        for r in self.review_queue:
            reg = f" · {_html.escape(str(r['region']))}" if r.get("region") else ""
            labels = _html.escape(f"{r['stage']} · {r['source_type']} · {r['evidence_type']} · {r['strength']}") + reg
            reasons = _html.escape("; ".join(r["reasons"]))
            url = (f'<div style="font-size:12px"><a href="{_html.escape(r["url"])}">{_html.escape(r["url"][:70])}</a></div>'
                   if r.get("url") else "")
            rows.append(f'<tr><td style="padding:6px 10px"><b>{_html.escape(r["title"])}</b>'
                        f'<div style="color:#555;font-size:13px">{_html.escape(r["publisher"])}</div>{url}</td>'
                        f'<td style="padding:6px 10px;font-family:monospace;font-size:12px">{labels}</td>'
                        f'<td style="padding:6px 10px;color:#555;font-size:13px">{reasons}</td></tr>')
        return ('<h3 style="margin:18px 0 4px">🔎 Human review queue (' + str(len(self.review_queue)) + ')</h3>'
                '<p style="margin:0 0 8px;color:#555;font-size:13px">Low-confidence classifications to eyeball — '
                '<b>not defects</b>. Confirm each label; a wrong one → rolling gold, a representative edge case → '
                'regression gold.</p>'
                '<table style="border-collapse:collapse;font-family:system-ui,Arial;font-size:14px">'
                '<thead><tr style="background:#f2f2f2">'
                '<th style="padding:6px 10px;text-align:left">Item</th>'
                '<th style="padding:6px 10px;text-align:left">Current labels</th>'
                '<th style="padding:6px 10px;text-align:left">Why flagged</th></tr></thead><tbody>'
                + "".join(rows) + '</tbody></table>')


def _fmt_ts(ts):
    """'2026-08-11T20:01:12Z' -> '2026-08-11 20:01 UTC' for human-readable headers."""
    ts = str(ts or "")
    if "T" in ts:
        d, t = ts.split("T", 1)
        return f"{d} {t[:5]} UTC"
    return ts


def _text(i):
    return i.get("title", "") + " " + i.get("summary", "")


def _lower(i):
    return _text(i).lower()


def _canon_url(u):
    """Canonical form for duplicate detection: drop fragment and trailing slash. Exception (G4): a Federal Register
    section anchor (#h-N) names a distinct section of a rule — one native CMS item per section — so it is kept."""
    base, _, frag = (u or "").partition("#")
    base = base[:-1] if base.endswith("/") and len(base) > 8 else base
    if "federalregister.gov/" in base and re.fullmatch(r"h-\d+", frag):
        return base + "#" + frag
    return base


def run_validation(items, o, health, meta, B, rendered_html=None):
    """items: final in-memory list · o: overview_stats(items) · health: diagnostics dict · meta: build
    metadata (build_ts, docs_dir, check_links) · B: the build module · rendered_html: the written
    docs/index.html (enables the R/Z render-reconciliation layers). Returns a Report."""
    R = Report(meta)
    build_ts = meta.get("build_ts") or datetime.now(timezone.utc)
    build_date = build_ts.date() if hasattr(build_ts, "date") else datetime.now(timezone.utc).date()
    id_set = {i.get("id") for i in items}

    # ---- snapshot for the per-build summary email (always populated) ----
    try:
        feat0 = next(((sl["label"], sl["item"]) for sl in B.shown_slots(o)), None)
        R.snapshot = {
            "n_items": len(items), "stages": dict(o.get("layers", {})),
            "featured": (f'{feat0[1].get("title","")[:70]} — {feat0[1].get("source","")}' if feat0 else "quiet day"),
            "authorisations": len(o.get("authorisations", [])), "coverage": len(o.get("coverage_actions", [])),
            "trials": len(o.get("trials", [])), "econ": len(o.get("econ", [])),
            "hta_value": len(o.get("papers", [])),
        }
    except Exception:
        R.snapshot = {"n_items": len(items)}

    def _safe(fn):
        try:
            fn()
        except Exception as e:
            R.warn("Validator", "V00_check_error", f"check {fn.__name__} raised {type(e).__name__}", str(e))

    # ================= LAYER E — item integrity =================
    def check_fields():
        seen_id, seen_url = set(), set()
        for i in items:
            miss = [k for k in ("id", "title", "url", "source", "layer") if not i.get(k)]
            if miss:
                R.err("Evidence", "E01_missing_field", f"Item missing {', '.join(miss)}",
                      (i.get("title") or i.get("url") or "?")[:90])
            u = i.get("url", "")
            if not (u.startswith("http://") or u.startswith("https://")):
                R.err("Evidence", "E02_bad_url", "Item has a non-http(s) or empty link",
                      f"{i.get('title','?')[:70]} → {u!r}")
            if i.get("id") in seen_id:
                R.err("Evidence", "E03_duplicate_id", "Duplicate canonical id in the final dataset", str(i.get("id")))
            seen_id.add(i.get("id"))
            cu = _canon_url(u)
            if cu in seen_url:
                R.err("Evidence", "E04_duplicate_url", "Duplicate canonical URL in the final dataset", cu[:90])
            seen_url.add(cu)
            if i.get("layer") not in B.LAYERS:
                R.err("Evidence", "E06_bad_stage", "Item has an unknown stage",
                      f"{i.get('title','?')[:60]} → {i.get('layer')!r}")
            et = i.get("etype")
            if et and et not in _KNOWN_ETYPES:
                R.warn("Evidence", "E07_unknown_etype", "Item has an out-of-vocabulary evidence type",
                       f"{i.get('title','?')[:60]} → {et!r}")
            if i.get("date"):
                d = B._pdate(i.get("date", ""))
                if d and d > build_date + timedelta(days=_CLOCK_SKEW_DAYS):
                    R.err("Evidence", "E05_future_date",
                          "Item date is beyond the build time + allowed clock skew",
                          f"{i.get('title','?')[:55]} → {i.get('date')} (build {build_date})")
            if B._FILENAME_TITLE_RE.search(i.get("title", "")):
                R.err("Evidence", "E08_filename_title", "Item title looks like an ingestion artefact",
                      i.get("title", "")[:80])
            # E11: a leftover " | Journal/Source" tag is a title-cleaning miss. Only flag a TAG-like trailing
            # segment (a short source/journal/date suffix) — not a legitimate pipe inside the headline text
            # (e.g. a press-release title "… UPTUNITY™ | Aneurysm, a New AI-Enabled System …"), which is content.
            _m11 = re.search(r"\s\|\s([^|]+)$", i.get("title", ""))
            if _m11 and (len(_m11.group(1).split()) <= 4 or re.search(r"\b\d{4}\b", _m11.group(1))):
                R.warn("Evidence", "E11_title_source_tag", "Title still carries a ' | source' tag",
                       i.get("title", "")[:80])

    def check_routes():
        # E10: internal assets the page links must exist on disk.
        docs = meta.get("docs_dir")
        if docs:
            import os
            need = ["feed.xml", "feed.xsl", "data/feed-latest.json", "data/feed-latest.csv"]
            need += [fn for _t, fn, _l in getattr(B, "SITE_PAGES", ())]      # 2026-12-16: the five pages
            need += [f"feed-{t['slug']}.xml" for t in B.TOPICS]
            for rel in need:
                if not os.path.exists(os.path.join(docs, rel)):
                    R.err("Evidence", "E10_internal_route", "A linked internal asset is missing", rel)
        # E09: sampled external-URL reachability (definitive 404/410 only; never fails on transient/timeout).
        if meta.get("check_links", True):
            try:
                import requests
                ext = [i for i in items if "http" in i.get("url", "")]
                sample = ext[:: max(1, len(ext) // _LINK_SAMPLE)][:_LINK_SAMPLE]
                for i in sample:
                    try:
                        r = requests.head(i["url"], timeout=8, allow_redirects=True, headers=B.PAGE_HEADERS)
                        if r.status_code in (404, 410):
                            R.warn("Evidence", "E09_dead_link", "Sampled source link returns 404/410",
                                   f"{i.get('title','?')[:55]} → {i['url'][:60]}")
                    except Exception:
                        pass   # transient/timeout/blocked HEAD is NOT a defect
            except Exception:
                pass
        # E12: feed-wide Google-News prevalence — many UNRESOLVED google redirect URLs means the gnews
        # resolver failed or coverage leans too hard on Google News (a provenance-quality signal the
        # single featured-story check H04 can't see). Non-blocking warn.
        gnews = [i for i in items if "news.google.com" in (i.get("url") or "")]
        # reducible = gnews items whose publisher does NOT block datacenter IPs (so a native feed is possible).
        reducible = [i for i in gnews if (i.get("source", "") or "").strip().lower() not in _GNEWS_IP_BLOCKED]
        irreducible = len(gnews) - len(reducible)
        if items and 100 * len(reducible) / len(items) > _GNEWS_MAX_PCT:
            R.warn("Evidence", "E12_gnews_prevalence",
                   f"{len(reducible)}/{len(items)} items ({100*len(reducible)//len(items)}%) use a Google-News "
                   f"redirect that COULD be moved to a native feed (>{_GNEWS_MAX_PCT}%) — the article URL isn't "
                   f"recoverable from Google News RSS. Add native feeds for these publishers to raise provenance. "
                   f"({len(gnews)} gnews total; {irreducible} are from IP-blocked publishers that can only be read "
                   f"via Google News, so they're excluded from this threshold.)")

    # ================= LAYER L — link / provenance integrity =================
    def check_provenance():
        """The credibility of the whole feed rests on 'headline → its real source'. For the ~30% of
        items reached via a Google-News redirect (whose article URL isn't recoverable), verify the
        provenance we DO keep is coherent: a publisher name is present, publisher_url is an outlet
        HOMEPAGE (never the article), and a decoded resolved_url — when we have one — actually lives on
        that publisher's domain (a mismatch would mean the link points somewhere the headline doesn't)."""
        from urllib.parse import urlparse
        for i in items:
            url = i.get("url", "") or ""
            is_gnews = bool(i.get("gnews")) or "news.google.com" in url
            pub_url = (i.get("publisher_url") or "").strip()
            resolved = (i.get("resolved_url") or "").strip()
            if is_gnews:
                if not (i.get("source") or "").strip():
                    R.warn("Evidence", "E13_gnews_no_publisher",
                           "Google-News item has no publisher name — provenance lost", url[:70])
                # publisher_url must be a homepage, not a deep article link
                if pub_url:
                    p = urlparse(pub_url)
                    if len([s for s in p.path.split("/") if s]) >= 2 or len(p.path) > 24:
                        R.warn("Evidence", "E14_publisher_not_homepage",
                               "publisher_url looks like an article, not the outlet homepage",
                               f"{i.get('title','?')[:45]} → {pub_url[:60]}")
            # a decoded article URL should sit on the publisher's domain (host match, ignoring www.)
            if resolved and pub_url:
                rh = urlparse(resolved).netloc.replace("www.", "")
                ph = urlparse(pub_url).netloc.replace("www.", "")
                if rh and ph and rh != ph:
                    R.warn("Evidence", "E15_resolved_publisher_mismatch",
                           "resolved_url host does not match publisher_url host",
                           f"{i.get('title','?')[:40]} → {rh} ≠ {ph}")

    # ================= LAYER D — date sanity =================
    def check_dates():
        """'No invented dates' protects credibility only if the dates that ARE shown are plausible.
        Beyond the future-date guard (E05), flag implausibly OLD dates (near-certain parse errors) and
        report when an unusual number of items are materially staler than the build — the time-series
        and 'N days ago' framing rest on date quality."""
        stale = []
        for i in items:
            if not i.get("date"):
                continue
            d = B._pdate(i.get("date", ""))
            if not d:
                continue
            if d.year < _IMPLAUSIBLE_YEAR:
                R.warn("Evidence", "E17_implausible_date",
                       f"Item date is before {_IMPLAUSIBLE_YEAR} — almost certainly a parse error",
                       f"{i.get('title','?')[:55]} → {i.get('date')}")
            elif (build_date - d).days > _STALE_DAYS:
                stale.append((i.get("title", "?")[:44], i.get("date")))
        if len(stale) > _STALE_MAX:
            detail = f"{len(stale)} items older than {_STALE_DAYS}d: " + "; ".join(f"{t} ({d})" for t, d in stale[:8])
            R.warn("Evidence", "E16_stale_items",
                   f"{len(stale)} items are materially older than the build (>{_STALE_DAYS}d) for a daily feed", detail)

    # ================= LAYER U — residual de-duplication =================
    def check_duplicates():
        """De-dup inflates the most numeric-looking claims (stage counts, trending) if it misses a
        story that several outlets ran. Exact id/url dupes are ERRORs (E03/E04); this catches what those
        can't — two SURVIVING items with the same normalised title (same story, different links)."""
        import re as _re
        def _norm(t):
            return _re.sub(r"[^a-z0-9 ]", "", (t or "").lower()).strip()
        by_title = {}
        for i in items:
            key = _norm(i.get("title", ""))
            if len(key) < 12:
                continue                          # too short to be a confident match
            by_title.setdefault(key, []).append(i)
        for key, grp in by_title.items():
            if len(grp) > 1:
                urls = {_canon_url(i.get("url", "")) for i in grp}
                if len(urls) > 1:                 # same title, different links → residual duplicate
                    R.warn("Evidence", "E18_residual_duplicate",
                           "Same headline survived under two different links (near-duplicate not collapsed)",
                           f"{grp[0].get('title','?')[:60]} ×{len(grp)}")

    # ================= LAYER S — scope integrity =================
    def check_scope():
        for i in items:
            blob, low = _text(i), _lower(i)
            if B._DRUG_APPROVAL_RE.search(blob) and not B._AI_DEVICE_SCOPE_RE.search(blob):
                R.err("Evidence", "S01_drug_approval_leak",
                      "Pharmaceutical drug approval slipped the relevance gate", i.get("title", "")[:90])
            if B._OUT_OF_SCOPE_RE.search(low):
                R.err("Evidence", "S02_out_of_scope_leak",
                      "Out-of-scope (vet/agri/materials) item present", i.get("title", "")[:90])
            try:
                if B.classify_evidence(i)[0] == "Commentary":
                    R.err("Evidence", "S03_commentary_present",
                          "Commentary item present (should be excluded)", i.get("title", "")[:90])
            except Exception:
                pass
            if i.get("layer") == "research":
                t, s = i.get("title", ""), i.get("summary", "")
                if "arxiv" in (i.get("url", "") + i.get("source", "")).lower():
                    if not B._BIOMED_TITLE_RE.search(t):
                        R.warn("Evidence", "S06_research_not_biomedical",
                               "arXiv research item has no biomedical term in its title", t[:90])
                elif not B._health_relevant(t, s):
                    R.warn("Evidence", "S06_research_not_health",
                           "Research-layer item is not clearly health-relevant", t[:90])

    # ================= LAYER F — facet integrity (functional: ERROR) =================
    def check_facets():
        for i in items:
            for field, vocab, code in (("strength", _STRENGTH_VOCAB, "F01_strength_vocab"),
                                       ("relevance", _RELEVANCE_VOCAB, "F02_relevance_vocab"),
                                       ("modality", _MODALITY_VOCAB, "F03_modality_vocab"),
                                       ("maturity_lab", _MATURITY_VOCAB, "F04_maturity_vocab"),
                                       ("materiality", _MATERIALITY_VOCAB, "F05_materiality_vocab")):
                v = i.get(field)
                if v is not None and v not in vocab:
                    R.err("Evidence", code, f"Item {field} is not a selectable filter option",
                          f"{i.get('title','?')[:55]} → {v!r}")

    # ================= LAYER H — home invariants =================
    def check_home():
        # 2026-12-16 (consistency pass): up to three featured slots (Regulatory, Market access, Clinical evidence)
        _paid = lambda it: bool(B._PAYWALL_RE.search(it.get("title", "")))
        _today = build_date

        def _age(it):
            d = B._pdate(it.get("date", ""))
            return (_today - d).days if d else None
        for sl in B.featured_slots(o, _today):           # every filled slot, shown or not
            hi = sl["item"]
            if hi.get("id") not in id_set:
                R.err("Home", "H01_featured_absent", "Featured story is not in the feed", str(hi.get("id")))
            if hi.get("layer") != sl["layer"]:
                R.err("Home", "H01_featured_slot_domain", f"Featured {sl['label']} slot holds an item of another domain",
                      hi.get("title", "")[:90])
            blob = _text(hi)
            if B._LITIGATION_RE.search(blob.lower()):
                R.err("Home", "H02_featured_litigation", "Featured story is a litigation item", hi.get("title", "")[:90])
            if B._REFERENCE_GUIDE_RE.search(hi.get("title", "")):
                R.err("Home", "H03_featured_reference_guide",
                      "Featured story is a reference-guide chapter, not a regulator action", hi.get("title", "")[:90])
            if B._DRUG_APPROVAL_RE.search(blob) and not B._AI_DEVICE_SCOPE_RE.search(blob):
                R.err("Home", "H03_featured_drug", "Featured story is a drug approval", hi.get("title", "")[:90])
            if _paid(hi):
                R.err("Home", "H04_featured_paywalled", "Featured story is paywalled", hi.get("title", "")[:90])
            a_ = _age(hi)
            _max = B.featured_max_days(hi, sl["layer"])          # 30 days for an official item in Regulatory / Market access
            if a_ is None or a_ > _max:
                R.err("Home", "H04_featured_stale", f"Featured {sl['label']} item is not dated in the last {_max} days",
                      hi.get("title", "")[:90])
            # within the slot's window a secondary report is featured only when no primary item qualifies
            if not B.is_primary_source(hi):
                rivals = [it for it in B.featured_candidates(o) if it.get("layer") == sl["layer"]
                          and B.is_primary_source(it) and _age(it) is not None
                          and _age(it) <= B.featured_max_days(it, sl["layer"])
                          and (sl["layer"] != "regulation" or B.regulatory_slot_eligible(it))]
                if rivals:
                    R.err("Home", "H04_featured_secondary_over_primary",
                          f"Featured {sl['label']} item is a secondary report while a primary-source item qualified",
                          hi.get("title", "")[:90])
            # guard (2026-12-17): the featured rule never picks an unresolved Google News link, so this should
            # never fire
            _ls = B.link_status(hi)
            if _ls == "unresolved via Google News":
                R.err("Home", "H04_featured_gnews",
                      f"Featured {sl['label']} item has no direct link to the article ({_ls})",
                      hi.get("title", "")[:90])
        exp_reg = sum(1 for i in items if i.get("layer") == "regulation")
        exp_clin = sum(1 for i in items if i.get("layer") == "clinical")
        if o["layers"].get("regulation", 0) != exp_reg:
            R.err("Home", "H05_regulatory_metric", "Regulatory-updates tile disagrees with the feed",
                  f"tile={o['layers'].get('regulation')} vs recomputed={exp_reg}")
        if o["layers"].get("clinical", 0) != exp_clin:
            R.err("Home", "H05_clinical_metric", "Clinical-studies tile disagrees with the feed",
                  f"tile={o['layers'].get('clinical')} vs recomputed={exp_clin}")
        ranked = sorted(items, key=lambda i: -(i.get("score") or 0))[:5]
        for i in ranked:
            blob = _text(i)
            if B._DRUG_APPROVAL_RE.search(blob) and not B._AI_DEVICE_SCOPE_RE.search(blob):
                R.err("Home", "H06_top_scope_leak", "A top-5 ranked item is a drug approval", i.get("title", "")[:90])
        scores = [(i.get("score") or 0) for i in ranked]
        if scores != sorted(scores, reverse=True):
            R.warn("Home", "H07_ranking_order", "Top-updates scores are not non-increasing", str(scores))

    # ================= LAYER A — analysis invariants =================
    def check_analysis():
        from collections import Counter
        n = len(items)
        if sum(o["layers"].values()) != n:
            R.err("Analysis", "A01_stage_sum", "Stage counts do not sum to the item total",
                  f"sum={sum(o['layers'].values())} vs items={n}")
        rc = Counter(r for r in (B.MACRO.get(B.country_of(i)) for i in items) if r)
        if any(v > n for v in rc.values()) or sum(rc.values()) > n:
            R.err("Analysis", "A02_region_bounds", "Region counts exceed the item total", str(dict(rc)))
        cc = Counter(c for c in (B.country_of(i) for i in items) if c)
        placed = sum(1 for i in items if B.country_of(i))
        if sum(cc.values()) != placed:
            R.err("Analysis", "A03_country_sum", "Country tally does not reconcile with placed items",
                  f"sum={sum(cc.values())} vs placed={placed}")
        # A13: an item with a country must also map to a region — otherwise it drops out of the 'By
        # region' breakdown, making the region total silently undercount vs 'By country'.
        no_region = {i.get("country") for i in items if i.get("country") and not i.get("region")}
        if no_region:
            R.warn("Analysis", "A13_country_no_region", "Country present but no region mapping",
                   f"{len(no_region)} unmapped: {sorted(no_region)[:6]}")
        # A14: a source contributing several items where EVERY one is undated is a systematic date-
        # extraction gap for that feed (e.g. a publisher whose RSS omits pubDate) — surface it.
        by_src = {}
        for i in items:
            by_src.setdefault(i.get("source", "?"), []).append(i)
        for src, group in by_src.items():
            if len(group) >= 3 and all(not i.get("date") for i in group):
                R.warn("Analysis", "A14_source_all_undated",
                       f"Every item from '{src}' is undated (systematic date gap)", f"{len(group)} items")
        gate_ids = {id(x) for x in o.get("authorisations", [])}
        _vendor = getattr(B, "is_ai_vendor", lambda _i: False)   # A-16: horizon items are never market access
        for i in items:
            if B._is_device_authorisation(i) and id(i) not in gate_ids and not _vendor(i):
                R.err("Analysis", "A04_authorisation_undercount",
                      "A genuine device authorisation is missing from the Authorisation gate", i.get("title", "")[:90])
        fda_expected = sum(1 for i in items if B._is_fda_authorisation(i))
        fda_tagged = sum(1 for i in items if "fda-ai-authorisations" in (i.get("topics") or []))
        if fda_expected != fda_tagged:
            R.err("Analysis", "A05_fda_feed_mismatch", "FDA-authorisations feed disagrees with the FDA rule",
                  f"rule={fda_expected} vs tagged={fda_tagged}")
        for i in o.get("trials", []):
            if i.get("layer") != "clinical":
                R.err("Analysis", "A06_trial_denominator",
                      "A non-clinical item is counted in the 'N AI trials' denominator",
                      f"{i.get('title','?')[:70]} (stage={i.get('layer')})")
        tset = {id(x) for x in o.get("trials", [])}
        for i in o.get("econ", []):
            if id(i) not in tset:
                R.err("Analysis", "A07_econ_subset", "An economic-endpoint trial is not in the trial set",
                      i.get("title", "")[:80])
        if len(o.get("papers", [])) != o["layers"].get("heor", 0):
            R.err("Analysis", "A09_heor_mismatch", "HTA & value tile disagrees with the HEOR stage",
                  f"papers={len(o.get('papers', []))} vs heor={o['layers'].get('heor')}")
        scan = dict(B.clinical_focus(items))
        tcounts = B._topic_counts(items)
        for label, slug in _SPECIALTY_TOPIC.items():
            a, b = scan.get(label, 0), tcounts.get(slug, 0)
            if abs(a - b) >= 2:
                # Self-diagnosing: name the items each counter sees that the other doesn't, so the gap is
                # actionable (decide per item whether the follow-topic under-tags or the specialty-scan
                # over-matches) instead of an opaque "13 vs 10".
                scan_ids = {id(i) for i in items if label in B.clinical_area_of(i)}
                topic_ids = {id(i) for i in items if slug in (i.get("topics") or [])}
                only_scan = [i for i in items if id(i) in (scan_ids - topic_ids)]
                only_topic = [i for i in items if id(i) in (topic_ids - scan_ids)]
                detail = f"specialty-scan={a} vs follow-topic={b}"
                if only_scan:
                    detail += " · scan-only: " + "; ".join(x.get("title", "?")[:38] for x in only_scan[:4])
                if only_topic:
                    detail += " · topic-only: " + "; ".join(x.get("title", "?")[:38] for x in only_topic[:4])
                R.warn("Analysis", "A08_specialty_divergence",
                       f"'{label}' disagrees between the specialty tally and the {slug} follow-topic", detail)
        cov_expected = [i for i in items if i.get("layer") == "access"
                        and any(B.source_is_body(i, k) for k in ("CMS", "NICE", "Federal"))
                        and not B._LITIGATION_RE.search(_lower(i))]
        if len(cov_expected) != len(o.get("coverage_actions", [])):
            R.err("Analysis", "A11_coverage_gate", "Coverage gate disagrees with an independent recomputation",
                  f"recomputed={len(cov_expected)} vs rendered={len(o.get('coverage_actions', []))}")
        # A12: the intended rule is that each item contributes AT MOST ONCE to regulator attribution and
        # at most once to payer attribution. Verify directly: the sum of the per-body tally for a role
        # must equal the number of items independently attributed to that role — if any item were
        # double-counted across two bodies of the same role, the tally-sum would exceed it.
        def _named(b, i, text):          # a body is named by its source, its name or (2.76) an alias in the text
            return (B.source_is_body(i, b) or (b in B.SAFE_TEXT_BODIES and re.search(rf"\b{re.escape(b.lower())}\b", text))
                    or any(a in text for a in getattr(B, "BODY_TEXT_ALIASES", {}).get(b, ())))

        def _prof(i):                    # 2.76: a professional body's guidance never counts a regulator
            return (i.get("etype") or B.classify_evidence(i)[0]) == getattr(B, "PROF_GUIDANCE", None)
        try:
            bodies = B._body_role_counts(items)
            for role in ("regulator", "payer"):
                total = sum(c for _, c in bodies.get(role, []))
                attributed = 0
                for i in items:
                    src = i.get("source", "")
                    text = (src + " " + i.get("title", "") + " " + i.get("summary", "")).lower()
                    if role == "regulator" and _prof(i):
                        continue
                    if any(_named(b, i, text) for b, r in B.BODY_ROLE.items() if r == role):
                        attributed += 1
                if total != attributed:
                    R.err("Analysis", "A12_body_attribution",
                          f"{role} attribution is not one-per-item",
                          f"tally-sum={total} vs items-attributed={attributed}")
        except Exception:
            pass
        # A13 (2.73): the body panels count EVENTS. Recount, per role and body, the distinct events (cluster_id; an
        # unclustered item is its own event) among the items attributed to that body, and compare with the build.
        if "body_events" in o:
            try:
                want = {}
                for i in items:
                    src = i.get("source", "")
                    text = (src + " " + i.get("title", "") + " " + i.get("summary", "")).lower()
                    roles_seen = set()
                    for b in B.BODY_ROLE:
                        if not _named(b, i, text):
                            continue
                        role = B.body_role_for(b, i.get("materiality") or B.materiality(i))
                        if role == "regulator" and _prof(i):
                            continue
                        if role in roles_seen:
                            continue
                        roles_seen.add(role)
                        want.setdefault((role, b), set()).add(i.get("cluster_id") or i.get("id"))
                got = {(role, b): n for role, rows in (o.get("body_events") or {}).items() for b, n in rows}
                want_n = {k: len(v) for k, v in want.items()}
                bad = sorted(k for k in set(got) | set(want_n) if got.get(k, 0) != want_n.get(k, 0))
                if bad:
                    R.err("Analysis", "A13_body_events", "Body event counts disagree with an independent recount",
                          "; ".join(f"{r}/{b}: build={got.get((r, b), 0)} recount={want_n.get((r, b), 0)}"
                                    for r, b in bad[:6]))
            except Exception:
                pass

    # ================= LAYER R — render / source reconciliation =================
    def check_render():
        h = rendered_html
        if not h:
            R._skipped.add("R")   # skipped ≠ passed: no rendered HTML available to reconcile against
            return
        norm = _html.unescape(h)
        n = len(items)
        # R01 — every rendered item-count equals the canonical feed size (2026-12-16: the header reads
        # "N developments (M items)"; 2026-12-19: the Evidence result count reads "N developments (M items) match"
        # before any filter, the items in brackets only where they differ from the developments)
        for pat, where in ((r"·\s*[\d,]+\s*(?:<[^>]+>)?developments?(?:</[^>]+>)?\s*\(([\d,]+)\s*items?\)", "header"),
                           (r'<span id="count"[^>]*><span class="vh">([\d,]+) developments?'
                            r'(?: \(([\d,]+) items?\))? match</span>', "result count")):
            m = re.search(pat, h)
            if not m:
                R.warn("Render", "R00_parse", f"could not read the {where} item count", pat)
                continue
            got = (m.group(2) if m.lastindex and m.lastindex >= 2 and m.group(2) else m.group(1)).replace(",", "")
            if int(got) != n:
                R.err("Render", "R01_item_count", f"Rendered {where} count ≠ feed size",
                      f"rendered={got} vs items={n}")
        # R01 — the header's development count equals the recomputed events (as the Key points)
        m = re.search(r"·\s*([\d,]+)\s*(?:<[^>]+>)?developments?(?:</[^>]+>)?\s*\(", h)
        if not m:
            R.warn("Render", "R00_parse", "could not read the header development count")
        _ev_all = len({i.get("cluster_id") or ("ev-" + str(i.get("id", ""))) for i in items})
        if m and int(m.group(1).replace(",", "")) != _ev_all:
            R.err("Render", "R01_event_count", "Rendered header development count ≠ recomputed events",
                  f"rendered={m.group(1)} vs events={_ev_all}")
        # R01 — the Evidence tab reads "Evidence (N)", N = developments, on every page
        _tabs = re.findall(r'Evidence\s*<span class="tabcount">\(([\d,]+)\)</span>', h)
        if not _tabs:
            R.warn("Render", "R00_parse", "could not read the Evidence tab count")
        for t_ in set(_tabs):
            if int(t_.replace(",", "")) != _ev_all:
                R.err("Render", "R01_event_count", "Evidence tab count ≠ recomputed developments",
                      f"rendered={t_} vs events={_ev_all}")
        # R09 — the header's one visible timestamp and the Briefing dateline's date are the build time (data-built)
        m = re.search(r'data-built="(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})', h)
        d = re.search(r'<p class="dateline">Daily briefing \u00b7 \w+ (\d{1,2}) (\w+) (\d{4})</p>', h)
        u = re.search(r"<b>Updated (\d{2}) (\w{3}) (\d{4}) (\d{2}):(\d{2}) UTC</b>", h)
        import calendar as _cal
        if m and u:
            _mab = {n_: i_ for i_, n_ in enumerate(_cal.month_abbr) if n_}.get(u.group(2), 0)
            if tuple(map(int, m.groups())) != (int(u.group(3)), _mab, int(u.group(1)), int(u.group(4)), int(u.group(5))):
                R.err("Render", "R09_build_time", "Header timestamp ≠ the build time", f"{m.group(0)[12:]} vs {u.group(0)}")
        if m and d:
            _mon = {n_: i_ for i_, n_ in enumerate(_cal.month_name) if n_}.get(d.group(2), 0)
            if tuple(map(int, m.groups()[:3])) != (int(d.group(3)), _mon, int(d.group(1))):
                R.err("Render", "R09_build_time", "Briefing dateline ≠ the build date in the header",
                      f"{m.group(0)[12:]} vs {d.group(0)[30:]}")
        # R02 — embedded ITEMS ids are a subset of the dataset and count matches
        m = re.search(r"const ITEMS=(\[.*?\]);const TOPIC_LABELS=", h, re.S)
        if not m:
            R.warn("Render", "R00_parse", "could not locate embedded ITEMS array")
        else:
            try:
                embedded = json.loads(m.group(1))
            except json.JSONDecodeError as e:
                R.err("Render", "R02_embedded_parse", "Embedded ITEMS is not valid JSON", str(e)[:80])
                embedded = None
            # Shape guard FIRST — a malformed-but-parseable value (e.g. not a list of objects) must not
            # silently degrade into an empty array and masquerade as a count mismatch.
            if embedded is not None and (not isinstance(embedded, list)
                                         or not all(isinstance(e, dict) for e in embedded)):
                R.err("Render", "R02_embedded_shape", "Embedded ITEMS is not a list of objects",
                      f"type={type(embedded).__name__}")
                embedded = None
            if embedded is not None:
                eids = [e.get("id") for e in embedded]
                if len(embedded) != n:
                    R.err("Render", "R02_embedded_count", "Embedded ITEMS count ≠ feed size",
                          f"embedded={len(embedded)} vs items={n}")
                extra = set(eids) - id_set
                if extra:
                    R.err("Render", "R02_embedded_ids", "Embedded ITEMS contain ids absent from the dataset",
                          f"{len(extra)} unknown id(s), e.g. {list(extra)[:3]}")
                # R03 — featured + top-5 ids are actually present in the embedded/rendered payload
                for sl in B.shown_slots(o, build_date):
                    if sl["item"].get("id") not in set(eids):
                        R.err("Render", "R03_featured_rendered", "Featured story id is not in the rendered payload",
                              str(sl["item"].get("id")))
                for it in B.select_top_updates(items):      # K1: entries (one per source document)
                    if it.get("url") and _html.unescape(it["url"]) not in norm:
                        R.err("Render", "R03_top_rendered", "A top-5 ranked item URL is not rendered on the page",
                              it.get("title", "")[:70])
                # R04 — rendered facet values equal the canonical facet values in the data. The embedded
                # ITEMS are the raw internal dicts (json.dumps(items)), so the keys are the internal
                # 'strength' / 'modality', not the export names.
                for field in ("strength", "modality"):
                    data_vals = {i.get(field) for i in items if i.get(field)}
                    emb_vals = {e.get(field) for e in embedded if e.get(field)}
                    if data_vals != emb_vals:
                        R.err("Render", "R04_facet_values", f"Rendered {field} values ≠ dataset values",
                              f"data={sorted(map(str,data_vals))} vs rendered={sorted(map(str,emb_vals))}")
        # R05 — the Briefing's Figure 1 bars and Key points equal the recomputed numbers (2026-12-16; they replace
        # the metric tiles). Figure 1 counts EVENTS per domain (reports of one development grouped), recomputed
        # here from each item's cluster_id (an unclustered item is its own event).
        def _events(layer):
            return len({i.get("cluster_id") or ("ev-" + str(i.get("id", ""))) for i in items
                        if i.get("layer") == layer})
        _pg = [x for x in h.split("<!DOCTYPE html>") if x.strip()]
        home = _pg[0] if _pg else h                  # the Briefing (index.html) is the first page
        for k in B.LAYERS:
            m = re.search(r'data-layer="' + k + r'"[^>]*>.*?data-events="(\d+)"', home, re.S)
            if not m:
                R.warn("Render", "R00_parse", f"could not read the Figure 1 '{k}' bar")
            elif int(m.group(1)) != _events(k):
                R.err("Render", "R05_figure_bar", f"Rendered Figure 1 '{k}' bar ≠ recomputed events",
                      f"rendered={m.group(1)} vs expected={_events(k)}")
        kp = re.search(r'<p class="ofnote">.*?</p>', home, re.S)      # "Of note": shown only when a point holds
        if kp:
            kpt = _html.unescape(kp.group(0))
            for pat, expect, what in ((r"(\d+) developments? (?:was|were) detected", _ev_all, "developments"),
                                      (r"(\d+) (?:was a clinical evidence development|were clinical evidence "
                                       r"developments)", _events("clinical"), "clinical evidence developments")):
                m = re.search(pat, kpt)
                if m and int(m.group(1)) != expect:
                    R.err("Render", "R05_key_point", f"Key point '{what}' ≠ recomputed",
                          f"rendered={m.group(1)} vs expected={expect}")

        # R05 — the key-figure strip above the Key points equals the recomputed numbers (2026-12-16)
        from collections import Counter as _C
        _mat = {}
        for i in items:
            _mat.setdefault(i.get("materiality") or B.materiality(i), set()).add(
                i.get("cluster_id") or ("ev-" + str(i.get("id", ""))))
        _kf_expect = {"developments": _ev_all, "clinical": _events("clinical"),
                      **{k: len(_mat.get(k, ())) for k in B.FORMAL_DECISIONS}} if hasattr(B, "KEY_FIGURES") else {}
        for k, expect in _kf_expect.items():
            # 2026-12-17: each cell states its count (data-v); a zero cell reads "none identified in monitored records"
            m = re.search(r'data-kf="' + k + r'" data-v="(\d+)">(.*?)</li>', home, re.S)
            if not m:
                R.warn("Render", "R00_parse", f"could not read the key figure '{k}'")
                continue
            v, inner = int(m.group(1)), m.group(2)
            shown = re.search(r'<span class="kf-v">(\d+)</span>', inner)
            if v != expect:
                R.err("Render", "R05_key_figure", f"Rendered key figure '{k}' ≠ recomputed",
                      f"rendered={v} vs expected={expect}")
            elif (int(shown.group(1)) != v) if shown else (v != 0 or getattr(B, "NONE_IDENTIFIED", "") not in inner):
                R.err("Render", "R05_key_figure", f"Key figure '{k}' shows a different count than it states",
                      f"data-v={v}, shown={shown.group(1) if shown else _html.unescape(re.sub('<[^>]+>', '', inner))}")
        # R07 — every domain count on every page: developments first, items in small text where they differ
        # (Evidence chips, the Briefing and Analysis domain figures), equal to the recomputed numbers
        for k in B.LAYERS:
            e_, n_ = _events(k), sum(1 for i in items if i.get("layer") == k)
            for m in re.finditer(r'data-layer="' + k + r'" data-items="(\d+)">.*?data-events="(\d+)"', h, re.S):
                if (int(m.group(2)), int(m.group(1))) != (e_, n_):
                    R.err("Render", "R07_domain_units", f"Domain figure '{k}' ≠ recomputed developments / items",
                          f"rendered={m.group(2)}/{m.group(1)} vs {e_}/{n_}")
            for m in re.finditer(r'class="dchip cat" data-layer="' + k + r'"[^>]*>.*?<span class="n">(\d+)'
                                 r'(?:<span class="vh"> developments?</span>)?(?:<span class="ni"> \u00b7 (\d+) items</span>)?'
                                 r'</span>', h, re.S):
                got = (int(m.group(1)), int(m.group(2) or m.group(1)))
                if got != (e_, n_):
                    R.err("Render", "R07_domain_units", f"Evidence chip '{k}' ≠ recomputed developments / items",
                          f"rendered={got} vs {(e_, n_)}")
        # R08 — Analysis A2: the study-design distribution reconciles with the A1 clinical evidence count; the
        # footnote states the covered and the total developments and the remainder (one sentence for design and
        # record status when both cover all of them, 2026-12-19)
        def _design_recon_both(cov_, tot_):
            if not hasattr(B, "clinical_record_status_breakdown"):
                return B.design_reconciliation(cov_, tot_)
            rs = sum(n_ for _l, n_ in B.clinical_record_status_breakdown(items))
            try:
                return B.design_reconciliation(cov_, tot_, rs)
            except TypeError:
                return B.design_reconciliation(cov_, tot_)
        m = re.search(r'<span class="recon" data-covered="(\d+)" data-total="(\d+)">([^<]*)</span>', h)
        if m:
            cov_, tot_ = int(m.group(1)), int(m.group(2))
            exp_design = sum(n_ for _l, n_ in B.clinical_design_breakdown(items))
            if (cov_, tot_) != (exp_design, _events("clinical")):
                R.err("Render", "R08_design_reconciliation", "A2 reconciliation ≠ recomputed design / clinical counts",
                      f"rendered={cov_}/{tot_} vs {exp_design}/{_events('clinical')}")
            elif _html.unescape(m.group(3)) not in {B.design_reconciliation(cov_, tot_), _design_recon_both(cov_, tot_)}:
                R.err("Render", "R08_design_reconciliation", "A2 reconciliation footnote wording", m.group(3))
            if cov_ > tot_:
                R.err("Render", "R08_design_reconciliation", "A2 covers more developments than A1 counts",
                      f"{cov_} > {tot_}")
            # 2.78: the record-status part covers every clinical evidence development (each has a record status)
            if hasattr(B, "clinical_record_status_breakdown") and cov_:
                mr = re.search(r'<span class="rrecon" data-covered="(\d+)" data-total="(\d+)">([^<]*)</span>', h)
                exp_rs = sum(n_ for _l, n_ in B.clinical_record_status_breakdown(items))
                if not mr:
                    R.err("Render", "R08_record_status", "A2 record-status part missing", "")
                elif (int(mr.group(1)), int(mr.group(2))) != (exp_rs, _events("clinical")) \
                        or exp_rs != _events("clinical"):
                    R.err("Render", "R08_record_status", "A2 record status ≠ recomputed clinical evidence events",
                          f"rendered={mr.group(1)}/{mr.group(2)} vs {exp_rs}/{_events('clinical')}")
        elif 'id="an-evidence-generation"' in h:
            R.warn("Render", "R00_parse", "could not read the A2 reconciliation footnote")
        # R11 — 2026-12-17: the A4 data note's source-role line equals the recomputed roles of the Regulatory items
        if hasattr(B, "regulatory_role_counts"):
            mrole = re.search(r'<span class="roles" data-official="(\d+)" data-secondary="(\d+)" '
                              r'data-unconfirmed="(\d+)">([^<]*)</span>', h)
            want_r = B.regulatory_role_counts(items)
            if not mrole:
                if 'id="institutional-assessment"' in h:
                    R.err("Render", "R11_regulatory_roles", "A4 source-role line missing", "")
            else:
                got_r = dict(zip(("official", "secondary", "unconfirmed"), map(int, mrole.groups()[:3])))
                n_reg = sum(1 for i in items if i.get("layer") == "regulation")
                if got_r != want_r or sum(got_r.values()) != n_reg \
                        or _html.unescape(mrole.group(4)) != B.REG_ROLE_LINE.format(**got_r):
                    R.err("Render", "R11_regulatory_roles", "A4 source roles ≠ recomputed regulatory items",
                          f"rendered={got_r} vs {want_r}; {n_reg} regulatory items")
        # R06 — the footer's Reliability line (every page) states the build's failed sources, and Build details
        # the failed, fallback and total counts, as build.json records them
        if hasattr(B, "build_status_counts") and health:
            want = B.build_status_counts(health)
            # 2026-12-17: two statuses, "Publication checks: passed · Source retrieval: complete | partial (N of M failed)"
            got = re.findall(r"Publication checks: passed · Source retrieval: (complete|partial \((\d+) of (\d+) "
                             r"failed\))", norm)
            if not got:
                R.warn("Render", "R00_parse", "could not read the build status (Build details)")
            for full, nf, ns in set(got):
                rf, rs = (0, want["sources"]) if full == "complete" else (int(nf), int(ns))
                if (rf, rs) != (want["failed"], want["sources"]) or (full == "complete") != (not want["failed"]):
                    R.err("Render", "R06_status_line", "Build status ≠ the build's failed sources",
                          f"rendered={full!r} vs failed={want['failed']} of {want['sources']}")
            # 2026-12-20: the status line (footer, Analysis) has no time; the two detailed statuses are in Build details
            upd = re.findall(r"Last update: (all sources retrieved|partial \((\d+) sources? failed\))", norm)
            if not upd:
                R.warn("Render", "R00_parse", "could not read the status line (footer)")
            for full, nf in set(upd):
                if int(nf or 0) != want["failed"]:
                    R.err("Render", "R06_status_line", "Status line ≠ the build's failed sources",
                          f"rendered={full!r} vs failed={want['failed']}")
            if "build validated" in norm.lower():
                R.err("Render", "R06_status_line", "Retired build-status wording on a page", "build validated")
            for m in set(re.findall(r"· (\d+) sources? failed retrieval · (\d+) served from fallback · \d+ undated "
                                    r"this run · (\d+) sources", norm)):
                if tuple(map(int, m)) != (want["failed"], want["fallback"], want["sources"]):
                    R.err("Render", "R06_status_line", "Build details ≠ the build's source counts",
                          f"rendered={m} vs failed={want['failed']} fallback={want['fallback']} "
                          f"sources={want['sources']}")
        # RP01 — the monthly reports follow their switch (read from the written site; a stand-in render has none)
        for _p in (reports_switch_issues(getattr(B, "REPORTS_ENABLED", False), meta["docs_dir"], h)
                   if meta.get("docs_dir") else []):
            R.err("Render", "RP01_reports_switch", "Monthly reports do not match their switch", _p)
        # RP02 — every report link matches its item record (needs the detection log; not checked without it)
        if getattr(B, "REPORTS_ENABLED", False) and meta.get("docs_dir"):
            for _p in report_link_issues(meta["docs_dir"], B, meta.get("record_urls")) or []:
                R.err("Render", "RP02_report_links", "A report link does not match its item record", _p)
        # P01 — five separate pages (2026-12-16): each carries only its own view (a text-only reader sees no
        # other page's content), the shared navigation with itself marked current, and one cite-as line (footer);
        # only the Evidence page embeds the items
        if getattr(B, "SITE_PAGES", None) and "<!DOCTYPE html>" in h:
            pages = [x for x in h.split("<!DOCTYPE html>") if x.strip()]
            if len(pages) != len(B.SITE_PAGES):
                R.err("Render", "P01_pages", f"Expected {len(B.SITE_PAGES)} pages", f"found {len(pages)}")
            for (tab, fn, _l), pg in zip(B.SITE_PAGES, pages):
                views = re.findall(r'id="view-(\w+)" class="view', pg)
                if views != [tab]:
                    R.err("Render", "P01_page_views", f"{fn} must carry only its own view", f"views={views}")
                if pg.count("Cite as:") != 1:
                    R.err("Render", "P01_cite_once", f"{fn} must show the cite-as line once (footer)",
                          f"found {pg.count('Cite as:')}")
                if pg.count('aria-current="page"') != 1 or f'href="{fn}" data-tab="{tab}" aria-current="page"' not in pg:
                    R.err("Render", "P01_nav_current", f"{fn} does not mark itself current in the navigation", fn)
                if ("const ITEMS=" in pg) != (tab == "feed"):
                    R.err("Render", "P01_items_payload", "Only the Evidence page embeds the items", fn)
                if "data-goto=" in pg:
                    R.err("Render", "P01_in_page_route", f"{fn} still routes to another tab inside the page", fn)
                _n_h1 = len(re.findall(r"<h1[\s>]", pg))
                if _n_h1 != 1:
                    R.err("Render", "P01_h1", f"{fn} must have exactly one h1 (its own title)", f"found {_n_h1}")
                nav = re.search(r'<nav class="tabs"[^>]*>(.*?)</nav>', pg, re.S)
                order = re.findall(r'href="([\w./]+)" data-tab=', nav.group(1)) if nav else []
                if order != [f for _t, f, _l in getattr(B, "site_tabs", lambda: B.SITE_PAGES)()]:
                    R.err("Render", "P01_tab_order", f"{fn}: tabs out of order", f"{order}")
                if re.search(r'<p class="sec-l">\s*\d', pg) or re.search(r'<h2[^>]*>\s*\d+[.)]\s', pg):
                    R.err("Render", "P01_section_numbers", f"{fn}: numbered section heading", fn)
            # P02 — Methods: the summary box states the accuracy as the review data give it (with its interval), and
            # every link into Methods names a section or element that exists there
            _pg = {fn: pg for (_t, fn, _l), pg in zip(B.SITE_PAGES, pages)}
            me = _pg.get("methods.html", "")
            if me and hasattr(B, "methods_summary_lines"):
                box = me.split('class="msum"', 1)[1].split("</section>", 1)[0] if 'class="msum"' in me else ""
                got = [_html.unescape(x) for x in re.findall(r"<li>([^<]*)</li>", box)]
                if got != B.methods_summary_lines():
                    R.err("Render", "P02_methods_summary", "Methods summary box ≠ the accuracy from the review data",
                          f"rendered={got}")
                _mids = set(re.findall(r'\bid="([^"]+)"', me))
                for fn, pg in _pg.items():
                    for t in sorted(set(re.findall(r'href="methods\.html#([^"]+)"', pg)) - _mids):
                        R.err("Render", "P02_methods_link", f"{fn} links to a Methods anchor that does not exist", t)

    # ================= LAYER Z — empty-state invariants =================
    def check_empty_states():
        h = rendered_html
        if not h:
            R._skipped.add("Z")   # skipped ≠ passed: no rendered HTML to check empty-states against
            return
        # Z01 — the featured slots rendered are exactly the slots the rule fills (an empty slot is omitted, no filler)
        want = [sl["label"] for sl in B.shown_slots(o, build_date)]
        got = re.findall(r'<span class="art-flag">Featured \u00b7 ([^<]+)</span>', _html.unescape(h))
        if got != want:
            R.err("Empty-state", "Z01_featured_slots", "Rendered featured slots ≠ the slots the rule fills",
                  f"rendered={got} vs expected={want}")
        # Z02 — a domain with no developments renders '0' in Figure 1 (not a blank or an omitted bar)
        for k in B.LAYERS:
            if o["layers"].get(k, 0) == 0 and not re.search(r'data-layer="' + k + r'"[^>]*>.*?data-events="0"', h, re.S):
                R.warn("Empty-state", "Z02_zero_bar", f"'{k}' is 0 but Figure 1 does not clearly render 0")

    # ================= LAYER A (coherence) — stage ↔ evidence-type =================
    def check_coherence():
        for i in items:
            et = i.get("etype") or B.classify_evidence(i)[0]
            stg = i.get("layer")
            for etset, bad_stages, code, msg in _COHERENCE_RULES:
                if et in etset and stg in bad_stages:
                    R.warn("Analysis", code, msg, f"[{stg}] {et}: {i.get('title','')[:70]}")
                    break
            # type↔content guards for the two etypes tightened in the classifier (audit 2026-08-12)
            if et == "Executive move" and not B._EV_EXEC.search(i.get("title", "").lower().replace("-", " ")):
                R.warn("Evidence", "C06_exec_move_no_action",
                       "'Executive move' type without an appointment/departure signal", i.get("title", "")[:70])
            if et == "Preprint" and (i.get("stype") or "") != "Preprint / research":
                R.warn("Evidence", "C07_preprint_wrong_source",
                       "'Preprint' type on a non-preprint source", f"{i.get('title','')[:55]} <{i.get('stype')}>")

    # ================= LAYER X — cross-page invariants =================
    def check_topic_tags():
        for t in B.TOPICS:
            for i in items:
                tagged = t["slug"] in (i.get("topics") or [])
                try:
                    should = bool(t["pred"](i))
                except Exception:
                    continue
                if tagged != should:
                    R.err("Cross-page", "X01_topic_tag_drift", f"Follow-topic '{t['slug']}' tag disagrees with its rule",
                          f"{i.get('title','?')[:55]} tagged={tagged} rule={should}")
                    break

    # ================= LAYER P — classification precision (self-contained fixtures) =================
    def check_classification_precision():
        """Grade the deterministic classifier against a human-reviewed gold set (classification_gold.yaml):
        re-classify each labelled fixture through the SAME pipeline the build uses (B.classify_for_eval)
        and compare stage / source_type / region. This is the precision axis the integrity/reconciliation
        checks cannot see — a mislabeled-but-well-formed item passes everything else. WARN (never blocks)
        if accuracy on any graded dimension drops below threshold, and name every mismatch so a regression
        points at the exact item. Self-contained + deterministic: runs every build, no network."""
        import os, json
        gold_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "classification_gold.json")
        try:
            gold = (json.load(open(gold_path, encoding="utf-8")) or {}).get("items", [])
        except FileNotFoundError:
            R.warn("Precision", "P00_gold_missing", "classification_gold.json not found — precision ungraded")
            return
        if not gold or not hasattr(B, "classify_for_eval"):
            return
        # dimension → (gold key, always-graded?, floor). Sparse facets (region/decision/payer) are graded
        # only where the gold sets a non-empty expected value.
        DIMS = (("stage", "expect_stage", True, 0.95),
                ("source_type", "expect_source_type", True, 0.95),
                ("evidence_type", "expect_evidence_type", True, 0.95),
                ("strength", "expect_strength", True, 0.95),
                ("region", "expect_region", False, 0.90),
                ("decision_type", "expect_decision_type", False, 0.90),
                ("payer_type", "expect_payer_type", False, 0.90),
                ("materiality", "expect_materiality", False, 0.90),     # 2.63
                ("design", "expect_design", False, 0.90),               # 2.77
                ("heor_subtype", "expect_heor_subtype", False, 0.90))
        tot = {d[0]: 0 for d in DIMS}
        ok = {d[0]: 0 for d in DIMS}
        miss = {d[0]: [] for d in DIMS}
        for g in gold:
            raw = {"title": g.get("title", ""), "source": g.get("source", ""), "url": g.get("url", ""),
                   "declared_layer": g.get("declared_layer", ""), "gnews": bool(g.get("gnews")),
                   "pubtype": g.get("pubtype") or []}
            got = B.classify_for_eval(raw)
            # 2.80: graded as run_precision grades it: the relevance gate, then the Adjacent AI gate, read with the
            # row's summary terms (a row without them is graded on its title-decidable test only)
            _txt = " ; ".join(g.get("summary_terms") or [])
            if hasattr(B, "relevance_gate") and not B.relevance_gate([dict(raw, layer=raw["declared_layer"],
                                                                          summary=_txt)]):
                got = dict(got, stage="(excluded)")
            elif hasattr(B, "graded_adjacent_reason") and B.graded_adjacent_reason(raw, got.get("stage"), _txt,
                                                                                    title_only=not _txt):
                got = dict(got, stage="(excluded)")
            for dim, exp_key, always, _floor in DIMS:
                exp = g.get(exp_key, "")
                if not always and not exp:
                    continue                      # sparse facet: grade only where an expected value is set
                tot[dim] += 1
                if got.get(dim) == exp:
                    ok[dim] += 1
                else:
                    miss[dim].append(f"{g.get('title','?')[:44]} → got {got.get(dim)!r}, expected {exp!r}")
        for dim, _exp_key, _always, floor in DIMS:
            if tot[dim] == 0:
                continue
            acc = ok[dim] / tot[dim]
            if acc < floor:
                detail = f"{ok[dim]}/{tot[dim]} = {acc:.0%} (floor {floor:.0%}). " + "; ".join(miss[dim][:8])
                R.warn("Precision", f"P01_{dim}_precision",
                       f"Classification {dim} accuracy {acc:.0%} below {floor:.0%} vs gold set", detail)

    # ================= LAYER Q — low-confidence boundary queue (surveillance, not a defect) =========
    def check_boundary_queue():
        """Active surveillance of the classifier's LEAST-CERTAIN calls. Integrity/precision checks
        confirm consistency and catch regressions on known cases; this instead lists the items where a
        deterministic rule was on a boundary — stage reclassified in refinement, unresolved gnews
        provenance, ambiguous geography, an evidence-type fallback, or competing stage signals — so a
        human eyeballs exactly those, not random ordinary items. NOT errors/warnings: it populates a
        separate review_queue rendered in the report, and is the on-ramp to the rolling gold."""
        if not hasattr(B, "boundary_reasons"):
            return
        for i in items:
            reasons = B.boundary_reasons(i)
            if not reasons:
                continue
            R.review_queue.append({
                "title": (i.get("title") or "")[:110],
                "publisher": i.get("source") or i.get("publisher") or "",
                "stage": i.get("layer", ""),
                "source_type": i.get("stype") or "",
                "evidence_type": i.get("etype", ""),
                "strength": i.get("strength", ""),
                "region": i.get("region", ""),
                "url": i.get("url", ""),
                "reasons": reasons,
            })
        # keep the queue focused: newest / highest-signal first, capped so the email stays scannable.
        # A-15: multi-hop (>= 2 refiner reclassifications) items rank first so the cap can never drop them.
        R.review_queue.sort(key=lambda r: (any(x.startswith("multi-hop") for x in r["reasons"]),
                                           len(r["reasons"])), reverse=True)
        R.review_queue = R.review_queue[:_REVIEW_QUEUE_MAX]

    def check_eval_freshness():
        """Q01/Q02 — the public eval reports and the human review loop must not go silently stale."""
        import os
        root = meta.get("eval_root") or os.path.dirname(os.path.abspath(__file__))
        for code, title, detail in eval_freshness_issues(root, build_date):
            R.warn("Evaluation", code, title, detail)
        import os as _os
        try:
            _log = json.load(open(_os.path.join(root, "corrections.json"), encoding="utf-8"))
        except (OSError, ValueError):
            _log = {"entries": []}
        try:
            _cl = open(_os.path.join(root, "CHANGELOG.md"), encoding="utf-8").read()
        except OSError:
            _cl = ""
        if meta.get("taxonomy_version"):
            for code, title, detail in corrections_issues(_log, _cl, meta["taxonomy_version"]):
                R.warn("Evaluation", code, title, detail)
        _txt = re.sub(r"<[^>]+>", "", rendered_html or "")
        for code, title, detail in accuracy_taxonomy_issues(meta.get("accuracy_stats"), _txt):
            R.err("Evaluation", code, title, detail)

    def check_publish_list():
        """R10 (ERROR) — every internal footer link resolves to a file the build wrote and the daily workflow
        publishes (a written-but-unpublished page is a 404 on the live site)."""
        import os
        from pathlib import Path
        root = meta.get("eval_root") or os.path.dirname(os.path.abspath(__file__))
        wf = Path(root) / ".github" / "workflows" / "daily.yml"
        if not meta.get("docs_dir") or not wf.is_file():
            R._skipped.add("R")
            return
        d = Path(meta["docs_dir"])
        pages = {p.name: p.read_text(encoding="utf-8") for p in d.glob("*.html")}
        bad = footer_link_issues(pages, d, publish_patterns(wf.read_text(encoding="utf-8")))
        if bad:
            R.err("Render", "R10_footer_link", "A footer link points to a file that is not written or not published",
                  "; ".join(f"{fn}: {href} ({why})" for fn, href, why in bad[:8]))

    def check_feed_log_write():
        """L01 — the private detection-log write failed (A-25). Today's new rows were NOT logged; the prospective corpus
        has a hole for this date unless the write is redone. Alert-only, like every check here."""
        fl = meta.get("feed_log") or {}
        if fl.get("write_ok") is False:
            R.warn("Pipeline", "L01_feed_log_write_failed",
                   f"the detection log was not written to the private store ({fl.get('write_error')})",
                   f"{fl.get('write_attempts', 0)} attempt(s); {fl.get('new', '?')} new row(s) from this build "
                   "are missing from the prospective corpus. Re-run the build (or the log step) once storage "
                   "is reachable.")

    def check_source_health():
        """B01 — the headline source-health numbers (page, build.json, health) must equal a recomputation from
        the published items and each source's configured cadence (2026-12-08)."""
        tiers, sh = (health or {}).get("source_tiers"), (health or {}).get("source_health")
        if not tiers or not sh:
            return                                    # older health shape: nothing to reconcile
        by_src = {}
        for i in items:
            by_src[i.get("source")] = by_src.get(i.get("source"), 0) + 1
        daily = [n for n, t in tiers.items() if t == "daily"]
        periodic = [n for n, t in tiers.items() if t != "daily"]
        searches_daily = sorted(n for n in (health.get("news_searches") or []) if tiers.get(n) == "daily")
        if searches_daily:                            # decision 1 (2026-12-08): news searches are never "daily"
            R.err("Build health", "B01_source_health_mismatch", "A news search is counted as a daily source",
                  f"{len(searches_daily)} news search(es) with daily health cadence")
        mine = {"daily_updated": sum(1 for n in daily if by_src.get(n)), "daily_expected": len(daily),
                "weekly_monthly_search": len(periodic),
                "weekly_monthly_search_updated": sum(1 for n in periodic if by_src.get(n)),
                "failed": len(health.get("failed", [])), "fallback": len(health.get("fallback", []))}
        diff = {k: (sh.get(k), v) for k, v in mine.items() if sh.get(k) != v}
        if diff:
            R.err("Build health", "B01_source_health_mismatch", "Source-health numbers differ from a recomputation",
                  "; ".join(f"{k}: reported {a}, recomputed {b}" for k, (a, b) in diff.items()))
        if rendered_html:
            m = re.search(r'bh-v">(\d+)/(\d+)</div>\s*<div class="bh-l">daily sources had new items', rendered_html)
            if m and (int(m.group(1)), int(m.group(2))) != (mine["daily_updated"], mine["daily_expected"]):
                R.err("Build health", "B01_source_health_mismatch", "Page daily-source line differs from a recomputation",
                      f"page {m.group(1)}/{m.group(2)} vs {mine['daily_updated']}/{mine['daily_expected']}")
        from pathlib import Path
        bj = Path(meta["docs_dir"]) / "build.json" if meta.get("docs_dir") else None
        if bj and bj.exists():
            try:
                man = json.loads(bj.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                man = {}
            pairs = (("daily_sources_updated", "daily_updated"), ("daily_sources_expected", "daily_expected"),
                     ("weekly_monthly_search_sources", "weekly_monthly_search"),
                     ("weekly_monthly_search_sources_updated", "weekly_monthly_search_updated"),
                     ("weekly_monthly_sources", "weekly_monthly_search"),          # alias (G1)
                     ("weekly_monthly_sources_updated", "weekly_monthly_search_updated"),
                     ("failed_sources", "failed"), ("fallback_sources", "fallback"))
            bad = [f"{k}={man.get(k)} vs {mine[f]}" for k, f in pairs if k in man and man.get(k) != mine[f]]
            if bad:
                R.err("Build health", "B01_source_health_mismatch", "build.json source health differs from a recomputation",
                      "; ".join(bad))

    def check_source_status():
        """B04 — the source status counts (2026-12-16: by source type and jurisdiction group) must equal a recomputation
        from the published items and each source's failed / fallback / QA-drop record, sum to the expected sources,
        agree with the failed and fallback counts, and match build.json and the Build health tables."""
        ss, kinds = (health or {}).get("source_status"), (health or {}).get("source_kinds")
        if not ss or not kinds:
            return
        statuses = tuple(B.SOURCE_STATUSES)
        by_src = {}
        for i in items:
            by_src[i.get("source")] = by_src.get(i.get("source"), 0) + 1
        failed, fb = set(health.get("failed") or []), set(health.get("fallback") or [])
        qa = health.get("qa_dropped_by_source") or {}
        zero = lambda: {st: 0 for st in statuses}
        tot, by_t, by_g = zero(), {}, {}
        for n, (t, g) in kinds.items():
            st = ("failed" if n in failed else "fallback" if n in fb else "updated" if by_src.get(n)
                  else "validation failure" if qa.get(n) else "no new items")
            tot[st] += 1
            by_t.setdefault(t, zero())[st] += 1
            by_g.setdefault(g, zero())[st] += 1
        mine = {"totals": tot, "by_type": by_t, "by_jurisdiction_group": by_g}
        problems = []
        for dim in ("totals", "by_type", "by_jurisdiction_group"):
            if json.dumps(ss.get(dim), sort_keys=True) != json.dumps(mine[dim], sort_keys=True):
                problems.append(f"{dim} differs from a recomputation")
        if sum(tot.values()) != health.get("expected", sum(tot.values())):
            problems.append(f"statuses sum to {sum(tot.values())}, expected sources {health.get('expected')}")
        if tot["failed"] != len(failed) or tot["fallback"] != len(fb):
            _unk = len((failed | fb) - set(kinds))
            problems.append("failed / fallback differ from the health counts"
                            + (f" ({_unk} failed or fallback name(s) match no configured source)" if _unk else ""))
        from pathlib import Path
        bj = Path(meta["docs_dir"]) / "build.json" if meta.get("docs_dir") else None
        if bj and bj.exists():
            try:
                man = json.loads(bj.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                man = {}
            mss = man.get("source_status")
            if mss is not None:
                if json.dumps(mss, sort_keys=True) != json.dumps(mine, sort_keys=True):
                    problems.append("build.json source_status differs from a recomputation")
                t = mss.get("totals") or {}
                if ("sources_expected" in man and sum(t.values()) != man["sources_expected"]) or                         ("failed_sources" in man and t.get("failed") != man["failed_sources"]) or                         ("fallback_sources" in man and t.get("fallback") != man["fallback_sources"]):
                    problems.append("build.json source_status does not reconcile with its source totals")
        if rendered_html and re.search(r'<table class="dtab[^"]*\bsst"', rendered_html):
            for cap, dim in (("Source status by type", "by_type"),
                             ("Source status by jurisdiction group", "by_jurisdiction_group")):
                m = re.search(r'<caption>' + re.escape(cap) + r'</caption>.*?<tbody>(.*?)</tbody>', rendered_html, re.S)
                if not m:
                    problems.append(f"page table missing: {cap}")
                    continue
                want = {k: [r[st] for st in statuses] + [sum(r.values())] for k, r in mine[dim].items()}
                want["All sources"] = [tot[st] for st in statuses] + [sum(tot.values())]
                got = {_html.unescape(k): [int(x) for x in re.findall(r"<td>(\d+)</td>", cells)]
                       for k, cells in re.findall(r'<th scope="row">(.*?)</th>((?:<td>\d+</td>)+)</tr>', m.group(1))}
                if got != want:
                    problems.append(f"page table '{cap}' differs from a recomputation")
        if problems:
            R.err("Build health", "B04_source_status_mismatch", "Source status counts do not reconcile",
                  "; ".join(problems))

    def check_coverage_classified():
        """B02 (WARN) — a source in the coverage table with jurisdiction "Unclassified": a new or renamed source in
        configuration without a (known) `jurisdiction` field (2026-12-08 decision 5; field since 2026-12-09). The
        detail goes to the private email report only. Rows come from the build
        (meta["coverage_rows"], in memory: the source list is not published)."""
        rows = meta.get("coverage_rows")
        if not rows:
            return
        unc = sorted(r.get("source", "") for r in rows if (r.get("jurisdiction") or "").strip() == "Unclassified")
        if unc:
            R.warn("Coverage", "B02_source_unclassified",
                   "A source has no jurisdiction rule (shown as Unclassified on the coverage page)",
                   f"{len(unc)} source(s): " + "; ".join(unc) + " — add a jurisdiction field to its entry in the private configuration")

    def check_coverage_page():
        """B03 (ERROR) — the published coverage page (docs/coverage.html) has a row for every jurisdiction.
        B05 (ERROR) — every published jurisdiction count is the same number with the same noun."""
        import html as _h
        from pathlib import Path
        if not meta.get("docs_dir"):
            return
        p = Path(meta["docs_dir"]) / "coverage.html"
        if not p.exists():
            return
        page = p.read_text(encoding="utf-8")
        missing = [label for _, label in B.COV_JURISDICTIONS if f'<th scope="row">{_h.escape(label)}</th>' not in page]
        if missing:
            R.err("Coverage", "B03_coverage_jurisdiction_missing", "A jurisdiction is missing from the coverage page",
                  f"{len(missing)} missing: " + "; ".join(missing))
        d = Path(meta["docs_dir"])
        pages = {fn: (d / fn).read_text(encoding="utf-8") for fn in
                 ("index.html", "analysis.html", "evidence.html", "methods.html", "about.html", "coverage.html")
                 if (d / fn).exists()}
        bad = jurisdiction_count_issues(pages)
        if bad:
            R.err("Coverage", "B05_jurisdiction_counts", "The published jurisdiction counts do not agree",
                  "; ".join(bad))

    def check_build_identity():
        """I01 (ERROR) — every page (Briefing, Analysis, Evidence, Methods, About, coverage), build.json and every CSV
        and JSON row carry the same build_id and generated_at. I02 (ERROR) — the headline totals agree across the
        pages and with the CSV / JSON rows: developments and items, each domain's developments and items, and the
        formal-decision counts (developments and items)."""
        import csv as _csv, io as _io, json as _json
        from pathlib import Path
        if not meta.get("docs_dir"):
            return
        d = Path(meta["docs_dir"])
        bj = d / "build.json"
        if not bj.exists():
            R._skipped.add("I")
            return
        man = _json.loads(bj.read_text(encoding="utf-8"))
        ref = (str(man.get("build_id", "")), str(man.get("generated_at", "")))
        bad = []

        def _same(where, bid, gen):
            if (str(bid), str(gen)) != ref:
                bad.append(f"{where}: {bid} / {gen}")
        pages = {}
        for fn in ("index.html", "analysis.html", "evidence.html", "methods.html", "about.html", "coverage.html"):
            f = d / fn
            if not f.exists():
                bad.append(f"{fn}: missing")
                continue
            pages[fn] = f.read_text(encoding="utf-8")
            b_ = re.search(r'<meta name="build-id" content="([^"]*)">', pages[fn])
            g_ = re.search(r'<meta name="generated-at" content="([^"]*)">', pages[fn])
            _same(fn, b_.group(1) if b_ else "(none)", g_.group(1) if g_ else "(none)")
            bt = re.search(r'data-built="([^"]*)"', pages[fn])
            if bt and bt.group(1) != ref[1]:
                bad.append(f"{fn} header time: {bt.group(1)}")
        jf, cf = d / "data" / "feed-latest.json", d / "data" / "feed-latest.csv"
        jrows, crows = None, None
        if jf.exists():
            js = _json.loads(jf.read_text(encoding="utf-8"))
            _same("feed-latest.json", js.get("build_id", "(none)"), js.get("generated_at", "(none)"))
            jrows = js.get("items") or []
            for r_ in {(r_.get("build_id"), r_.get("generated_at")) for r_ in jrows}:
                _same("feed-latest.json rows", *r_)
        else:
            bad.append("feed-latest.json: missing")
        if cf.exists():
            crows = list(_csv.DictReader(_io.StringIO(cf.read_text(encoding="utf-8-sig"))))
            for r_ in {(r_.get("build_id"), r_.get("generated_at")) for r_ in crows}:
                _same("feed-latest.csv rows", *r_)
        else:
            bad.append("feed-latest.csv: missing")
        if bad:
            R.err("Identity", "I01_build_identity", "Pages and exports do not carry one build identity",
                  f"build.json {ref[0]} / {ref[1]} vs " + "; ".join(bad[:8]))

        # ---- I02 headline totals --------------------------------------------------------------------------
        if not crows:
            return
        n = len(crows)
        ev = lambda rows: len({r_.get("cluster_id") for r_ in rows})
        tot = (ev(crows), n)
        mism = []

        def _cmp(where, got, want):
            if got != want:
                mism.append(f"{where}: {got} vs exports {want}")
        _cmp("build.json items_published", man.get("items_published"), n)
        if jrows is not None:
            _cmp("JSON rows", len(jrows), n)
            _cmp("JSON count", js.get("count"), n)
            _cmp("JSON developments", ev(jrows), tot[0])
        for fn, h in pages.items():
            if fn == "coverage.html":
                continue
            m = re.search(r"·\s*([\d,]+)\s*(?:<[^>]+>)?developments?(?:</[^>]+>)?\s*\(([\d,]+)\s*items?\)", h)
            if m:
                _cmp(f"{fn} header", (int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))), tot)
            else:
                mism.append(f"{fn} header: not found")
            for t_ in set(re.findall(r'Evidence\s*<span class="tabcount">\(([\d,]+)\)</span>', h)):
                _cmp(f"{fn} Evidence tab", int(t_.replace(",", "")), tot[0])
        # domain counts: the Briefing legend and A1 carry data-layer / data-items / data-events
        by = {}
        for r_ in crows:
            by.setdefault(r_.get("stage"), []).append(r_)
        for fn, pat in (("index.html", r'<a class="dsl"[^>]*data-layer="(\w+)" data-items="(\d+)">.*?data-events="(\d+)"'),
                        ("analysis.html", r'<a class="hb"[^>]*data-layer="(\w+)" data-items="(\d+)">.*?data-events="(\d+)"')):
            hits = re.findall(pat, pages.get(fn, ""))
            if not hits:
                mism.append(f"{fn} domain counts: not found")
            for k, it, e_ in hits:
                rows = by.get(k, [])
                _cmp(f"{fn} {k}", (int(e_), int(it)), (ev(rows), len(rows)))
        # formal decisions: the Briefing strip (developments, items in small text) and the A6 cells
        bym = {}
        for r_ in crows:
            bym.setdefault(r_.get("materiality"), []).append(r_)
        for k in B.FORMAL_DECISIONS:
            m = re.search(r'<li class="kf-c" data-kf="' + k + r'" data-v="(\d+)">.*?</li>',
                          pages.get("index.html", ""), re.S)
            if not m:
                continue
            sm = re.search(r'class="kf-s">(\d+) items<', m.group(0))
            rows = bym.get(k, [])
            _cmp(f"Briefing {k}", (int(m.group(1)), int(sm.group(1)) if sm else int(m.group(1))), (ev(rows), len(rows)))
        a6 = pages.get("analysis.html", "")
        if 'class="dtab dtab-fit a6"' in a6:
            body = a6.split('class="dtab dtab-fit a6"', 1)[1].split("</tbody>", 1)[0]
            lbl2k = {_html.unescape(v): k for k, v in B.FIG_LAYER_LABEL.items()}
            for lab, cells in re.findall(r'<tr><th scope="row">([^<]+)</th>(.*?)</tr>', body, re.S):
                k = lbl2k.get(_html.unescape(lab))
                if not k:
                    continue
                tds = re.findall(r"<td[^>]*>(.*?)</td>", cells, re.S)[1:]
                for (mk, _l), td in zip(B.A6_COLS, tds):
                    v = re.match(r"(\d+)\u2020?(?:<span class=\"vh\"> developments?</span>)?(?:<span class=\"tpi\"> · (\d+) "
                                 r"items</span>)?$", _html.unescape(td))
                    rows = [r_ for r_ in by.get(k, []) if r_.get("materiality") == mk]
                    if v:
                        _cmp(f"A6 {k} {mk}", (int(v.group(1)), int(v.group(2) or v.group(1))), (ev(rows), len(rows)))
        if mism:
            R.err("Identity", "I02_totals_mismatch", "Headline totals differ between pages and exports",
                  "; ".join(mism[:8]))

    # ---- layered execution with dependency short-circuit ----
    integrity = (check_fields, check_routes)
    scope_facets = (check_scope, check_facets, check_provenance, check_dates,
                    check_duplicates, check_classification_precision, check_boundary_queue,
                    check_eval_freshness, check_feed_log_write, check_source_health, check_source_status, check_coverage_classified,
                    check_coverage_page, check_build_identity, check_publish_list)
    aggregates = (check_home, check_analysis, check_coherence, check_render, check_empty_states, check_topic_tags)

    for fn in integrity + scope_facets:
        _safe(fn)
    R.checks_run = 7
    if any(i.code in _INTEGRITY_CODES for i in R.errors):
        # skipped ≠ passed: item integrity failed, so downstream layers did NOT run
        R._skipped.update({"H", "A", "R", "Z", "X"})
    else:
        for fn in aggregates:
            _safe(fn)
        R.checks_run = 12
    # finalise the skipped-layer list in canonical order (H → A → R → Z → X)
    R.layers_skipped = [ly for ly in ("H", "A", "R", "Z", "X") if ly in R._skipped]
    return R


# Injectable synthetic defects for the opt-in self-test. Each mutates a COPY of the items and must
# produce EXACTLY its own code (asserted via a baseline→injected delta). Only integrity-class defects
# are offered: they short-circuit the aggregate layers, so the delta is a single clean code with no
# incidental downstream noise. The published dataset/feed/page are NEVER touched — this runs on a copy.
_SELFTEST_CODES = ("E04_duplicate_url", "E05_future_date", "E06_bad_stage")


def _inject(copy_items, code):
    if code == "E04_duplicate_url" and len(copy_items) > 1:
        copy_items[1] = dict(copy_items[1]); copy_items[1]["url"] = copy_items[0]["url"]
    elif code == "E05_future_date":
        copy_items[0] = dict(copy_items[0]); copy_items[0]["date"] = "2099-01-01"
    elif code == "E06_bad_stage":
        copy_items[0] = dict(copy_items[0]); copy_items[0]["layer"] = "__selftest_bad_stage__"


def run_selftest(items, o, health, meta, B, rendered_html=None, expected_code="E04_duplicate_url"):
    """Prove the alarm path end-to-end WITHOUT touching production. Runs validation on a clean copy
    (baseline) and on a copy with one synthetic defect injected, then asserts the injection adds
    EXACTLY `expected_code` and nothing else. Returns (injected_report, detected, delta, expected)."""
    if expected_code not in _SELFTEST_CODES:
        expected_code = "E04_duplicate_url"
    m = dict(meta, check_links=False)
    baseline = run_validation([dict(i) for i in items], o, health, dict(m), B, rendered_html)
    base_codes = set(baseline.status_dict()["codes"])

    copy_items = [dict(i) for i in items]
    _inject(copy_items, expected_code)
    o_copy = B.overview_stats(copy_items)
    injected = run_validation(copy_items, o_copy, health, dict(m), B, rendered_html)
    inj_codes = set(injected.status_dict()["codes"])

    delta = inj_codes - base_codes
    detected = (delta == {expected_code})
    injected.meta["selftest_banner"] = (
        f"SELF-TEST — injected {expected_code} into a validation-only copy; the published feed, page and "
        f"docs/validation.json are untouched. Injection added exactly the expected code: {detected}"
        + ("" if detected else f" (got delta {sorted(delta)})") + ".")
    return injected, detected, delta, expected_code
