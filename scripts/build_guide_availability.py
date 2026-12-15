"""Record which popular e-books each district library could lend this morning.

For every library guide page (/libraries/<key>) this checks up to 40 of the
popular catalog books that the district's own (owned-collection) library holds
and writes web/data/guide_availability.json:

- book_ids: the library's own book numbers, found once with a one-library
  live search and reused on later days (books not found are retried after a week)
- libraries: per library, when it was checked and each book's result
  (available / loaned with the number waiting / failed)

Loan status goes through the same status routes the site uses
(web/status_api_routes.py), called in-process, so Soulib's servers are not used.
One request at a time per library with at least --delay seconds between them.
A library that fails 5 times in a row is not asked again that day; it, and a
library whose checks mostly fail, keeps its previous record and gets no new one.
With --probe it only checks one book per library and prints whether this
machine can read each library (used before the daily job is turned on).

Needs outbound network access: runs in GitHub Actions
(.github/workflows/guide-availability.yml).
"""

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

ROOT_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT_DIR / "web"
sys.path.insert(0, str(WEB_DIR))

os.environ.setdefault("LIVE_SEARCH_TOTAL_TIMEOUT", "12")
os.environ.setdefault("LIVE_SEARCH_LIBRARY_TIMEOUT", "8")
# The site starts a few libraries as "known unreachable" (overseas region); this job asks them for real.
os.environ.setdefault("LIVE_SEARCH_KNOWN_UNAVAILABLE", "")

from flask import Flask  # noqa: E402

import seo_books  # noqa: E402
from config import LIBRARIES  # noqa: E402
from library_guides import get_library_guides  # noqa: E402
from live_search.service import live_search  # noqa: E402
from live_search_routes import STATUS_REQUIRED_FIELDS, _status_kind  # noqa: E402
from status_api_routes import status_api_bp  # noqa: E402

KST = timezone(timedelta(hours=9))
DATA_PATH = WEB_DIR / "data" / "guide_availability.json"
VERSION = 1
# Fields needed to ask a library for one book's status (web/static/js/library_status.js KEEP).
ID_FIELDS = ("code", "platform_code", "service_type", "brcd", "ctts_dvsn_code", "ctgr_id",
             "sntn_auth_code", "goods_id", "content_id", "product_cd", "category_id")
REQUEST_LIMIT_SEC = 20
MISSING_RETRY_DAYS = 7
STALE_REWRITE_HOURS = 20
GIVE_UP_AFTER = 5  # this many failures in a row: stop asking this library today

_status_app = Flask(__name__)
_status_app.register_blueprint(status_api_bp)


def _now():
    return datetime.now(KST)


def _status_url(lib, title):
    """Python twin of SoulibLibraryStatus.url (web/static/js/library_status.js)."""
    kind = _status_kind(lib)
    required = STATUS_REQUIRED_FIELDS.get(kind)
    if lib.get("service_type") == "Subscription" or not required:
        return ""
    if not all((lib.get(field) or "").strip() for field in required):
        return ""
    t = lambda field: (lib.get(field) or "").strip()  # noqa: E731
    if kind == "kyobo":
        return "/api/kyobo_status?" + urlencode({"library_code": t("code"), "brcd": t("brcd"), "ctts_dvsn_code": t("ctts_dvsn_code"),
                                                  "ctgr_id": t("ctgr_id"), "sntn_auth_code": t("sntn_auth_code")})
    if kind == "dobong":
        return "/api/dobong_status?" + urlencode({"brcd": t("brcd"), "product_cd": t("product_cd"), "category_id": t("category_id")})
    if kind == "yes24":
        return "/api/yes24_status?" + urlencode({"library_code": t("code"), "goods_id": t("goods_id"), "title": title})
    if kind == "bookcube":
        return "/api/bookcube_status?" + urlencode({"library_code": t("code"), "content_id": t("content_id")})
    if kind == "gangnam":
        return "/api/gangnam_status?" + urlencode({"library_code": t("code"), "content_id": t("content_id"), "title": title})
    if kind == "eunpyeong":
        return "/api/eunpyeong_status?" + urlencode({"content_id": t("content_id")})
    if kind == "seoul":
        return "/api/seoul_status?" + urlencode({"content_id": t("content_id")})
    if kind == "sen":
        return "/api/sen_status?" + urlencode({"library_code": t("code"), "content_id": t("content_id")})
    return ""


def _result(status):
    """Same rule as the detail page: a free copy with nobody waiting can be borrowed now."""
    try:
        loaned = int((status or {}).get("loaned") or 0)
        total = int((status or {}).get("total") if (status or {}).get("total") is not None else (status or {}).get("owned") or 0)
        reserved = int((status or {}).get("reserved") or 0)
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    if total > loaned and reserved == 0:
        return {"status": "available"}
    return {"status": "loaned", "reserved": reserved}


def ask_status(lib, title):
    """One status request. Returns ({status...} | None, seconds)."""
    url = _status_url(lib, title)
    if not url:
        return None, 0.0
    started = time.monotonic()
    with _status_app.test_client() as client:
        res = client.get(url)
    took = time.monotonic() - started
    if res.status_code != 200 or took > REQUEST_LIMIT_SEC:
        return None, took
    return _result((res.get_json(silent=True) or {}).get("status")), took


def find_book_id(code, book):
    """One-library search for this catalog book. Returns (fields | None, failed?)."""
    payload = live_search(query=book["title"], field="title", libraries_raw=code, limit=10)
    meta = (payload or {}).get("meta") or {}
    if meta.get("failed_libraries") or meta.get("unavailable_libraries"):
        return None, True
    items = (payload or {}).get("items") or []
    best, _score, _reasons = seo_books._best_validation_match({"title": book["title"], "author": book.get("author") or ""}, items)
    if not best:
        return None, False
    for lib in best.get("libraries") or []:
        if lib.get("code") == code:
            fields = {field: str(lib.get(field) or "")[:120] for field in ID_FIELDS if lib.get(field)}
            fields["title"] = (best.get("title") or book["title"])[:160]
            return fields, False
    return None, False


def guide_libraries():
    """(guide key, owned library code) for every guide page; subscription collections have no status."""
    out = []
    for guide in get_library_guides():
        for code in guide["codes"]:
            if (LIBRARIES.get(code) or {}).get("service_type") != "Subscription":
                out.append((guide["key"], code))
                break
    return out


def candidates(code, limit):
    """Popular catalog books this library holds, in the guide page's order (most-held first)."""
    picked = []
    for book in seo_books.get_seo_books():
        snapshot = book.get("snapshot") or {}
        if not snapshot.get("image_url"):
            continue
        if any(lib.get("code") == code for lib in snapshot.get("libraries") or []):
            picked.append(book)
    picked.sort(key=lambda book: -int((book.get("snapshot") or {}).get("holding_count") or (book.get("snapshot") or {}).get("library_count") or 0))
    return picked[:limit]


def _days_since(value, today):
    try:
        return (today - datetime.strptime(value, "%Y-%m-%d").date()).days
    except Exception:
        return 9999


class Pacer:
    """At least `delay` seconds between the starts of two requests to one library."""

    def __init__(self, delay):
        self.delay = delay
        self.last = 0.0

    def wait(self):
        gap = self.last + self.delay - time.monotonic()
        if gap > 0:
            time.sleep(gap)
        self.last = time.monotonic()


def check_library(code, books, ids, delay, deadline):
    """Find missing book numbers, then ask each book's status, one request at a time."""
    pacer = Pacer(delay)
    today = _now().date()
    stats = {"searches": 0, "search_failures": 0, "status_requests": 0, "gave_up": False}
    in_a_row = 0
    for book in books:
        known = ids.get(book["slug"])
        if known and (known.get("fields") or _days_since(known.get("searched_at"), today) < MISSING_RETRY_DAYS):
            continue
        if time.monotonic() > deadline:
            break
        pacer.wait()
        stats["searches"] += 1
        try:
            fields, failed = find_book_id(code, book)
        except Exception:
            fields, failed = None, True
        if failed:
            stats["search_failures"] += 1
            in_a_row += 1
            if in_a_row >= GIVE_UP_AFTER:
                # The site looks down: ask it nothing more today, statuses included.
                stats["gave_up"] = True
                return [], 0, stats
            continue
        in_a_row = 0
        ids[book["slug"]] = {"fields": fields, "found_at": today.isoformat()} if fields else {"searched_at": today.isoformat()}

    rows, failures = [], 0
    in_a_row = 0
    for book in books:
        fields = (ids.get(book["slug"]) or {}).get("fields")
        if not fields:
            continue
        if time.monotonic() > deadline:
            break
        pacer.wait()
        stats["status_requests"] += 1
        try:
            result, _took = ask_status(fields, fields.get("title") or book["title"])
        except Exception:
            result = None
        if result is None:
            failures += 1
            in_a_row += 1
            rows.append({"slug": book["slug"], "status": "failed"})
            if in_a_row >= GIVE_UP_AFTER:
                stats["gave_up"] = True
                break
        else:
            in_a_row = 0
            rows.append({"slug": book["slug"], **result})
    return rows, failures, stats


def _comparable(data):
    """Everything except check times, to tell whether a run changed anything."""
    libraries = {code: entry.get("books") for code, entry in (data.get("libraries") or {}).items()}
    return json.dumps({"libraries": libraries, "book_ids": data.get("book_ids")}, sort_keys=True, ensure_ascii=False)


def read_data(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("version") == VERSION:
            return data
    except Exception:
        pass
    return {"version": VERSION, "libraries": {}, "book_ids": {}}


def run(args):
    path = Path(args.out)
    old = read_data(path)
    data = json.loads(json.dumps(old))
    targets = guide_libraries()
    if args.only:
        wanted = set(args.only.split(","))
        targets = [t for t in targets if t[0] in wanted or t[1] in wanted]
    deadline = time.monotonic() + args.time_budget
    started_at = _now()

    def one(target):
        key, code = target
        books = candidates(code, args.per_library)
        ids = dict(data["book_ids"].get(code) or {})
        rows, failures, stats = check_library(code, books, ids, args.delay, deadline)
        return key, code, books, ids, rows, failures, stats

    summary = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for key, code, books, ids, rows, failures, stats in pool.map(one, targets):
            data["book_ids"][code] = ids
            checked = len(rows)
            ok = checked - failures
            recorded = checked > 0 and failures * 2 <= checked and not stats.get("gave_up")
            if recorded:
                data["libraries"][code] = {
                    "guide": key,
                    "checked_at": started_at.isoformat(timespec="minutes"),
                    "books": rows,
                }
            summary.append((key, code, len(books), stats, ok, failures, recorded))
            print(f"{key:13} {code:16} candidates={len(books):2} searches={stats['searches']:2} "
                  f"search_failures={stats['search_failures']:2} status_ok={ok:2} status_failed={failures:2} "
                  f"available={sum(1 for r in rows if r.get('status') == 'available'):2} "
                  f"{'recorded' if recorded else 'NOT recorded (kept previous)'}", flush=True)

    changed = _comparable(data) != _comparable(old)
    newest_old = max((entry.get("checked_at") or "" for entry in old["libraries"].values()), default="")
    try:
        old_age_h = (started_at - datetime.fromisoformat(newest_old)).total_seconds() / 3600
    except ValueError:
        old_age_h = 9999
    if not changed and old_age_h < STALE_REWRITE_HOURS:
        print("No result changed; file left as is.")
        return 0
    data["generated_at"] = started_at.isoformat(timespec="minutes")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    print(f"Wrote {path} ({sum(1 for s in summary if s[-1])}/{len(summary)} libraries recorded).")
    return 0


def probe(args):
    """One book per library: can this machine find a book number and read its status?"""
    rows = []
    for key, code in guide_libraries():
        if args.only and key not in args.only.split(",") and code not in args.only.split(","):
            continue
        platform = (LIBRARIES.get(code) or {}).get("platform_code") or (LIBRARIES.get(code) or {}).get("platform") or ""
        search, status, note = "no catalog books", "-", ""
        books = candidates(code, 3)
        if not books:
            # The popular-book catalog lists no book for this library; try generally popular titles.
            books, note = seo_books.get_seo_books()[:3], "(catalog has none)"
        for book in books:
            t0 = time.monotonic()
            try:
                fields, failed = find_book_id(code, book)
            except Exception as exc:
                fields, failed, note = None, True, type(exc).__name__
            search_s = time.monotonic() - t0
            if failed:
                search = f"fail {search_s:.1f}s"
                continue
            if not fields:
                search, note = f"not found {search_s:.1f}s", book["title"]
                continue
            search = f"ok {search_s:.1f}s"
            time.sleep(args.delay)
            result, took = ask_status(fields, fields.get("title") or book["title"])
            status = f"{'ok ' + result['status'] if result else 'fail'} {took:.1f}s"
            note = book["title"]
            break
        rows.append((key, code, platform, search, status, note))
        print(f"{key:13} {code:16} {platform:14} search={search:16} status={status:20} {note}", flush=True)
        time.sleep(args.delay)
    readable = [r for r in rows if r[4].startswith("ok")]
    print(f"\nreadable {len(readable)}/{len(rows)}; not readable: {', '.join(r[0] for r in rows if not r[4].startswith('ok')) or 'none'}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default=str(DATA_PATH))
    parser.add_argument("--per-library", type=int, default=40)
    parser.add_argument("--delay", type=float, default=1.0, help="Seconds between requests to one library.")
    parser.add_argument("--workers", type=int, default=6, help="Libraries checked side by side (each one request at a time).")
    parser.add_argument("--time-budget", type=int, default=25 * 60)
    parser.add_argument("--only", default="", help="Comma-separated guide keys or library codes.")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    return probe(args) if args.probe else run(args)


if __name__ == "__main__":
    sys.exit(main())
