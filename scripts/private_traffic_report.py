"""Private traffic report from Search Console and GA4.

Runs with Google Application Default Credentials (in GitHub Actions: the keyless
Workload Identity login from google-github-actions/auth). Writes the report as
JSON to the given path and prints nothing about the numbers, because workflow
logs of this public repository are public. The workflow encrypts the file for a
single recipient before uploading it.
"""
import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from urllib.parse import quote, urlparse

import google.auth
from google.auth.transport.requests import AuthorizedSession

SCOPES = [
    "https://www.googleapis.com/auth/webmasters.readonly",
    "https://www.googleapis.com/auth/analytics.readonly",
]
KST = dt.timezone(dt.timedelta(hours=9))


def section(path):
    path = path or "/"
    if path.startswith("/blog"):
        return "blog"
    if path.startswith("/live_book") or path.startswith("/book"):
        return "book_detail"
    if path.startswith("/search"):
        return "search"
    if path in ("/", ""):
        return "home"
    if path.startswith("/shelf") or path.startswith("/my-shelf"):
        return "shelf"
    return "other"


def windows(end, days=28):
    cur_start = end - dt.timedelta(days=days - 1)
    prev_end = cur_start - dt.timedelta(days=1)
    prev_start = prev_end - dt.timedelta(days=days - 1)
    return (cur_start, end), (prev_start, prev_end)


def gsc_query(session, site, start, end, dimensions, limit=25000):
    url = f"https://searchconsole.googleapis.com/webmasters/v3/sites/{quote(site, safe='')}/searchAnalytics/query"
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": dimensions,
            "rowLimit": limit, "dataState": "final"}
    res = session.post(url, json=body, timeout=60)
    res.raise_for_status()
    return res.json().get("rows", [])


def ga_report(session, prop, start, end, dimensions, metrics, limit=100000):
    url = f"https://analyticsdata.googleapis.com/v1beta/properties/{prop}:runReport"
    body = {"dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
            "dimensions": [{"name": d} for d in dimensions],
            "metrics": [{"name": m} for m in metrics], "limit": limit}
    res = session.post(url, json=body, timeout=60)
    res.raise_for_status()
    rows = []
    for row in res.json().get("rows", []):
        dims = [v.get("value", "") for v in row.get("dimensionValues", [])]
        mets = [float(v.get("value", 0) or 0) for v in row.get("metricValues", [])]
        rows.append((dims, mets))
    return rows


def gsc_sections(rows):
    out = defaultdict(lambda: {"clicks": 0, "impressions": 0})
    for row in rows:
        key = section(urlparse(row["keys"][0]).path)
        out[key]["clicks"] += row.get("clicks", 0)
        out[key]["impressions"] += row.get("impressions", 0)
    return dict(out)


def weekly(pairs):
    """pairs: iterable of (date, value dict) -> list of week buckets (Mon start)."""
    buckets = defaultdict(lambda: defaultdict(float))
    for day, values in pairs:
        week = day - dt.timedelta(days=day.weekday())
        for k, v in values.items():
            buckets[week][k] += v
    return [{"week": w.isoformat(), **{k: round(v, 1) for k, v in vals.items()}} for w, vals in sorted(buckets.items())]


def gsc_report(session, site, today):
    end = today - dt.timedelta(days=3)
    (cs, ce), (ps, pe) = windows(end)
    cur_pages = gsc_query(session, site, cs, ce, ["page"])
    prev_pages = gsc_query(session, site, ps, pe, ["page"])
    blog_pages = sorted((r for r in cur_pages if urlparse(r["keys"][0]).path.startswith("/blog")),
                        key=lambda r: (-r.get("clicks", 0), -r.get("impressions", 0)))[:20]
    queries = gsc_query(session, site, cs, ce, ["query"], limit=30)
    daily = gsc_query(session, site, end - dt.timedelta(days=83), end, ["date"])
    return {
        "current": [cs.isoformat(), ce.isoformat()],
        "previous": [ps.isoformat(), pe.isoformat()],
        "sections_current": gsc_sections(cur_pages),
        "sections_previous": gsc_sections(prev_pages),
        "blog_pages_indexed_with_impressions": sum(1 for r in cur_pages if urlparse(r["keys"][0]).path.startswith("/blog")),
        "top_blog_pages": [{"path": urlparse(r["keys"][0]).path, "clicks": r.get("clicks", 0),
                            "impressions": r.get("impressions", 0), "position": round(r.get("position", 0), 1)}
                           for r in blog_pages],
        "top_queries": [{"query": r["keys"][0], "clicks": r.get("clicks", 0), "impressions": r.get("impressions", 0),
                         "position": round(r.get("position", 0), 1)} for r in queries],
        "weekly": weekly((dt.date.fromisoformat(r["keys"][0]),
                          {"clicks": r.get("clicks", 0), "impressions": r.get("impressions", 0)}) for r in daily),
    }


def ga_landing(rows):
    out = defaultdict(lambda: {"sessions": 0, "users_summed": 0})
    for dims, mets in rows:
        key = section(dims[0].split("?")[0])
        out[key]["sessions"] += mets[0]
        out[key]["users_summed"] += mets[1]
    return dict(out)


def ga4_report(session, prop, today):
    end = today - dt.timedelta(days=1)
    (cs, ce), (ps, pe) = windows(end)
    channel = {}
    for name, (s, e) in (("current", (cs, ce)), ("previous", (ps, pe))):
        channel[name] = {d[0]: {"sessions": m[0], "users": m[1]}
                         for d, m in ga_report(session, prop, s, e, ["sessionDefaultChannelGroup"], ["sessions", "totalUsers"])}
    landing_cur = ga_report(session, prop, cs, ce, ["landingPage"], ["sessions", "totalUsers"])
    landing_prev = ga_report(session, prop, ps, pe, ["landingPage"], ["sessions", "totalUsers"])
    blog_landing = sorted(((d[0], m[0]) for d, m in landing_cur if d[0].startswith("/blog")), key=lambda x: -x[1])[:20]
    source_blog = ga_report(session, prop, cs, ce, ["landingPage", "sessionSource"], ["sessions"])
    blog_sources = defaultdict(float)
    for d, m in source_blog:
        if d[0].startswith("/blog"):
            blog_sources[d[1]] += m[0]
    daily = ga_report(session, prop, end - dt.timedelta(days=83), end, ["date"], ["sessions", "totalUsers"])
    pages = ga_report(session, prop, cs, ce, ["pagePath"], ["screenPageViews"])
    return {
        "current": [cs.isoformat(), ce.isoformat()],
        "previous": [ps.isoformat(), pe.isoformat()],
        "channels": channel,
        "landing_current": ga_landing(landing_cur),
        "landing_previous": ga_landing(landing_prev),
        "top_blog_landing": [{"path": p, "sessions": s} for p, s in blog_landing],
        "blog_landing_sources": dict(sorted(blog_sources.items(), key=lambda x: -x[1])[:10]),
        "pageviews_by_section": {k: v["views"] for k, v in _views(pages).items()},
        "weekly": weekly((dt.datetime.strptime(d[0], "%Y%m%d").date(), {"sessions": m[0], "users_summed": m[1]}) for d, m in daily),
    }


def _views(rows):
    out = defaultdict(lambda: {"views": 0})
    for dims, mets in rows:
        out[section(dims[0])]["views"] += mets[0]
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site-url", default="https://www.soulib.kr/")
    parser.add_argument("--ga4-property", default="520644239")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    credentials, _ = google.auth.default(scopes=SCOPES)
    session = AuthorizedSession(credentials)
    today = dt.datetime.now(KST).date()
    report = {"generated_kst": dt.datetime.now(KST).isoformat(timespec="minutes")}
    for name, fn in (("search_console", lambda: gsc_report(session, args.site_url, today)),
                     ("ga4", lambda: ga4_report(session, args.ga4_property, today))):
        try:
            report[name] = fn()
        except Exception as exc:  # report which source failed without leaking data
            report[name] = {"error": type(exc).__name__, "detail": str(exc)[:300]}
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=1)
    failed = [k for k in ("search_console", "ga4") if "error" in report[k]]
    print("private traffic report written" + (f"; failed sources: {', '.join(failed)}" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
