"""Weekly outbound-link check (not part of the daily build).

Checks every outbound article link in the current published build (docs/data/feed-latest.json) with polite rate
limiting: one request at a time, at least REQUEST_GAP seconds between requests and HOST_GAP seconds between requests
to the same host; HEAD first, GET when HEAD is refused. The full status list goes to the private store only
(link-check.json); the public site shows only "N links checked, N broken" in Build details. It never removes items.

    python link_check.py [--out local.json] [--limit N]
"""
import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent
REQUEST_GAP, HOST_GAP, TIMEOUT = 1.0, 5.0, 20
UA = "AI-in-Health-Evidence-Monitor-LinkCheck/1.0 (+https://asarmah123.github.io/ai-health-evidence-monitor/)"


def classify_status(code):
    """ok (2xx/3xx) · broken (404, 410, or no response) · unverified (refused, rate-limited or a server error: the
    link may work for a reader)."""
    if code is None or code in (404, 410):
        return "broken"
    if 200 <= code < 400:
        return "ok"
    return "unverified"


def summary(results, checked_at):
    """The counts the public side may show (no URLs, no sources)."""
    return {"checked_at": checked_at, "checked": len(results),
            "broken": sum(1 for r in results if r["status"] == "broken"),
            "unverified": sum(1 for r in results if r["status"] == "unverified")}


def links_of_build(path=None):
    """(id, href) of every item in the published export: the resolved article URL, else the item's own URL."""
    d = json.loads(Path(path or ROOT / "docs" / "data" / "feed-latest.json").read_text(encoding="utf-8"))
    out = []
    for i in d.get("items", []):
        href = i.get("resolved_url") or i.get("url") or ""
        if href.startswith(("http://", "https://")):
            out.append((i.get("id", ""), href))
    return out


def check(links, session=None, sleep=time.sleep, clock=time.monotonic):
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    last, last_host, out = None, {}, []
    for iid, url in links:
        host = urlparse(url).netloc.lower()
        wait = max(REQUEST_GAP - (clock() - last) if last is not None else 0,
                   HOST_GAP - (clock() - last_host[host]) if host in last_host else 0)
        if wait > 0:
            sleep(wait)
        code = None
        try:
            r = s.head(url, allow_redirects=True, timeout=TIMEOUT)
            code = r.status_code
            if code in (400, 403, 405, 501):                # HEAD refused: try GET once
                r = s.get(url, allow_redirects=True, timeout=TIMEOUT, stream=True)
                code = r.status_code
                r.close()
        except requests.RequestException:
            code = None
        last = last_host[host] = clock()
        out.append({"id": iid, "url": url, "code": code, "status": classify_status(code)})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Weekly outbound-link check")
    ap.add_argument("--out", help="also write the full report to this local file (keep it private)")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)
    links = links_of_build()
    if a.limit:
        links = links[:a.limit]
    results = check(links)
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    report = dict(summary(results, today), detail=results)
    print(json.dumps(summary(results, today)))
    if a.out:
        Path(a.out).write_text(json.dumps(report, indent=1), encoding="utf-8")
    token = os.environ.get("PRIVATE_DATA_TOKEN")
    if token:
        import build
        _, sha = build.private_get("link-check.json", token)
        if not build.private_put("link-check.json", json.dumps(report, indent=1), token, sha, f"link check {today}"):
            sys.exit("link check: private write failed")


if __name__ == "__main__":
    main()
