"""Grouping (cluster) validation: draw a review sample, then score it once a human has filled it in.

    python tests/cluster_audit.py sample --builds 30 --out <private folder>/cluster_audit.csv
    python tests/cluster_audit.py sample --log <detection log .jsonl> [--feeds <config>] --out <private folder>/...
    python tests/cluster_audit.py score <filled csv> [--publish]

sample: up to 40 multi-item clusters (all if fewer) and up to 40 near-miss pairs, stratified by stage. A near-miss pair
is two items in different clusters, dated within 7 days, that share a monitored body or a topic (a topic tag, or the
same stage with overlapping title terms). Items are pooled from the published export of the last N builds (git
history of docs/data/feed-latest.json; each item once, as last published), or, with --log, a detection log is grouped
afresh with the current rules (build.assign_event_clusters), its stages read with the feed configuration if given. The review CSV names
titles and sources, so it must be written OUTSIDE this repository (the private reviews folder).

score: false-merge rate (sampled clusters that are not one development) and false-split rate (near-miss pairs that
are one development), each with a Wilson 95% interval. --publish writes cluster_validation.json (rates, intervals
and n only) for Methods -> Validation.
"""
import argparse
import csv
import datetime as dt
import json
import random
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
ANSWER = "same development? (yes/no)"
HEADER = ["kind", "cluster_id", "titles", "dates", "sources", ANSWER]
NEAR_DAYS = 7
_STOP = set("a an the of for in on and or to with by from as at is are be its new ai using use based study".split())


def _terms(t):
    return {w for w in re.findall(r"[a-z0-9]+", (t or "").lower()) if len(w) > 2 and w not in _STOP}


def _date(s):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _topics(r):
    t = r.get("topics") or []
    return set(t if isinstance(t, list) else re.split(r"[;,]\s*", t)) - {""}


def _body(r):
    try:
        import build
        return build._item_body({"source": r.get("source", ""), "title": r.get("title", ""), "summary": ""})
    except Exception:
        return ""


def _sim(a, b):
    ta, tb = _terms(a.get("title")), _terms(b.get("title"))
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def _related(a, b):
    """Same monitored body, or same topic (a shared topic tag, or same stage and overlapping title terms); either way
    the titles share at least one term."""
    s = _sim(a, b)
    if not s:
        return False
    ba, bb = _body(a), _body(b)
    if ba and ba == bb:
        return True
    if _topics(a) & _topics(b):
        return True
    return a.get("stage") == b.get("stage") and s >= 0.25


def _stratified(groups, n, rnd, ranked=False):
    """Round-robin over strata (sorted), each stratum shuffled (or, ranked, in the given order): at most n picks."""
    pools = {k: (list(reversed(v)) if ranked else rnd.sample(v, len(v))) for k, v in sorted(groups.items())}
    out = []
    while len(out) < n and any(pools.values()):
        for k in list(pools):
            if pools[k] and len(out) < n:
                out.append(pools[k].pop())
    return out


def sample(rows, n_clusters=40, n_pairs=40, seed=0):
    """(clusters, pairs): clusters = [[row, ...]] with 2+ items; pairs = [(row, row)] near misses."""
    rnd = random.Random(seed)
    by_cl, seen = {}, set()
    for r in rows:      # newest build first: each item once, as last published; only exports that carry the grouping
        if not r.get("cluster_id") or r.get("id") in seen:
            continue
        seen.add(r.get("id"))
        by_cl.setdefault(r["cluster_id"], []).append(r)
    multi = {k: v for k, v in by_cl.items() if len(v) > 1}
    strata = {}
    for k, v in multi.items():
        strata.setdefault(v[0].get("stage", ""), []).append(k)
    clusters = [multi[k] for k in _stratified(strata, n_clusters, rnd)]
    leads = [v[0] for v in by_cl.values()]
    cand = {}
    for i, a in enumerate(leads):
        da = _date(a.get("date"))
        for b in leads[i + 1:]:
            db = _date(b.get("date"))
            if da and db and abs((da - db).days) <= NEAR_DAYS and a.get("cluster_id") != b.get("cluster_id") \
                    and _related(a, b):
                cand.setdefault(a.get("stage", ""), []).append((_sim(a, b), a, b))
    # the nearest misses first: most similar titles within each stage
    cand = {k: [(a, b) for _s, a, b in sorted(v, key=lambda x: -x[0])] for k, v in cand.items()}
    pairs = _stratified(cand, n_pairs, rnd, ranked=True)
    return clusters, pairs


def write_csv(out, clusters, pairs):
    out = Path(out)
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        for c in clusters:
            w.writerow(["cluster", c[0].get("cluster_id", ""), " || ".join(r.get("title", "") for r in c),
                        " || ".join(str(r.get("date", "")) for r in c), " || ".join(r.get("source", "") for r in c), ""])
        for a, b in pairs:
            w.writerow(["pair", f'{a.get("cluster_id", "")} | {b.get("cluster_id", "")}',
                        f'{a.get("title", "")} || {b.get("title", "")}', f'{a.get("date", "")} || {b.get("date", "")}',
                        f'{a.get("source", "")} || {b.get("source", "")}', ""])


def score_rows(rows):
    """{false_merge: {k, n, lo, hi}, false_split: {...}}: k = clusters answered 'no' / pairs answered 'yes';
    n counts answered rows only; lo / hi are the Wilson 95% bounds in whole percent."""
    import run_precision as rp

    def one(kind, bad):
        ans = [(r.get(ANSWER) or "").strip().lower() for r in rows if r.get("kind") == kind]
        ans = [a for a in ans if a in ("yes", "no")]
        k, n = sum(1 for a in ans if a == bad), len(ans)
        lo, hi = rp.wilson(k, n) if n else (0, 0)
        return {"k": k, "n": n, "lo": round(100 * lo), "hi": round(100 * hi)}
    return {"false_merge": one("cluster", "no"), "false_split": one("pair", "yes")}


def rows_from_git(builds):
    """Export rows of the last `builds` published builds (git history of docs/data/feed-latest.json)."""
    shas = subprocess.run(["git", "log", f"-{builds}", "--format=%H", "--", "docs/data/feed-latest.json"],
                          cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    out = []
    for sha in shas:
        try:
            d = json.loads(subprocess.run(["git", "show", f"{sha}:docs/data/feed-latest.json"], cwd=ROOT,
                                          capture_output=True, text=True, encoding="utf-8", check=True).stdout)
        except (subprocess.CalledProcessError, ValueError):
            continue
        out += d.get("items", [])
    return out


def rows_from_log(path, feeds=None):
    """Detection-log rows grouped with the current rules; stage from the configured feed stage (classified as the
    build would) when a feed configuration is given, else ''."""
    import build
    layer_of = {}
    if feeds:
        import yaml
        cfg = yaml.safe_load(Path(feeds).read_text(encoding="utf-8"))
        for sec in (cfg.values() if isinstance(cfg, dict) else []):
            for f in (sec if isinstance(sec, list) else []):
                if isinstance(f, dict) and f.get("name") and f.get("layer"):
                    layer_of[f["name"]] = f["layer"]
        build.set_publishers(cfg)
    items = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not r.get("title"):
            continue
        it = {"id": r.get("id", ""), "title": r["title"], "summary": "", "source": r.get("source", ""),
              "url": r.get("canonical_url") or r.get("url", ""), "date": (r.get("date") or "")[:10]}
        if it["source"] in layer_of:
            it["stage"] = build.classify_for_eval(dict(it, declared_layer=layer_of[it["source"]]))["stage"]
        items.append(it)
    build.assign_event_clusters(items)
    for it in items:
        it["layer"] = it.get("stage", "")
    return [{k: v for k, v in it.items() if not k.startswith("_")} for it in items]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--builds", type=int, default=30)
    s.add_argument("--log", help="a detection log (.jsonl) to group afresh with the current rules")
    s.add_argument("--feeds", help="the feed configuration, for each item's stage (with --log)")
    s.add_argument("--n", type=int, default=40)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--out", required=True)
    c = sub.add_parser("score")
    c.add_argument("csv")
    c.add_argument("--publish", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "sample":
        out = Path(a.out).resolve()
        if ROOT in out.parents:
            sys.exit("refusing to write the review CSV inside the public repository")
        rows = rows_from_log(a.log, a.feeds) if a.log else rows_from_git(a.builds)
        clusters, pairs = sample(rows, a.n, a.n, a.seed)
        write_csv(out, clusters, pairs)
        print(f"{len(clusters)} clusters, {len(pairs)} near-miss pairs -> {out}")
        return
    with open(a.csv, encoding="utf-8-sig", newline="") as f:
        res = score_rows(list(csv.DictReader(f)))
    res["reviewed_on"] = dt.date.today().isoformat()
    print(json.dumps(res, indent=1))
    if a.publish:
        (ROOT / "cluster_validation.json").write_text(json.dumps(res, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
