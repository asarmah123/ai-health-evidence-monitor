#!/usr/bin/env python3
"""Close the loop: a completed weekly review template → the gold sets, in one step.

This is the connective tissue between the human review and the two gold corpora, so they are never
maintained by hand independently. Given a review template whose rows a reviewer has filled in
(`verdict` = ok | wrong | ambiguous, `expect_*` confirmed/corrected, `reviewer`, `reviewed_on`,
optional `promote_to_frozen: true`), it:

  1. appends every REVIEWED row (any non-empty verdict) to classification_gold_rolling.json — with its
     stratum tags — so the rolling live-accuracy instrument grows;
  2. also appends rows marked `promote_to_frozen` to classification_gold.json — the permanent
     regression contract — for genuinely representative edge cases;
  3. reports the BOUNDARY-QUEUE HIT-RATE: of the boundary-flagged rows reviewed, what fraction the
     reviewer judged wrong-or-ambiguous. 5% ⇒ the queue is still noisy; 40–60% ⇒ a useful triage.
     A snapshot is appended to review_metrics.jsonl (append-only) to watch the rate over time.

De-duplicates by URL so re-running is safe. Nothing is overwritten.

  python promote_reviews.py --template review_template.filled.json

A filled full-build audit register (audit_register.py) is promoted separately, as aggregate measures only:

  python promote_reviews.py --audit <register.xlsx>      # writes audit_metrics.json (read by the Methodology page)
"""
import argparse, json, sys, datetime as dt

EXPECT = ["expect_stage", "expect_source_type", "expect_region", "expect_evidence_type",
          "expect_strength", "expect_decision_type", "expect_payer_type"]


def _load(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except FileNotFoundError:
        return {"items": []}


def _urls(doc):
    return {i.get("url") for i in doc.get("items", [])}


def _gold_row(r, reviewer, today, taxonomy=None):
    row = {"title": r.get("title", ""), "source": r.get("source", ""), "url": r.get("url", ""),
           "declared_layer": r.get("declared_layer", ""), "gnews": bool(r.get("gnews")),
           "stratum_stage": r.get("expect_stage", ""), "stratum_source_type": r.get("expect_source_type", ""),
           "reviewed_on": r.get("reviewed_on") or today, "reviewer": r.get("reviewer") or reviewer,
           # kept so run_precision can pool the fresh-sample accuracy headline from promoted rows too
           "verdict": (r.get("verdict") or "").strip().lower(),
           "note": r.get("note", "")}
    if r.get("taxonomy_version") or taxonomy:      # the taxonomy the reviewed labels were produced under
        row["taxonomy_version"] = r.get("taxonomy_version") or taxonomy
    for k in EXPECT:
        row[k] = r.get(k, "")
    return row


def promote_audit(register, out, today):
    """Aggregate measures of a human-filled audit register -> audit_metrics.json. Refuses an unfilled register.
    Only counts and intervals are written; the register itself (titles, links, notes) is never copied."""
    import audit_register as ar
    label, rows = ar.read_register(register)
    res = ar.score(rows, label or "full-build audit")
    if not res["n_reviewed"]:
        print("refusing: the audit register has no reviewed rows (fill ai_relevant first)")
        return 2
    res["promoted_on"] = today
    json.dump(res, open(out, "w", encoding="utf-8"), indent=1)
    print(f"promoted audit measures ({res['n_reviewed']} reviewed items) -> {out}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", help="the reviewer-completed review template JSON")
    ap.add_argument("--audit", help="a filled full-build audit register (.xlsx): promote its aggregate measures")
    ap.add_argument("--audit-out", default="audit_metrics.json")
    ap.add_argument("--rolling", default="classification_gold_rolling.json")
    ap.add_argument("--frozen", default="classification_gold.json")
    ap.add_argument("--metrics", default="review_metrics.jsonl")
    ap.add_argument("--reviewer", default="weekly-review")
    a = ap.parse_args()
    today = dt.date.today().isoformat()
    if a.audit:
        return promote_audit(a.audit, a.audit_out, today)
    if not a.template:
        ap.error("--template or --audit is required")

    tmpl = json.load(open(a.template, encoding="utf-8"))
    # Never promote machine suggestions: only verdicts a HUMAN filled may enter the gold (guardrail).
    if any(k in tmpl for k in ("_draft", "_suggestions_by")):
        print(f"refusing: {a.template} is a machine-drafted template (_draft/_suggestions_by) — copy the verdicts "
              "you confirm into a human-reviewed template first")
        return 2
    reviewed = [r for r in tmpl.get("items", []) if (r.get("verdict") or "").strip()]
    from run_precision import is_machine_reviewer   # one definition of a machine reviewer
    machine = [r for r in reviewed if is_machine_reviewer(r.get("reviewer"))]
    if machine:
        print(f"refusing: {len(machine)} row(s) carry a machine reviewer name — only human verdicts are promoted")
        return 2
    if not reviewed:
        print("no reviewed rows (fill in 'verdict' on the template first) — nothing to promote")
        return 0

    rolling = _load(a.rolling); r_urls = _urls(rolling)
    frozen = _load(a.frozen); f_urls = _urls(frozen)
    added_roll = added_frozen = 0
    # STATISTICAL RULE — do NOT change to errors-only: EVERY sufficiently-reviewed row (verdict ok AND
    # wrong/ambiguous) enters the rolling gold, so it stays a representative sample of production and its
    # accuracy % remains a valid live-precision estimate. Only `promote_to_frozen` rows ALSO enter the
    # frozen regression gold. Boundary-queue rows are promoted like any other row; their triage value is
    # read separately via the hit-rate, never by enriching the rolling set for failures.
    for r in reviewed:
        u = r.get("url")
        if u not in r_urls:
            rolling.setdefault("items", []).append(_gold_row(r, a.reviewer, today, tmpl.get("taxonomy_version")))
            r_urls.add(u); added_roll += 1
        if r.get("promote_to_frozen") and u not in f_urls:
            frozen.setdefault("items", []).append(_gold_row(r, a.reviewer, today, tmpl.get("taxonomy_version")))
            f_urls.add(u); added_frozen += 1

    json.dump(rolling, open(a.rolling, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    if added_frozen:
        json.dump(frozen, open(a.frozen, "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    # boundary-queue hit-rate: of reviewed BOUNDARY rows, how many judged wrong/ambiguous?
    bq = [r for r in reviewed if r.get("boundary")]
    flagged = [r for r in bq if (r.get("verdict") or "").strip().lower() in ("wrong", "ambiguous")]
    hit_rate = (len(flagged) / len(bq)) if bq else None
    with open(a.metrics, "a", encoding="utf-8") as fh:
        _v = [(r.get("verdict") or "").strip().lower() for r in reviewed]
        fh.write(json.dumps({"date": today, "template": a.template, "reviewed": len(reviewed),
                             "ok": _v.count("ok"), "wrong": _v.count("wrong"), "ambiguous": _v.count("ambiguous"),
                             "boundary_reviewed": len(bq),
                             "boundary_wrong_or_ambiguous": len(flagged),
                             "boundary_hit_rate": hit_rate}) + "\n")

    print(f"promoted {added_roll} → rolling gold, {added_frozen} → frozen regression gold")
    if hit_rate is not None:
        verdict = ("noisy — tighten boundary_reasons" if hit_rate < 0.15 else
                   "useful triage" if hit_rate >= 0.4 else "acceptable")
        print(f"boundary-queue hit-rate: {len(flagged)}/{len(bq)} = {hit_rate:.0%} ({verdict})")
    else:
        print("boundary-queue hit-rate: n/a (no boundary rows reviewed this cycle)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
