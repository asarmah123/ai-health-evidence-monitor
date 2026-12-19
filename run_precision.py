#!/usr/bin/env python3
"""Classification-precision scorer over the gold sets — the measurement half of the accuracy loop.

Two gold sets, deliberately separate (see their headers):
  - classification_gold.json          FROZEN regression corpus (also gated live by validate_build P01)
  - classification_gold_rolling.json  ROLLING, human-reviewed production samples that GROW weekly

For each set this re-classifies every fixture through the SAME pipeline the build ships
(build.classify_for_eval) and reports: overall accuracy, per-facet accuracy, per-CLASS precision/recall
(for stage and source_type), and sample size. It appends one snapshot per run to precision_history.jsonl
(never overwriting) so drift across weeks is visible, and prints the delta vs the previous run.

This is measurement, not a gate — it tells you whether LIVE classification accuracy is moving, which the
frozen regression suite alone cannot. Run weekly (or after a rules change):
  python run_precision.py --out precision_report.md
"""
import argparse, json, sys, datetime as dt
from collections import Counter, defaultdict

import build  # the classifier under test — same pipeline the site ships

# Source roles from the optional private extension when it is configured (as the build does); else the fallback.
_ext, _ = build.load_private_extensions()
build.set_source_roles(getattr(_ext, "SOURCE_ROLES", None))

FACETS = ["stage", "source_type", "region", "evidence_type", "strength", "decision_type", "payer_type", "materiality",
          "design", "heor_subtype", "record_status"]
SPARSE = {"region", "decision_type", "payer_type", "materiality", "design", "heor_subtype",
          "record_status"}          # graded only where an expected value is set
PER_CLASS = ["stage", "source_type"]                        # facets we break down by class


def wilson(k, n, z=1.96):
    """Wilson score interval for k successes in n trials (95% by default). Returns (lo, hi) in [0, 1], or
    None when n == 0. Used for the fresh-sample headline: small weekly samples need an honest interval."""
    if not n:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return max(0.0, centre - half), min(1.0, centre + half)


# A template is MACHINE-drafted (never counted as a human verdict) if it carries one of these top-level keys
# or a machine reviewer name: one containing one of these tokens, or a legacy name listed by the optional
# private extension (matched case-insensitively).
_MACHINE_KEYS = ("_draft", "_suggestions_by")
_MACHINE_REVIEWER = ("machine-draft", "draft", "assistant", "first-pass")
_MACHINE_REVIEWER_LEGACY = tuple(str(t).lower() for t in (getattr(_ext, "MACHINE_REVIEWER_LEGACY", None) or ()))


def is_machine_reviewer(name):
    """True for a machine reviewer name (never a human verdict)."""
    n = (name or "").lower()
    return any(t in n for t in _MACHINE_REVIEWER + _MACHINE_REVIEWER_LEGACY)


def human_verdicts(template_paths, rolling_items=()):
    """Pool every HUMAN-reviewed fresh-sample row: rolling-gold rows that kept their `verdict` (promoted with
    promote_reviews.py >= 2026-12-01) plus human-filled, not-yet-promoted review templates. De-duplicated by
    url (a promoted row and its template row count once). Machine-drafted templates/rows are excluded.
    Returns (rows, per_source): rows = [(url, verdict)]; per_source = {name: {"n": Counter(verdict),
    "reviewed": sorted review dates}} — the date comes from the row's `reviewed_on`, else the template's
    `generated`, else the matching rolling-gold row's `reviewed_on`, so a stale sample can't pass as current."""
    seen, rows, per_source = set(), [], {}
    gold_date = {r.get("url"): r.get("reviewed_on") for r in rolling_items if r.get("url")}

    def _take(name, url, verdict, reviewer, date):
        v = (verdict or "").strip().lower()
        if v not in ("ok", "wrong", "ambiguous"):
            return
        if is_machine_reviewer(reviewer):
            return
        key = url or f"{name}#{len(rows)}"
        if key in seen:
            return
        seen.add(key); rows.append((key, v))
        src = per_source.setdefault(name, {"n": Counter(), "reviewed": set()})
        src["n"][v] += 1
        if date or gold_date.get(url):
            src["reviewed"].add(str(date or gold_date.get(url))[:10])

    for r in rolling_items:
        _take("rolling gold (promoted)", r.get("url"), r.get("verdict"), r.get("reviewer"), r.get("reviewed_on"))
    for p in sorted(template_paths):
        try:
            t = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(k in t for k in _MACHINE_KEYS):
            continue
        for r in t.get("items", []):
            _take(p, r.get("url"), r.get("verdict"), r.get("reviewer"), r.get("reviewed_on") or t.get("generated"))
    for src in per_source.values():
        src["reviewed"] = sorted(src["reviewed"])
    return rows, per_source


def render_fresh(rows, per_source):
    """The HEADLINE block: current accuracy on fresh production samples, with n and a Wilson 95% CI.
    Correct = verdict `ok`; `wrong` and `ambiguous` both count as not-correct (conservative)."""
    n = len(rows); k = sum(1 for _u, v in rows if v == "ok")
    L = ["## Current accuracy (fresh sample)", ""]
    if not n:
        L += ["**n/a** — no human-reviewed fresh sample yet. Run `sample_for_review.py`, fill the verdicts, "
              "and re-run this report.", ""]
        return L
    lo, hi = wilson(k, n)
    L.append(f"**{100*k/n:.0f}%** of items classified correctly ({k}/{n}; 95% CI {100*lo:.0f}–{100*hi:.0f}%, "
             f"Wilson). Pooled over every human-reviewed weekly sample; an item is correct only if the reviewer "
             f"marked it `ok` (`wrong` and `ambiguous` count against).")
    dates = sorted(d for s in per_source.values() for d in s["reviewed"])
    if dates:
        L.append(f"Most recent reviewed sample: **{dates[-1]}**. Rule changes made after that date are not "
                 f"reflected until a newer sample is reviewed.")
    L.append("")
    for name, s in per_source.items():
        c = s["n"]
        when = ", ".join(s["reviewed"]) or "undated"
        L.append(f"- {name} (reviewed {when}): ok {c['ok']} · wrong {c['wrong']} · ambiguous {c['ambiguous']}")
    L.append("")
    return L


def _load(path):
    try:
        return json.load(open(path, encoding="utf-8")).get("items", [])
    except FileNotFoundError:
        return None


GATE_DROPPED = "(dropped by relevance gate)"


def _row_summary(g, summaries):
    """The summary text the gate reads for a gold row: the row's own `summary`, else its `summary_terms` (the
    matched signal terms of its abstract; gold stores no abstract text), else an optional private sidecar
    ({url: {"summary": ...}} or {url: text}), else none (the gate then reads the title alone)."""
    if g.get("summary"):
        return g["summary"], "row"
    if g.get("summary_terms"):
        return " ; ".join(g["summary_terms"]), "terms"
    v = (summaries or {}).get(g.get("url", ""))
    v = v.get("summary") if isinstance(v, dict) else v
    return (v, "sidecar") if v else ("", "title only")


def grade(gold, summaries=None, gate=True):
    """Return per-facet accuracy + per-class precision/recall + mismatches for one gold set.
    2.73: with `gate` (the default) each row first passes the build's relevance gate. A row the gate drops never
    reaches the site: its stage is "(excluded)", and unless gold expects exactly that, every graded facet of the
    row counts as a miss. Classification itself is unchanged (title, source and declared stage)."""
    tot = {f: 0 for f in FACETS}; ok = {f: 0 for f in FACETS}
    pred = defaultdict(Counter); truth = defaultdict(Counter); hit = defaultdict(Counter)
    mism, dropped = [], []
    for g in gold:
        raw = {"title": g.get("title", ""), "source": g.get("source", ""), "url": g.get("url", ""),
               "declared_layer": g.get("declared_layer", ""), "gnews": bool(g.get("gnews")),
               "geo_country": g.get("geo_country", ""),   # structured trial/registry geography the build captures
               "pubtype": g.get("pubtype") or []}          # 2.77: the indexed publication type, where the row has one
        got = build.classify_for_eval(raw)
        gate_drop = False
        if gate:
            text, how = _row_summary(g, summaries)
            item = dict(raw, layer=raw["declared_layer"], summary=text)
            if not build.relevance_gate([item]):
                gate_drop = True
                dropped.append((g.get("title", ""), how))
                got = dict(got, stage="(excluded)")
            # 2.80: Adjacent AI is not published (health without AI, AI without health, basic biology). A row that
            # stores no summary text is graded on the title-decidable test only.
            elif build.graded_adjacent_reason(raw, got.get("stage"), text, title_only=(how == "title only")):
                gate_drop = True
                dropped.append((g.get("title", ""), how))
                got = dict(got, stage="(excluded)")
        for f in FACETS:
            exp = g.get("expect_" + f, "")
            if f in SPARSE and not exp:
                continue
            tot[f] += 1
            g_val = got.get(f)
            if gate_drop and g.get("expect_stage") != "(excluded)" and f != "stage":
                g_val = GATE_DROPPED
            if g_val == exp:
                ok[f] += 1
            else:
                mism.append((f, g.get("title", "?")[:44], g_val, exp))
            if f in PER_CLASS:
                pred[f][g_val] += 1; truth[f][exp] += 1
                if g_val == exp:
                    hit[f][exp] += 1
    acc = {f: (ok[f] / tot[f] if tot[f] else None) for f in FACETS}
    per_class = {}
    for f in PER_CLASS:
        classes = sorted(set(pred[f]) | set(truth[f]))
        per_class[f] = {c: {
            "precision": (hit[f][c] / pred[f][c]) if pred[f][c] else None,
            "recall": (hit[f][c] / truth[f][c]) if truth[f][c] else None,
            "n_expected": truth[f][c],
        } for c in classes}
    return {"n": len(gold), "tot": tot, "ok": ok, "accuracy": acc,
            "per_class": per_class, "mismatches": mism, "gate_dropped": dropped, "gate": gate}


def _pct(x):
    return "n/a" if x is None else f"{100*x:.0f}%"


def render(name, res):
    L = [f"### {name} — {res['n']} items", ""]
    L.append("| facet | accuracy | graded |")
    L.append("|---|---|---|")
    for f in FACETS:
        L.append(f"| {f} | {_pct(res['accuracy'][f])} | {res['ok'][f]}/{res['tot'][f]} |")
    L.append("")
    for f in PER_CLASS:
        L.append(f"**Per-class {f} (precision / recall · n):**")
        for c, s in res["per_class"][f].items():
            L.append(f"- `{c}` — P {_pct(s['precision'])} / R {_pct(s['recall'])} · n={s['n_expected']}")
        L.append("")
    if res.get("gate"):
        L.append(f"Relevance gate applied: {len(res['gate_dropped'])} row(s) dropped "
                 f"(a drop is a miss unless gold expects `(excluded)`).")
        for t, how in res["gate_dropped"]:
            L.append(f"- dropped by the gate ({how}): {t[:80]}")
        L.append("")
    if res["mismatches"]:
        L.append("**Mismatches (facet · item · got → expected):**")
        for f, t, g, e in res["mismatches"][:20]:
            L.append(f"- {f}: {t} — {g!r} → {e!r}")
        L.append("")
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frozen", default="classification_gold.json")
    ap.add_argument("--rolling", default="classification_gold_rolling.json")
    ap.add_argument("--history", default="precision_history.jsonl")
    ap.add_argument("--out", default="precision_report.md")
    ap.add_argument("--templates", default="review_template*.json",
                    help="glob of review templates whose HUMAN verdicts feed the fresh-sample headline")
    ap.add_argument("--audit", default="", help="a filled full-build audit register (.xlsx) to score")
    ap.add_argument("--summaries", default="",
                    help="optional JSON {url: summary} of the text the build read for gold rows (relevance gate)")
    ap.add_argument("--no-gate", action="store_true", help="grade the classifier alone, without the relevance gate")
    a = ap.parse_args()
    summaries = json.load(open(a.summaries, encoding="utf-8")) if a.summaries else None
    import glob
    fresh_rows, fresh_src = human_verdicts(glob.glob(a.templates), _load(a.rolling) or [])

    sets = {}
    for name, path in (("frozen-regression", a.frozen), ("rolling-live", a.rolling)):
        gold = _load(path)
        if gold is None:
            print(f"(skip {name}: {path} not found)")
            continue
        sets[name] = grade(gold, summaries=summaries, gate=not a.no_gate)

    today = dt.date.today().isoformat()
    L = [f"# Classification precision — {today}", ""]
    # HEADLINE = current accuracy on fresh human-reviewed samples (A-09). The gold numbers below are shown
    # separately and labelled as regression stability, so the two can't be mistaken for each other.
    L += render_fresh(fresh_rows, fresh_src)
    if a.audit:                                   # full-build audit (audit_register.py): a separate, labelled section
        import audit_register as ar
        _label, _rows = ar.read_register(a.audit)
        L += ar.render(ar.score(_rows, _label or "full-build audit"))
    L += ["## Regression stability (gold)", ""]
    # Honesty caveat (do not remove): these numbers are REGRESSION STABILITY against the classifier's own
    # human-corrected gold, not accuracy on fresh content. A high number means the classifier still reproduces
    # labels it was tuned to — NOT that it classifies new items correctly. The real current-accuracy signal is
    # the weekly stratified-sample review (sample_for_review.py → verdicts); promote that review each week so
    # these gold sets keep growing and the two numbers converge.
    L += ["> **Read this as regression stability, not current accuracy.** It measures whether the classifier",
          "> still reproduces its own human-corrected gold (frozen + rolling) — high = *stable*, not *accurate",
          "> on new content*. Current accuracy comes from the weekly fresh-sample review; promote it to keep the",
          "> gold growing.", ""]
    for name, res in sets.items():
        L += render(name, res)

    # history: append one snapshot per run (NEVER overwrite — the point is week-over-week drift)
    snap = {"date": today, "sets": {n: {"n": r["n"],
             "accuracy": {f: r["accuracy"][f] for f in FACETS}} for n, r in sets.items()},
            "fresh_sample": {"n": len(fresh_rows), "ok": sum(1 for _u, v in fresh_rows if v == "ok")}}
    prev = None
    try:
        lines = [l for l in open(a.history, encoding="utf-8") if l.strip()]
        if lines:
            prev = json.loads(lines[-1])
    except FileNotFoundError:
        pass
    with open(a.history, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(snap) + "\n")

    if prev:
        L.append("### Change vs previous run (" + prev.get("date", "?") + ")")
        for n, r in sets.items():
            pa = (prev.get("sets", {}).get(n, {}) or {}).get("accuracy", {})
            deltas = []
            for f in FACETS:
                now, was = r["accuracy"][f], pa.get(f)
                if now is not None and was is not None and abs(now - was) >= 0.005:
                    deltas.append(f"{f} {100*was:.0f}%→{100*now:.0f}%")
            L.append(f"- **{n}**: " + (", ".join(deltas) if deltas else "no change ≥0.5pt"))
        L.append("")

    report = "\n".join(L)
    open(a.out, "w", encoding="utf-8").write(report)
    print(report)
    # non-zero exit if the FROZEN set regressed on any always-graded facet (rolling is measurement-only)
    fr = sets.get("frozen-regression")
    if fr and any((fr["accuracy"][f] is not None and fr["accuracy"][f] < 1.0)
                  for f in ("stage", "source_type", "evidence_type", "strength")):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
