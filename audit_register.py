#!/usr/bin/env python3
"""Full-build audit register: freeze one build's items into a spreadsheet for a human to fill, then score it.

  python audit_register.py freeze --export docs/data/feed-latest.json --log <detection log> --out <register.xlsx>
  python audit_register.py score  <register.xlsx>

`freeze` writes one row per item of the build export: what the build said (stage, evidence type, clinical areas,
relevance, materiality) and blank columns for the reviewer. No machine verdict is ever pre-filled.

The reviewer fills, per row:
  ai_relevant            y | n   (a row counts as reviewed only once this is filled)
  correct_stage          blank = the build's stage is right; else the right stage
  correct_evidence_type  blank = right; else the right evidence type
  correct_areas          blank = right; else the right clinical areas ('; '-separated, 'none' for none)
  correct_materiality    blank = right; else the right materiality
  same_event_as          id of another row reporting the same development (optional)
  note                   free text

`score` (also used by run_precision.py --audit and promote_reviews.py --audit) returns, each with n and a Wilson 95%
interval: AI-relevance precision (share of reviewed rows marked y), and, over the AI-relevant reviewed rows,
classification accuracy (stage), evidence-type accuracy and decision identification (materiality).
"""
import argparse, datetime as dt, json, re, sys
from pathlib import Path

COLUMNS_BUILD = ["id", "title", "link", "current_stage", "evidence_type", "clinical_areas", "relevance",
                 "materiality"]
COLUMNS_HUMAN = ["ai_relevant", "correct_stage", "correct_evidence_type", "correct_areas", "correct_materiality",
                 "same_event_as", "note"]
MEASURES = (("stage", "current_stage", "correct_stage", "Classification accuracy (stage)"),
            ("evidence_type", "evidence_type", "correct_evidence_type", "Evidence-type accuracy"),
            ("materiality", "materiality", "correct_materiality", "Decision identification (materiality)"))


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def _areas_by_id(log_path, build_id):
    """Clinical areas the build assigned, from the detection log's classification for that build."""
    out = {}
    if not log_path:
        return out
    for line in open(log_path, encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        hist = r.get("classification_history") or []
        pick = [h for h in hist if h.get("build_id") == build_id] or hist[-1:]
        if pick:
            out[r["id"]] = "; ".join(pick[-1].get("clinical_area") or [])
    return out


def freeze(export, log_path, out_path, label=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    doc = json.loads(Path(export).read_text(encoding="utf-8"))
    built = (doc.get("generated_at") or "")[:10]
    areas = _areas_by_id(log_path, built)
    wb = Workbook()
    ins = wb.active
    ins.title = "instructions"
    label = label or f"full-build audit, {built}"
    for line in [label, f"Build generated {doc.get('generated_at')} · taxonomy {doc.get('taxonomy_version')} · "
                 f"{len(doc.get('items', []))} items", ""] + (__doc__.split("The reviewer fills, per row:")[1]
                                                               .split("`score`")[0].strip("\n").splitlines()):
        ins.append([line])
    ins.append([""])
    ins.append(["Nothing in the reviewer columns is pre-filled. Scores are computed only from rows with ai_relevant."])
    ws = wb.create_sheet("register")
    ws.append(COLUMNS_BUILD + COLUMNS_HUMAN)
    for c in ws[1]:
        c.font = Font(bold=True)
    for c in ws[1][len(COLUMNS_BUILD):]:
        c.fill = PatternFill("solid", fgColor="FFF2CC")
    for i in doc.get("items", []):
        ws.append([i.get("id"), i.get("title"), i.get("resolved_url") or i.get("url"), i.get("stage"),
                   i.get("evidence_type"), areas.get(i.get("id"), ""), i.get("healthcare_relevance"),
                   i.get("materiality")] + [None] * len(COLUMNS_HUMAN))
    n = ws.max_row
    dv = DataValidation(type="list", formula1='"y,n"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"I2:I{n}")
    ws.freeze_panes = "C2"
    for col, w in zip("ABCDEFGHIJKLMNO", (14, 70, 40, 12, 22, 22, 16, 22, 10, 14, 22, 22, 20, 14, 30)):
        ws.column_dimensions[col].width = w
    meta = wb.create_sheet("meta")
    meta.append(["label", label])
    meta.append(["build_generated_at", doc.get("generated_at")])
    meta.append(["taxonomy_version", doc.get("taxonomy_version")])
    meta.append(["frozen_on", dt.date.today().isoformat()])
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return n - 1


def read_register(path):
    """(label, rows) from a register workbook; rows are dicts keyed by the column names."""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    label = None
    if "meta" in wb.sheetnames:
        for k, v in wb["meta"].iter_rows(values_only=True):
            if k == "label":
                label = v
    rows = list(wb["register"].iter_rows(values_only=True))
    head = [str(h or "") for h in rows[0]]
    return label, [dict(zip(head, r)) for r in rows[1:] if any(v not in (None, "") for v in r)]


def _norm(v):
    return re.sub(r"\s+", " ", str(v or "")).strip().lower()


def score(rows, label="full-build audit"):
    """The audit measures from filled rows. Reviewed = ai_relevant is y/n. A blank correct_* means the build's value
    was right; a filled one is compared with the build's value (case/space-insensitive)."""
    reviewed = [r for r in rows if _norm(r.get("ai_relevant")) in ("y", "n", "yes", "no")]
    ai = [r for r in reviewed if _norm(r.get("ai_relevant")) in ("y", "yes")]
    res = {"label": label, "n_items": len(rows), "n_reviewed": len(reviewed), "measures": {}}

    def put(key, name, k, n):
        ci = wilson(k, n)
        res["measures"][key] = {"name": name, "k": k, "n": n, "rate": (k / n) if n else None,
                                "ci95": [ci[0], ci[1]] if ci else None}

    put("ai_relevance", "AI-relevance precision", len(ai), len(reviewed))
    for key, have, want, name in MEASURES:
        k = sum(1 for r in ai if not _norm(r.get(want)) or _norm(r.get(want)) == _norm(r.get(have)))
        put(key, name, k, len(ai))
    return res


def render(res):
    L = [f"## {res['label'][:1].upper() + res['label'][1:]}", ""]
    if not res["n_reviewed"]:
        return L + [f"Not yet filled: 0 of {res['n_items']} rows reviewed.", ""]
    L.append(f"{res['n_reviewed']} of {res['n_items']} items reviewed. Stage, evidence type and materiality are "
             f"graded on the items the reviewer marked AI-relevant.")
    L.append("")
    L.append("| measure | result | 95% CI (Wilson) |")
    L.append("|---|---|---|")
    for m in res["measures"].values():
        if m["n"]:
            L.append(f"| {m['name']} | {100*m['rate']:.0f}% ({m['k']}/{m['n']}) | "
                     f"{100*m['ci95'][0]:.0f}–{100*m['ci95'][1]:.0f}% |")
        else:
            L.append(f"| {m['name']} | n/a | — |")
    L.append("")
    return L


def methodology_line(metrics):
    """One sentence for the Methodology page from promoted audit metrics ("" when there are none)."""
    if not metrics or not metrics.get("n_reviewed"):
        return ""
    parts = []
    for key in ("stage", "ai_relevance", "evidence_type", "materiality"):
        m = metrics["measures"].get(key) or {}
        if m.get("n"):
            parts.append(f"{m['name'][:1].lower() + m['name'][1:]} {100*m['rate']:.0f}% "
                         f"({100*m['ci95'][0]:.0f}–{100*m['ci95'][1]:.0f}%)")
    return (f"{metrics['label'][:1].upper() + metrics['label'][1:]} ({metrics['n_reviewed']} items): "
            + "; ".join(parts) + ".") if parts else ""


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--export", default="docs/data/feed-latest.json")
    f.add_argument("--log", default="")
    f.add_argument("--out", required=True)
    s = sub.add_parser("score")
    s.add_argument("register")
    a = ap.parse_args(argv)
    if a.cmd == "freeze":
        print(f"froze {freeze(a.export, a.log, a.out)} items")
        return 0
    label, rows = read_register(a.register)
    print("\n".join(render(score(rows, label or "full-build audit"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
