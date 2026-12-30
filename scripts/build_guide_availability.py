"""Record which popular e-books each district library could lend this morning.

For every library guide page (/libraries/<key>) this checks up to 40 of the
books the page lists (web/guide_books.py) that the district's own
(owned-collection) library holds and writes web/data/guide_availability.json:

- book_ids: the library's own book numbers, found once with a one-library
  live search and reused on later days (books not found are retried after a week)
- libraries: per library, when it was checked and each book's result
  (available / loaned with the number waiting / failed)

Loan status goes through the same status routes the site uses
(web/status_api_routes.py), called in-process, so Soulib's servers are not used.
One request at a time per library with at least --delay seconds between them;
after a failure the next request to that library waits 30, then 60, then 120
seconds, and a success brings it back to --delay. A library that fails 5 times
in a row is stopped, then asked once more after every other library is done
and at least 5 minutes after it stopped (skipped when under 3 minutes would be left);
if it still fails it, like a library whose checks mostly fail, keeps its
previous record and gets no new one. Every failure is logged with its time,
step (search or status) and where the connection broke.
The live search's breaker (skip a library for 5 minutes after 2 failures) is
switched off here: this job paces and stops libraries by its own rules.
A library searches at most NEW_SEARCHES_PER_RUN new book numbers a run (in the
page's order), so a day with many new books (a new page list) still leaves time
for the status checks; the rest are searched on the following mornings.
The file is saved after every library, so a run cut short (time budget, the
job's time limit) keeps every library finished so far and every number found.
With --probe it only checks one book per library and prints whether this
machine can read each library (used before the daily job is turned on).

Needs outbound network access: runs in GitHub Actions
(.github/workflows/guide-availability.yml).
"""

import argparse
import io
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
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
# Never let the live search's breaker skip a library: a skipped search costs no
# request but counted as a failure, so two real failures became five.
os.environ["LIVE_SEARCH_BREAKER_THRESHOLD"] = "1000000"

from flask import Flask  # noqa: E402

import guide_books  # noqa: E402
import seo_books  # noqa: E402
from config import LIBRARIES  # noqa: E402
from library_guides import get_library_guides  # noqa: E402
from live_search.normalizer import volumes_differ  # noqa: E402
from live_search.service import live_search  # noqa: E402
from live_search_routes import STATUS_REQUIRED_FIELDS, _status_kind  # noqa: E402
from status_api_routes import status_api_bp  # noqa: E402

KST = timezone(timedelta(hours=9))
DATA_PATH = WEB_DIR / "data" / "guide_availability.json"
VERSION = 1
# Fields needed to ask a library for one book's status (public/static/js/library_status.js KEEP).
ID_FIELDS = ("code", "platform_code", "service_type", "brcd", "ctts_dvsn_code", "ctgr_id",
             "sntn_auth_code", "goods_id", "content_id", "product_cd", "category_id")
REQUEST_LIMIT_SEC = 20
MISSING_RETRY_DAYS = 7
STALE_REWRITE_HOURS = 20
GIVE_UP_AFTER = 5  # this many failures in a row: stop asking this library (one retry at the end)
BACKOFF_SEC = (30, 60, 120)  # wait before the next request after 1, 2, 3+ failures in a row
RETRY_AFTER_SEC = 300  # a stopped library is retried no sooner than this after it stopped
RETRY_MIN_LEFT_SEC = 180  # and only if at least this much of the time budget is left then
NEW_SEARCHES_PER_RUN = 24  # new book numbers one library looks up per run (the page shows 24)

_status_app = Flask(__name__)
_status_app.register_blueprint(status_api_bp)


def _now():
    return datetime.now(KST)


# Where a failed request broke, read from the error text (never logged itself:
# it can hold the library address and the book title).
_STAGES = (
    ("tls", re.compile(r"ssl|eof occurred|certificate|handshake", re.I)),
    ("connect-timeout", re.compile(r"connecttimeout|connect timeout|connection to \S+ timed out", re.I)),
    ("connect", re.compile(r"newconnectionerror|connection refused|name ?resolution|nodename|remotedisconnected|connection aborted|connection reset|max retries", re.I)),
    ("read-timeout", re.compile(r"readtimeout|read timed out", re.I)),
    ("search-timeout", re.compile(r"search_timeout", re.I)),
    ("skipped", re.compile(r"library_temporarily_unavailable", re.I)),
    ("http", re.compile(r"httperror|\b[45]\d\d (client|server) error", re.I)),
    ("no-status", re.compile(r"status_missing", re.I)),
)
_FAILURE = threading.local()


def failure_stage(text):
    for stage, pattern in _STAGES:
        if pattern.search(text or ""):
            return stage
    return "other"


def _set_failure(stage, took):
    _FAILURE.detail = {"stage": stage, "took": took}


def _take_failure():
    detail = getattr(_FAILURE, "detail", None) or {"stage": "unknown", "took": None}
    _FAILURE.detail = None
    return detail


class _ThreadOutput(io.TextIOBase):
    """sys.stdout that, on a thread inside capture(), keeps what is printed there."""

    def __init__(self, real):
        self.real = real
        self.local = threading.local()

    def write(self, text):
        buffer = getattr(self.local, "buffer", None)
        if buffer is None:
            return self.real.write(text)
        buffer.append(text)
        return len(text)

    def flush(self):
        self.real.flush()

    def capture(self):
        output = self

        class _Capture:
            def __enter__(self):
                output.local.buffer = []
                return output.local.buffer

            def __exit__(self, *exc):
                output.local.buffer = None

        return _Capture()


_OUTPUT = None


def _captured():
    """Collect this thread's printed lines (status routes print the raw error)."""
    global _OUTPUT
    if _OUTPUT is None or sys.stdout is not _OUTPUT:
        _OUTPUT = _ThreadOutput(sys.stdout)
        sys.stdout = _OUTPUT
    return _OUTPUT.capture()


def log_failure(code, step, detail, in_a_row, next_wait):
    took = detail.get("took")
    print(f"[guide fail] {_now().isoformat(timespec='seconds')} library={code} step={step} "
          f"stage={detail.get('stage')} took={'-' if took is None else f'{took:.1f}s'} "
          f"in_a_row={in_a_row} next_wait={'stop' if next_wait is None else f'{next_wait:.0f}s'}", flush=True)


def _status_url(lib, title):
    """Python twin of SoulibLibraryStatus.url (public/static/js/library_status.js)."""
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
    with _captured() as printed:
        with _status_app.test_client() as client:
            res = client.get(url)
    took = time.monotonic() - started
    if res.status_code != 200 or took > REQUEST_LIMIT_SEC:
        stage = failure_stage("".join(printed)) if res.status_code != 200 else "slow"
        _set_failure(stage if stage != "other" else f"http-{res.status_code}", took)
        return None, took
    result = _result((res.get_json(silent=True) or {}).get("status"))
    if result is None:
        _set_failure("no-status", took)
    return result, took


def find_book_id(code, book):
    """One-library search for this catalog book. Returns (fields | None, failed?)."""
    started = time.monotonic()
    with _captured() as printed:
        payload = live_search(query=book["title"], field="title", libraries_raw=code, limit=10)
    meta = (payload or {}).get("meta") or {}
    if meta.get("failed_libraries") or meta.get("unavailable_libraries"):
        errors = " ".join(str(error.get("error") or "") for diagnostic in meta.get("diagnostics") or []
                          for error in diagnostic.get("errors") or [])
        _set_failure(failure_stage(errors + " " + "".join(printed)), time.monotonic() - started)
        return None, True
    items = (payload or {}).get("items") or []
    best, _score, _reasons = seo_books._best_validation_match({"title": book.get("link_title") or book["title"], "author": book.get("author") or ""}, items)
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


_picks = {"books": None, "picks": {}}


def candidates(code, limit, guide_key=None):
    """The guide page's books (web/guide_books.py) that this library holds, in the page's order."""
    books = seo_books.get_seo_books()
    guides = get_library_guides()
    if guide_key is None:
        guide_key = next((guide["key"] for guide in guides if code in guide["codes"]), None)
    if _picks["books"] is not books:
        _picks.update(books=books, picks=guide_books.pick_books(guides, books))
    picks = _picks["picks"].get(guide_key) or []
    picked = [book for book in picks
              if any(lib.get("code") == code for lib in (book.get("snapshot") or {}).get("libraries") or [])]
    return picked[:limit]


def _days_since(value, today):
    try:
        return (today - datetime.strptime(value, "%Y-%m-%d").date()).days
    except Exception:
        return 9999


class Pacer:
    """At least `delay` seconds between the starts of two requests to one library,
    and BACKOFF_SEC after failures in a row until the next success."""

    def __init__(self, delay):
        self.delay = delay
        self.gap = delay
        self.last = 0.0

    def wait(self, deadline=None):
        """Sleep until the next request may start. False if that is past the deadline."""
        gap = self.last + self.gap - time.monotonic()
        if deadline is not None and time.monotonic() + max(gap, 0) > deadline:
            return False
        if gap > 0:
            time.sleep(gap)
        self.last = time.monotonic()
        return True

    def failed(self, in_a_row):
        """Seconds the next request will wait."""
        self.gap = max(self.delay, BACKOFF_SEC[min(in_a_row, len(BACKOFF_SEC)) - 1])
        return self.gap

    def succeeded(self):
        self.gap = self.delay


def check_library(code, books, ids, delay, deadline):
    """Find missing book numbers, then ask each book's status, one request at a time."""
    pacer = Pacer(delay)
    today = _now().date()
    stats = {"searches": 0, "search_failures": 0, "status_requests": 0, "gave_up": False}
    in_a_row = 0
    for book in books:
        known = ids.get(book["slug"])
        # A number recorded for another volume than the page's is looked up again.
        if known and volumes_differ(book.get("link_title") or book["title"], (known.get("fields") or {}).get("title")):
            known = None
        if known and (known.get("fields") or _days_since(known.get("searched_at"), today) < MISSING_RETRY_DAYS):
            continue
        if stats["searches"] >= NEW_SEARCHES_PER_RUN:
            stats["searches_left"] = stats.get("searches_left", 0) + 1  # next morning
            continue
        if time.monotonic() > deadline or not pacer.wait(deadline):
            break
        stats["searches"] += 1
        _take_failure()
        try:
            fields, failed = find_book_id(code, book)
        except Exception as exc:
            fields, failed = None, True
            _set_failure(failure_stage(f"{type(exc).__name__} {exc}"), None)
        if failed:
            stats["search_failures"] += 1
            in_a_row += 1
            give_up = in_a_row >= GIVE_UP_AFTER
            log_failure(code, "search", _take_failure(), in_a_row, None if give_up else pacer.failed(in_a_row))
            if give_up:
                # The site looks down: ask it nothing more for now, statuses included.
                stats["gave_up"] = True
                stats["stopped_at"] = time.monotonic()
                return [], 0, stats
            continue
        in_a_row = 0
        pacer.succeeded()
        ids[book["slug"]] = {"fields": fields, "found_at": today.isoformat()} if fields else {"searched_at": today.isoformat()}

    rows, failures = [], 0
    in_a_row = 0
    for book in books:
        fields = (ids.get(book["slug"]) or {}).get("fields")
        if not fields:
            continue
        if time.monotonic() > deadline or not pacer.wait(deadline):
            break
        stats["status_requests"] += 1
        _take_failure()
        try:
            result, _took = ask_status(fields, fields.get("title") or book["title"])
        except Exception as exc:
            result = None
            _set_failure(failure_stage(f"{type(exc).__name__} {exc}"), None)
        if result is None:
            failures += 1
            in_a_row += 1
            rows.append({"slug": book["slug"], "status": "failed"})
            give_up = in_a_row >= GIVE_UP_AFTER
            log_failure(code, "status", _take_failure(), in_a_row, None if give_up else pacer.failed(in_a_row))
            if give_up:
                stats["gave_up"] = True
                stats["stopped_at"] = time.monotonic()
                break
        else:
            in_a_row = 0
            pacer.succeeded()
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


def _write(path, data, when):
    data["generated_at"] = when.isoformat(timespec="minutes")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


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
    newest_old = max((entry.get("checked_at") or "" for entry in old["libraries"].values()), default="")
    try:
        old_age_h = (started_at - datetime.fromisoformat(newest_old)).total_seconds() / 3600
    except ValueError:
        old_age_h = 9999
    stale = old_age_h >= STALE_REWRITE_HOURS

    def one(target):
        key, code = target
        books = candidates(code, args.per_library, key)
        ids = dict(data["book_ids"].get(code) or {})
        rows, failures, stats = check_library(code, books, ids, args.delay, deadline)
        return key, code, books, ids, rows, failures, stats

    summary = {}

    def record(key, code, books, ids, rows, failures, stats, label=""):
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
        summary[code] = recorded
        print(f"{label}{key:13} {code:16} candidates={len(books):2} searches={stats['searches']:2} "
              f"search_failures={stats['search_failures']:2} status_ok={ok:2} status_failed={failures:2} "
              f"available={sum(1 for r in rows if r.get('status') == 'available'):2} "
              f"{'recorded' if recorded else 'stopped (5 in a row)' if stats.get('gave_up') else 'NOT recorded (kept previous)'}"
              f"{' searches_left=' + str(stats['searches_left']) if stats.get('searches_left') else ''}",
              flush=True)
        # Saved as each library ends, so a run cut short keeps what it did.
        if stale or _comparable(data) != _comparable(old):
            _write(path, data, started_at)
        return stats.get("gave_up")

    stopped = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for future in as_completed([pool.submit(one, target) for target in targets]):
            result = future.result()
            if record(*result):
                stopped.append((*result[:2], result[-1].get("stopped_at") or time.monotonic()))

    # Stopped libraries get one more try once every other library is done, at
    # least RETRY_AFTER_SEC after they stopped, if enough time is left by then.
    retry = []
    for key, code, stopped_at in stopped:
        start = stopped_at + RETRY_AFTER_SEC
        if deadline - start < RETRY_MIN_LEFT_SEC:
            print(f"No time left to retry {code}: {max(0, deadline - start):.0f}s would remain", flush=True)
        else:
            retry.append((key, code, start))

    def again(item):
        key, code, start = item
        wait = start - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        return one((key, code))

    if retry:
        print(f"Retrying once: {', '.join(code for _key, code, _start in retry)}", flush=True)
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for future in as_completed([pool.submit(again, item) for item in retry]):
                record(*future.result(), label="retry ")

    changed = _comparable(data) != _comparable(old)
    if not changed and not stale:
        print("No result changed; file left as is.")
        return 0
    _write(path, data, started_at)
    print(f"Wrote {path} ({sum(1 for recorded in summary.values() if recorded)}/{len(summary)} libraries recorded).")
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
