"""Monthly reports (the Reports tab). Off by default: build.REPORTS_ENABLED is False, and a daily build then neither
imports this module nor writes anything under docs/reports/.

A report version is one data file, YYYY-MM-vN.json, whose content never changes once published. Pages are rendered from
the data files; a correction or a late addition is a new version with its own files. The reports are retrospective or
live (a month the monitor covered as it happened); the two are never compared.

Local preview: python build.py --reports-preview --reports-data DIR --reports-out DIR   (DIR outside this repository)
"""
import calendar, copy, csv, html, io, json, os, re, shutil, subprocess, tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

LIVE_SITE = "https://asarmah123.github.io/ai-health-evidence-monitor/"
FILE_RE = re.compile(r"^(\d{4}-\d\d)-v(\d+(?:\.\d+)?)\.json$")
KINDS = {"decision": "Decision", "consultation_guidance": "Consultation or guidance"}
CHANGE_TYPES = {"formal_decision": "New formal decision", "fda_list": "FDA list update", "correction": "Correction"}
CLOSE_DAYS = 120                  # late additions close this many days after month end; errors are corrected any time
FIRST_DAY = 10                    # a live month's first version uses data to this day after month end
TRIALS_FROM = "2026-12"           # RCTs and prospective studies are reported from this month
SHOWN = 5                         # rows shown before "Show N more"
CODES_LINE = "Codes and payment amounts are in each linked rule."
REVIEWED = "Listed after review by the maintainer."
NOT_COMPARABLE = "not comparable with live reports"
NO_ACCURACY = "The site\u2019s accuracy figure does not apply to retrospective reports."
_CODE_OR_AMOUNT = re.compile(r"[$\u20ac\u00a3]\s?\d|\b[A-Z]\d{4}\b|\b\d{5}\b|\b\d{4}[A-Z]\b")


# ------------------------------------------------------------------------------------------------------------ dates
def _d(s):
    return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()


def long_date(s):
    d = _d(s)
    return f"{d.day} {calendar.month_name[d.month]} {d.year}"


def month_name(m):
    return f"{calendar.month_name[int(m[5:7])]} {m[:4]}"


def month_end(m):
    y, n = int(m[:4]), int(m[5:7])
    return date(y, n, calendar.monthrange(y, n)[1])


def additions_close(m):
    return month_end(m) + timedelta(days=CLOSE_DAYS)


def version_key(v):
    return tuple(int(x) for x in str(v).split("."))


def whole_month(r):
    return r["period"]["from"] == r["month"] + "-01" and _d(r["period"]["to"]) == month_end(r["month"])


# ------------------------------------------------------------------------------------------------------------- data
def load(folder):
    """{"panel": {...}, "months": {month: [versions, newest first]}} from the data folder. A row of a reviewed list
    that the maintainer has not confirmed is dropped here, so it cannot reach a page or a download."""
    folder, months = Path(folder), {}
    for p in sorted(folder.glob("*.json")):
        m = FILE_RE.match(p.name)
        if not m:
            continue
        r = json.loads(p.read_text(encoding="utf-8"))
        if (r.get("month"), str(r.get("version"))) != m.groups():
            raise ValueError(f"{p.name}: month or version differs from the file name")
        for k in ("economic", "trials"):
            r[k] = [x for x in r.get(k) or [] if x.get("confirmed") is True]
        if r["month"] < TRIALS_FROM:
            r["trials"] = []
        pdf = p.with_suffix(".pdf")
        r["_pdf"] = str(pdf) if pdf.exists() else ""
        months.setdefault(r["month"], []).append(r)
    for v in months.values():
        v.sort(key=lambda r: version_key(r["version"]), reverse=True)
    pf = folder / "panel.json"
    panel = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else {}
    # 2.84: errata (errata.json): a correction of wording that keeps the version; the version's own files are unchanged
    ef = folder / "errata.json"
    errata = json.loads(ef.read_text(encoding="utf-8")) if ef.exists() else []
    for e in errata:
        for r in months.get(e.get("month"), []):
            if str(r["version"]) == str(e.get("version")):
                r.setdefault("_errata", []).append(e)
    return {"panel": panel, "months": dict(sorted(months.items(), reverse=True)), "errata": errata}


def n_provisions(r):
    return sum(len(x["provisions"]) for x in r["payment"])


def issues(r):
    """Problems in one version: every stated count must equal the rows behind it; links, dates and wording rules."""
    c, out = r["counts"], []
    name = f"{r['month']} version {r['version']}"

    def bad(msg):
        out.append(f"{name}: {msg}")
    dec = [x for x in r["regulatory"] if x["kind"] == "decision"]
    con = [x for x in r["regulatory"] if x["kind"] == "consultation_guidance"]
    if c["formal_decisions"] != n_provisions(r) + len(dec):
        bad(f"formal decisions {c['formal_decisions']} != {n_provisions(r)} provisions + {len(dec)} regulatory decisions")
    # the regulatory figure counts every regulatory development of the month; the list is the part with an official page
    if not len(con) <= c["consultations_guidance"] <= c["regulatory_items"] - len(dec):
        bad(f"consultations and guidance {c['consultations_guidance']} of {c['regulatory_items']} does not fit "
            f"{len(con)} listed and {len(dec)} decisions")
    if len(r["regulatory"]) > c["regulatory_items"]:
        bad(f"{len(r['regulatory'])} regulatory items listed, {c['regulatory_items']} counted")
    if c["sources"] > c["sources_configured"]:
        bad(f"{c['sources']} sources contributed, {c['sources_configured']} configured")
    fda = r["fda_list"]
    if c["fda_list"] != len({x["number"] for x in fda["rows"]}) or len(fda["rows"]) != c["fda_list"]:
        bad(f"FDA list count {c['fda_list']} != {len(fda['rows'])} rows")
    nums = {x["number"] for x in fda["rows"]}
    both = sum(1 for x in dec if any(n in x["url"] for n in nums))
    if c["fda_overlap"] != both:
        bad(f"{c['fda_overlap']} stated as counted in both lines, {both} found")
    if c["developments"] > c["items"]:
        bad("more developments than items")
    a, z = r["period"]["from"], r["period"]["to"]
    for x in r["payment"] + r["regulatory"] + fda["rows"] + r["economic"] + r["trials"]:
        if not a <= x["date"] <= z:
            bad(f"dated outside the period: {x.get('title') or x.get('instrument') or x.get('number')}")
        if not x["url"].startswith("https://"):
            bad(f"no https link: {x['url']}")
    for x in r["regulatory"]:
        if x["kind"] not in KINDS:
            bad(f"unknown kind {x['kind']}")
        if x.get("official_page") is not True:
            bad(f"official page not confirmed: {x['title']}")
    for x in r["payment"]:
        for p in x["provisions"]:
            if not re.match(r"https://www\.federalregister\.gov/\S+#[hp]-\d+$", p["url"]):
                bad(f"provision without a passage link: {p['name']}")
            if _CODE_OR_AMOUNT.search(p["name"]):
                bad(f"code or amount in a provision name: {p['name']}")
        if _CODE_OR_AMOUNT.search(x["instrument"]):
            bad(f"code or amount in an instrument name: {x['instrument']}")
    if not r["retrospective"] and version_key(r["version"]) == (1,) and (
            _d(r["published"]) < month_end(r["month"]) + timedelta(days=FIRST_DAY)):
        bad(f"first version published before day {FIRST_DAY} after month end")
    if version_key(r["version"]) > (1,):
        ch = r.get("changes") or []
        if not ch:
            bad("a later version must say what changed")
        for x in ch:
            if x.get("type") not in CHANGE_TYPES:
                bad(f"not a reason for a new version: {x.get('type')}")
            elif x["type"] != "correction" and _d(r["published"]) > additions_close(r["month"]):
                bad(f"addition after additions closed ({additions_close(r['month'])})")
    return out


def errata_issues(data):
    """2.84: an erratum names a published version, is dated on or after it, and replaces text the version holds."""
    out = []
    for e in data.get("errata") or []:
        name = f"erratum {e.get('month')} version {e.get('version')} ({e.get('date')})"
        r = next((r for r in data["months"].get(e.get("month"), []) if str(r["version"]) == str(e.get("version"))), None)
        if r is None:
            out.append(f"{name}: no such version")
            continue
        if not e.get("what") or e.get("date", "") < r["published"]:
            out.append(f"{name}: needs a description and a date on or after the version ({r['published']})")
        for old, _new in e.get("replace") or []:
            if not any(old in n for n in r.get("notes") or []):
                out.append(f"{name}: text to replace not found: {old}")
    return out


def all_issues(data):
    out = [p for vs in data["months"].values() for r in vs for p in issues(r)] + errata_issues(data)
    out += [f"{u['month']}: announced before day {FIRST_DAY} after month end" for u in data["panel"].get("upcoming", [])
            if _d(u["publishes"]) < month_end(u["month"]) + timedelta(days=FIRST_DAY)]
    return out + [f"{m}: versions out of order" for m, vs in data["months"].items()
                  if [r["published"] for r in vs] != sorted((r["published"] for r in vs), reverse=True)]


# ------------------------------------------------------------------------------------------------------------ pages
CSS = """
.rp{display:grid;grid-template-columns:216px minmax(0,1fr);gap:0 32px;align-items:stretch}
.rp-side{border-right:1px solid var(--line);padding:0 16px 0 0}
.rp-side ul,.rp-dd ul{list-style:none;margin:0;padding:0}
.rp-m{display:block;padding:8px 0 8px 12px;border-left:3px solid transparent;color:var(--ink);font-size:15px;line-height:1.35;text-decoration:none}
a.rp-m:hover{text-decoration:underline;text-underline-offset:2px}
.rp-m[aria-current]{border-left-color:var(--accent);font-weight:600}
.rp-st{display:block;font-size:13px;font-weight:400;color:var(--mute)}
.rp-div{margin:8px 0;padding:8px 0 0 15px;border-top:1px solid var(--line);font-size:13px;color:var(--mute)}
.rp-dd{display:none}
.rp-h{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;margin:0 0 6px}
.rp-h .ptitle{margin:0}
.rp-pub{margin:0 0 8px;color:var(--mute);font-size:14px}
.rp-meta{font-size:14px;line-height:1.5;color:var(--mute);margin:0 0 16px}
.rp-fig{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(0,1fr);gap:0 16px;margin:0 0 4px;padding:12px 0;border-top:1px solid var(--ink);border-bottom:1px solid var(--line)}
.rp-fig div{display:flex;flex-direction:column-reverse;justify-content:flex-end}
.rp-fig dt{font-size:13.5px;line-height:1.35;color:var(--ink-2);margin-top:4px}
.rp-fig dd{margin:0;font:600 30px/1.1 var(--serif);color:var(--ink);font-variant-numeric:lining-nums tabular-nums}
.rp-fda{font-size:14.5px;line-height:1.5;color:var(--ink-2);margin:0;padding:10px 0;border-bottom:1px solid var(--line)}
.rp .sec{margin-top:var(--sp-sec)}
.rp-l{list-style:none;margin:0;padding:0}
.rp-l>li{border-top:1px solid var(--line);padding:10px 0;font-size:15px;line-height:1.5;color:var(--ink-2)}
.rp-l>li:last-child{border-bottom:1px solid var(--line)}
.rp-t{font-weight:600}
.rp-s{display:block;font-size:13.5px;color:var(--mute)}
.rp-more{margin:0}.rp-more>summary{cursor:pointer;padding:10px 0;font-size:14px;color:var(--accent-ink)}
.rp-more .rp-l>li:first-child{border-top:1px solid var(--line)}
.rp-note{font-size:13.5px;line-height:1.5;color:var(--mute);margin:8px 0 0}
.rp-dl{font-size:14.5px;line-height:1.8;margin:var(--sp-sec) 0 0;padding:12px 0 0;border-top:1px solid var(--line)}
.rp-files{display:flex;flex-wrap:wrap;gap:0 6px;margin:0 0 8px}
.rp-cite{max-width:100%}.rp-cite[open]{flex:1 1 320px}
.rp-cite>summary{cursor:pointer;color:var(--accent-ink)}
.rp-cite p{margin:0 0 4px;line-height:1.5;color:var(--ink-2)}
.rp-tw{overflow-x:auto}.rp-tab{border-collapse:collapse;font-size:13.5px;min-width:620px;width:100%}
.rp-tab th,.rp-tab td{border-bottom:1px solid var(--line);padding:6px 10px 6px 0;text-align:left;vertical-align:top}
.rp-notice{border:1px solid var(--warn-line);background:var(--warn-bg);color:var(--warn-ink);padding:8px 12px;font-size:14px;margin:0 0 16px}
.rp-up{white-space:normal;overflow-wrap:anywhere}
@media(max-width:640px){
 .rp{grid-template-columns:minmax(0,1fr)}
 .rp-side{display:none}
 .rp-dd{display:block;margin:0 0 16px;border:1px solid var(--line-2);border-radius:4px}
 .rp-dd>summary{cursor:pointer;padding:10px 12px;font-size:15px}
 .rp-dd ul{border-top:1px solid var(--line);padding:4px 0}
 .rp-fig{gap:0 10px}.rp-fig dd{font-size:23px}.rp-fig dt{font-size:12.5px}
}
@media print{
 body{padding:0}.tabs,.rp-side,.rp-dd,.rp-dl,.skip,.footnav,.rp-up{display:none}
 .pagefoot{margin-top:12px;padding-top:8px}.rp .sec{margin-top:18px}.rp-l>li{padding:7px 0}
 .rp{display:block}.rp-l>li,.rp-fig,.rp-fda{break-inside:avoid}.sec{break-after:avoid}
}
"""
DOT = '<span class="fdot">&#160;\u00b7&#160;</span>'


def _a(url, text):
    ext = ' rel="noopener"' if url.startswith("http") else ""
    return f'<a href="{html.escape(url)}"{ext}>{html.escape(text)}</a>'


def replay_line(r):
    """The one wording for a retrospective month: the page header, page 1 of the PDF and 'How this report is made'."""
    return f"replayed {long_date(r['replayed'])} from {r['basis']}; {NOT_COMPARABLE}"


def basis_line(r, replay=True):
    """'40 developments · 9 of 20 sources contributed · replayed 20 December 2026 from ...; not comparable with live
    reports'."""
    c = r["counts"]
    s = f"{c['developments']:,} developments \u00b7 {c['sources']} of {c['sources_configured']} sources contributed"
    if not whole_month(r):
        s = f"{_d(r['period']['from']).day}\u2013{long_date(r['period']['to'])} \u00b7 " + s
    if r["retrospective"] and replay:
        s += " \u00b7 " + replay_line(r)
    return s


def cite(r):
    return (f"Sarmah A. AI in Health Evidence Monitor. Monthly report, {month_name(r['month'])}, version {r['version']} "
            f"({long_date(r['published'])}). Taxonomy {r['taxonomy']}.")


_FR_CLASSIFICATION_ORDER = re.compile(r"^final order\b.*\bclassification\b", re.I)


def fda_classification_orders(r):
    """2.84: FDA classification orders published in the Federal Register in the month (listed under regulatory items)."""
    return [x for x in r["regulatory"] if x["kind"] == "decision" and x["body"] == "FDA"
            and "federalregister.gov" in x["url"] and _FR_CLASSIFICATION_ORDER.search(x["title"])]


def fda_line(r):
    f, n = r["fda_list"], r["counts"]["fda_list"]
    if not n and f["latest"] < r["period"]["from"]:
        # 2.84: "FDA's AI-enabled device list: no <month> entries yet (list updated <date>)"
        k = len(fda_classification_orders(r))
        orders = f"; {k} FDA classification order{'s' if k != 1 else ''} listed under regulatory items" if k else ""
        return (f"{_a(f['url'], 'FDA' + chr(8217) + 's AI-enabled device list')}: <b>no {calendar.month_name[_d(r['month'] + '-01').month]} "
                f"entries yet</b> (list updated {long_date(f['updated'])}){orders}")
    head = f"FDA AI-enabled device decisions ({_a(f['url'], chr(70) + 'DA' + chr(8217) + 's list')}, updated {long_date(f['updated'])}): "
    both = r["counts"]["fda_overlap"]
    return head + f"<b>{n}</b>" + (f" ({both} also counted under formal decisions)" if both else "")


def figures(r):
    c = r["counts"]
    rows = [("Formal decisions", str(c["formal_decisions"])),
            ("Regulatory items that were consultations or guidance",
             f"{c['consultations_guidance']} of {c['regulatory_items']}")]
    if r["economic"]:
        rows.append(("Economic evaluations", str(len(r["economic"]))))
    return '<dl class="rp-fig">' + "\n".join(f"<div><dt>{k}</dt>\n<dd>{v}</dd></div>" for k, v in rows) + "</dl>"


def _list(rows, line, pdf=False):
    li = [f"<li>{line(x)}</li>" for x in rows]
    out = '<ul class="rp-l">' + "\n".join(li[:SHOWN]) + "</ul>"
    if len(li) > SHOWN:
        out += (f'<details class="rp-more"{" open" if pdf else ""}><summary>Show {len(li) - SHOWN} more</summary>'
                f'<ul class="rp-l">' + "\n".join(li[SHOWN:]) + "</ul></details>")
    return out


def _payment(x):
    n = len(x["provisions"])
    return (f'<span class="rp-t">{_a(x["url"], x["instrument"])}</span> \u00b7 {n} provision{"" if n == 1 else "s"}: '
            + ", ".join(_a(p["url"], p["name"]) for p in x["provisions"])
            + f' <span class="rp-s">{html.escape(x["body"])} \u00b7 {long_date(x["date"])}</span>')


def _regulatory(x):
    return (f'<span class="rp-t">{_a(x["url"], x["title"])}</span> <span class="rp-s">{KINDS[x["kind"]]} \u00b7 '
            f'{html.escape(x["body"])} \u00b7 {long_date(x["date"])}</span>'
            + (f' <span class="rp-s">{html.escape(x["note"])}</span>' if x.get("note") else ""))


def _study(x):
    return (f'<span class="rp-t">{_a(x["url"], x["title"])}</span> <span class="rp-s">{html.escape(x["source"])} \u00b7 '
            f'{long_date(x["date"])}</span>'
            + (f' <span class="rp-s">{html.escape(x["note"])}</span>' if x.get("note") else ""))


def file_stem(r):
    return f"{r['month']}-v{r['version']}"


def _downloads(versions, how):
    r = versions[0]
    s = file_stem(r)
    out = (f'<div class="rp-dl"><div class="rp-files">{_a(s + ".pdf", "PDF")}{DOT}{_a(s + ".csv", "CSV")}{DOT}{_a(s + ".json", "JSON")}{DOT}'
           f'<details class="rp-cite"><summary>Cite</summary><p>{html.escape(cite(r))}</p></details></div>'
           f'<p>{_a(how, "How this report is made")}</p>')
    for v in versions[1:]:
        t = file_stem(v)
        out += (f'<p class="rp-note">Earlier version {v["version"]}, {long_date(v["published"])}: {_a(t + ".pdf", "PDF")}{DOT}'
                f'{_a(t + ".csv", "CSV")}{DOT}{_a(t + ".json", "JSON")}</p>')
    return out + "</div>"


def body(versions, how, pdf=False):
    r = versions[0]
    chip = ' <span class="bdg">Retrospective</span>' if r["retrospective"] else ""
    out = [f'<div class="rp-h"><h1 class="ptitle">{month_name(r["month"])}</h1>{chip}</div>',
           f'<p class="rp-pub">Published {long_date(r["published"])}, version {html.escape(str(r["version"]))}</p>']
    if pdf and r["retrospective"]:
        out.append(f'<p class="rp-notice"><b>Retrospective report:</b> {html.escape(replay_line(r))}.</p>')
    out += [f'<p class="rp-meta">{html.escape(basis_line(r, replay=not pdf))}</p>', figures(r), f'<p class="rp-fda">{fda_line(r)}</p>']
    if r.get("changes"):
        out.append(f'<h2 class="sec">What changed in version {r["version"]}</h2>' + _list(
            r["changes"], lambda x: f'{CHANGE_TYPES[x["type"]]}: {html.escape(x["what"])}', pdf))
    out.append('<h2 class="sec">Payment decisions</h2>')
    out.append(_list(r["payment"], _payment, pdf) + f'<p class="rp-note">{CODES_LINE}</p>' if r["payment"]
               else '<p class="abt">None identified in this period.</p>')
    out.append(f'<h2 class="sec">Main regulatory items ({len(r["regulatory"])} of {r["counts"]["regulatory_items"]})</h2>')
    out.append(_list(sorted(r["regulatory"], key=lambda x: (x["kind"] != "decision", x["date"])), _regulatory, pdf)
               if r["regulatory"] else '<p class="abt">None identified in this period.</p>')
    for key, label in (("economic", "Economic evaluations"), ("trials", "RCTs and prospective studies")):
        if r[key]:
            out.append(f'<h2 class="sec">{label} ({len(r[key])})</h2>' + _list(r[key], _study, pdf)
                       + f'<p class="rp-note">{REVIEWED}</p>')
    notes = list(r.get("notes") or [])
    for e in r.get("_errata") or []:                                       # 2.84: the corrected wording is shown
        for old, new in e.get("replace") or []:
            notes = [n.replace(old, new) for n in notes]
    out += [f'<p class="rp-note">{html.escape(n)}</p>' for n in notes]
    out += [f'<p class="rp-note rp-err"><b>Erratum, {long_date(e["date"])}</b> (version {html.escape(str(r["version"]))} '
            f'kept): {html.escape(e["what"])} {_a(how + "#errata", "Errata")}</p>' for e in r.get("_errata") or []]
    if pdf:
        out.append(f'<p class="rp-note">{html.escape(cite(r))} {_a(how, "How this report is made")}</p>')
    else:
        out.append(_downloads(versions, how))
    return "\n".join(out)


def _months(data, cur, href):
    """The month rows, newest first: a name, then its status on a second line; 'Method change' before the first
    retrospective month."""
    rows = [f'<li><span class="rp-m">{month_name(u["month"])} <span class="rp-st">Publishes {long_date(u["publishes"])}'
            "</span></span></li>" for u in data["panel"].get("upcoming", []) if u["month"] not in data["months"]]
    live = bool(rows)
    for m, vs in data["months"].items():
        r = vs[0]
        if r["retrospective"] and live:
            rows.append('<li class="rp-div">Method change</li>')
        live = not r["retrospective"]
        st = "Retrospective" if r["retrospective"] else f"Version {r['version']}"
        if not whole_month(r):
            st += f", from {_d(r['period']['from']).day} {calendar.month_name[int(m[5:7])]}"
        rows.append(f'<li><a class="rp-m" href="{href(m)}"{" aria-current=" + chr(34) + "page" + chr(34) if m == cur else ""}>'
                    f'{month_name(m)} <span class="rp-st">{st}</span></a></li>')
    return "<ul>" + "\n".join(rows) + "</ul>"


def how_body(data, B):
    newest = next(iter(data["months"].values()))[0]
    rows = "".join(
        f"<tr><th scope=\"row\">{month_name(m)}</th><td>{vs[0]['counts']['developments']:,}</td><td>{vs[0]['counts']['items']:,}</td>"
        f"<td>{vs[0]['counts']['sources']} of {vs[0]['counts']['sources_configured']}</td>"
        f"<td>{vs[0]['metadata']['full']}%</td><td>{vs[0]['metadata']['summary']}%</td><td>{vs[0]['metadata']['title']}%</td>"
        f"<td>{long_date(additions_close(m).isoformat())}</td></tr>" for m, vs in data["months"].items())
    p = lambda t: f'<p class="abt">{t}</p>'
    old = next((vs[0] for vs in data["months"].values() if vs[0]["retrospective"]), None)
    return "\n".join([
        '<h1 class="ptitle">How this report is made</h1>',
        '<h2 class="sec">What is counted</h2>',
        p("Each provision of a payment rule is one decision, so one rule can hold several. A device decision or a final order "
          "by a regulator is one decision."),
        p("FDA\u2019s list of AI-enabled devices is a separate line, counted by FDA number and never added to formal decisions. "
          + B.FORMAL_VS_FDA_LIST + " Where a decision is in both, the line says so. The devices are in the CSV and JSON files."),
        p("The figure for consultations or guidance covers every regulatory development of the month, as labelled by rule. It "
          "includes press reports, and some labels are wrong, for example a company\u2019s application for clearance read as guidance."),
        p("The main regulatory items are listed only where the official page could be opened, out of the same total."),
        p("Sources contributed: sources with at least one item, out of those the monitor was reading that month."),
        '<h2 class="sec">Method</h2>',
        p(f"Items are classified by fixed rules (taxonomy {html.escape(newest['taxonomy'])}), without a language model. Economic "
          "evaluations, and from December 2026 randomised and prospective studies, are listed only after the maintainer has "
          "reviewed each one. A report without that section has none confirmed yet."),
        p(f"<b>Retrospective months.</b> Months marked Retrospective: {html.escape(replay_line(old))}. They use the "
          "current rules, and no trend is drawn across the method change.") if old else "",
        '<div class="rp-tw" role="region" tabindex="0" aria-label="Data behind each month"><table class="rp-tab"><thead><tr>'
        '<th scope="col">Month</th><th scope="col">Developments</th><th scope="col">Items</th><th scope="col">Sources contributed</th>'
        '<th scope="col">Full metadata</th><th scope="col">Title and summary</th>'
        '<th scope="col">Title only</th><th scope="col">Additions close</th></tr></thead><tbody>' + rows + "</tbody></table></div>",
        p("The last three shares are of all records collected for the month."),
        '<h2 class="sec">Limits</h2>',
        p("The monitor does not see everything: a decision its sources did not carry is missing here. FDA updates its list some "
          "weeks after a decision. This is a record of what was published, not an appraisal of evidence quality."),
        '<h2 class="sec">Versions</h2>',
        p(f"Version 1 uses data up to day {FIRST_DAY} after month end. A new version appears only for a new formal decision, "
          f"an update of FDA\u2019s list or a corrected error, and says what changed. Retrospective months use data read on the "
          f"replay date instead. Additions close {CLOSE_DAYS} days after month "
          "end; errors are corrected at any time. Earlier files are kept, and the citation names the version. A correction of "
          "wording only is an erratum: the version and its files stay as published, and the page shows the corrected text."),
        '<h2 class="sec" id="errata">Errata</h2>',
        "".join(f'<p class="abt"><b>{month_name(e["month"])}, version {html.escape(str(e["version"]))} '
                f'({long_date(e["date"])})</b>: {html.escape(e["what"])}</p>'
                for e in sorted(data.get("errata") or [], key=lambda e: e["date"], reverse=True)) or p("None.")])


def page(B, data, title, inner, cur, up, site, href, updated, canonical, pdf=False, cite_r=None, retro=True):
    """One complete page. up: relative path to the folder holding fonts/ and the icons; site: prefix of the site's other
    pages; updated: the header time, 'YYYY-MM-DDTHH:MM'. Footer: the site's accuracy figure is not shown (it does not
    apply to retrospective reports, which say so); cite_r: the report version the page cites."""
    t = datetime.strptime(updated[:16], "%Y-%m-%dT%H:%M")
    # 2.84: the site's header format, "Updated 21 Dec 2026 17:22 UTC" (the build time); the report's date is in its body
    fresh = (f'<div class="sub fresh rp-up"><b>Updated <time datetime="{updated[:16]}Z" title="UTC">{t:%d %b %Y %H:%M} UTC'
             f'</time></b></div>')
    tabs = [(k, up + fn if k == "reports" else site + fn, lbl) for k, fn, lbl in B.site_tabs(True)]
    css = (B.CSS + CSS).replace("url(fonts/", f"url({up}fonts/")
    if pdf:
        css = css.replace("@media(prefers-color-scheme:dark)", "@media not all")
    side = (f'<nav class="rp-side" aria-label="Report months">{_months(data, cur, href)}</nav>\n'
            f'<details class="rp-dd"><summary>{month_name(cur) if cur else "Choose a month"}</summary>'
            f'<nav aria-label="Choose a report month">{_months(data, cur, href)}</nav></details>') if not pdf else ""
    social = "" if pdf else B.social_meta(B.page_title(html.escape(title)), html.escape(B.W5_SHORT), canonical) + "\n"
    icons = B.FAVICON_LINKS.replace('href="', f'href="{up}')
    nav = B.FOOT_DOT.join(_a(u, l) for _k, u, l in tabs)
    foot = (f'<p class="frel">{html.escape(NO_ACCURACY)}</p>\n' if retro else "") + (
        f'<p class="cite">{html.escape("Cite as: " + cite(cite_r))}</p>\n' if cite_r and not pdf else "")
    return f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'self'; form-action 'self'">
<title>{B.page_title(html.escape(title))}</title>
<meta name="description" content="{html.escape(B.W5_SHORT)}">
<link rel="canonical" href="{canonical}">
{social}<link rel="alternate" type="application/rss+xml" title="Monthly reports" href="{up}reports/feed.xml">
{icons}
<style>{css}</style>
</head><body><div class="wrap">
{B.masthead_html("reports", tabs=tabs, home=site + "index.html", fresh=fresh)}
<main id="main"><div class="rp">
{side}
<div class="rp-c">
{inner}
</div></div></main>
<footer class="pagefoot">
<p class="fcav">{html.escape(B.CAVEAT_LINE)} {_a(site + "methods.html#limitations", "Disclaimer")}</p>
{foot}<nav class="footnav" aria-label="Pages">{nav}</nav>
<p>{B.FOOTER_LICENCE_HTML}</p>
</footer>
</div></body></html>"""


# -------------------------------------------------------------------------------------------------------- downloads
def export(r):
    """The public copy of a version: what the page shows, plus the FDA-list rows behind its count."""
    out = {k: copy.deepcopy(v) for k, v in r.items() if not k.startswith("_")}
    for k in ("economic", "trials"):
        for x in out[k]:
            x.pop("confirmed", None)
    out["cite"] = cite(r)
    return out


def to_csv(r):
    f = io.StringIO()
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["month", "version", "retrospective", "section", "title", "instrument", "body_or_source", "date", "link", "note"])
    base = [r["month"], r["version"], "yes" if r["retrospective"] else "no"]
    for x in r["payment"]:
        for p in x["provisions"]:
            w.writerow(base + ["payment decision", p["name"], x["instrument"], x["body"], x["date"], p["url"], ""])
    for x in r["regulatory"]:
        w.writerow(base + ["regulatory: " + KINDS[x["kind"]].lower(), x["title"], "", x["body"], x["date"], x["url"], x.get("note", "")])
    for x in r["fda_list"]["rows"]:
        w.writerow(base + ["FDA list", x["device"], x["number"], x["company"], x["date"], x["url"], ""])
    for k, label in (("economic", "economic evaluation"), ("trials", "RCT or prospective study")):
        for x in r[k]:
            w.writerow(base + [label, x["title"], "", x["source"], x["date"], x["url"],
                               REVIEWED + (f" {x['note']}." if x.get("note") else "")])
    return f.getvalue()


def find_chrome():
    c = [os.environ.get("CHROME_PATH", "")] + [shutil.which(n) or "" for n in ("google-chrome", "chromium", "chrome", "msedge")]
    c += [os.path.join(os.environ.get(v, ""), *p) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
          for p in (("Google", "Chrome", "Application", "chrome.exe"), ("Microsoft", "Edge", "Application", "msedge.exe"))]
    return next((x for x in c if x and os.path.isfile(x)), "")


def make_pdf(page_html, folder, out):
    """Print one page to PDF with an installed Chrome or Edge (local previews only; never part of a daily build)."""
    chrome = find_chrome()
    if not chrome:
        raise RuntimeError("no Chrome or Edge found (set CHROME_PATH)")
    src = Path(folder) / "_print.html"
    src.write_text(page_html, encoding="utf-8")
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
            subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-pdf-header-footer",
                            f"--user-data-dir={prof}", "--virtual-time-budget=3000", f"--print-to-pdf={Path(out).resolve()}",
                            src.resolve().as_uri()], check=True, capture_output=True, timeout=120)
    finally:
        src.unlink()
    if not Path(out).exists():
        raise RuntimeError(f"no PDF written for {out}")


# ------------------------------------------------------------------------------------------------------------ write
def write(B, data, root, updated, site="", pdf="copy"):
    """Write the reports folder under `root`. site: prefix of the other site pages ('' = relative). pdf: 'copy' uses the
    frozen PDF beside each data file (an error when it is missing), 'make' prints one where there is none. A download
    that already exists is never rewritten when copying: published files are kept as they are."""
    bad = all_issues(data)
    if not data["months"]:
        bad.append("no report data")
    if pdf == "copy":
        bad += [f"{file_stem(r)}: no PDF" for vs in data["months"].values() for r in vs if not r["_pdf"]]
    if bad:
        raise ValueError("reports: " + "; ".join(bad))
    out = Path(root) / "reports"
    live = LIVE_SITE + "reports/"

    def put(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    for m, vs in data["months"].items():
        d = out / m
        mk = lambda up, how, href, can: page(B, data, month_name(m) + " report", body(vs, how), m, up, site or up, href, updated, can,
                                             cite_r=vs[0], retro=vs[0]["retrospective"])
        put(d / "index.html", mk("../../", "../how/index.html", lambda x: f"../{x}/index.html", f"{live}{m}/"))
        for r in vs:
            s = file_stem(r)
            for ext, text in ((".csv", "\ufeff" + to_csv(r)), (".json", json.dumps(export(r), ensure_ascii=False, indent=1) + "\n")):
                if pdf == "make" or not (d / (s + ext)).exists():
                    put(d / (s + ext), text)
            if r["_pdf"]:
                if not (d / (s + ".pdf")).exists():
                    shutil.copyfile(r["_pdf"], d / (s + ".pdf"))
            else:
                make_pdf(page(B, data, month_name(m) + " report", body([r], live + "how/", pdf=True), m, "../../", LIVE_SITE,
                              lambda x: f"{live}{x}/", updated, f"{live}{m}/", pdf=True, retro=r["retrospective"]), d, d / (s + ".pdf"))
    last = next(iter(data["months"]))
    vs = data["months"][last]
    inner = re.sub(r'href="(' + re.escape(last) + r'-v[\d.]+\.\w+")', rf'href="{last}/\1', body(vs, "how/index.html"))
    put(out / "index.html", page(B, data, "Reports", inner, last, "../", site or "../", lambda x: f"{x}/index.html", updated,
                                 f"{live}{last}/", cite_r=vs[0], retro=vs[0]["retrospective"]))          # the tab opens on the latest report
    put(out / "how" / "index.html", page(B, data, "How this report is made", how_body(data, B), None, "../../", site or "../../",
                                         lambda x: f"../{x}/index.html", updated, live + "how/",
                                         retro=any(r["retrospective"] for v in data["months"].values() for r in v)))
    put(out / "feed.xml", rss(data))
    return sorted(p.relative_to(root).as_posix() for p in out.rglob("*") if p.is_file())


def rss(data):
    """reports/feed.xml: one item per report version, newest first, linking to its month page."""
    from email.utils import format_datetime
    from datetime import timezone
    from xml.sax.saxutils import escape
    live = LIVE_SITE + "reports/"
    vs = sorted((r for v in data["months"].values() for r in v), key=lambda r: (r["published_at"], r["month"]), reverse=True)
    items = "".join(
        f"<item><title>{escape(month_name(r['month']))} report, version {escape(str(r['version']))}"
        + (" (retrospective)" if r["retrospective"] else "") + f"</title><link>{live}{r['month']}/</link>"
        f"<guid isPermaLink=\"false\">{live}{r['month']}/#v{escape(str(r['version']))}</guid>"
        f"<description>{escape(basis_line(r))}</description><pubDate>"
        + format_datetime(datetime.strptime(r["published_at"][:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc))
        + "</pubDate></item>" for r in vs)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel><title>AI in Health Evidence Monitor: '
            f"monthly reports</title><link>{live}</link><description>Monthly reports of the AI in Health Evidence "
            f"Monitor.</description><language>en-gb</language>{items}</channel></rss>\n")


def latest_published(data):
    return max(r["published_at"] for vs in data["months"].values() for r in vs)


def preview(B, data_dir, out_dir, updated):
    """Render every report into a folder outside this repository."""
    out, repo = Path(out_dir).resolve(), Path(B.ROOT).resolve()
    if out == repo or repo in out.parents:
        raise SystemExit("reports preview: the output folder must be outside this repository")
    if (out / "reports").exists():
        shutil.rmtree(out / "reports")
    out.mkdir(parents=True, exist_ok=True)
    saved, B.DOCS = B.DOCS, out
    try:
        B.write_fonts()
    finally:
        B.DOCS = saved
    for n in ("favicon.ico", "favicon.svg"):
        if (saved / n).exists():
            shutil.copyfile(saved / n, out / n)
    return write(B, load(data_dir), out, updated, site=LIVE_SITE, pdf="make")
