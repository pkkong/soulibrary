"""Build the verified SEO book catalog that powers /books/<slug> pages.

Reads candidate titles (web/data/seo_book_candidates.tsv, "title<TAB>author"),
checks each one against Soulib live search, and keeps only books that are
really held by Seoul public e-libraries. The result is a snapshot
(web/data/seo_books_catalog.json) with holding libraries and a cover, so book
pages can render real content on the server instead of an empty shell.

Needs outbound network access, so it runs in GitHub Actions
(.github/workflows/seo-book-catalog.yml), not in local sandboxes.
"""

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT_DIR / "web"
sys.path.insert(0, str(WEB_DIR))

os.environ.setdefault("LIVE_SEARCH_TOTAL_TIMEOUT", "12")
os.environ.setdefault("LIVE_SEARCH_LIBRARY_TIMEOUT", "5")

from live_search.service import live_search  # noqa: E402
import seo_books  # noqa: E402

KST = timezone(timedelta(hours=9))
CANDIDATES_PATH = WEB_DIR / "data" / "seo_book_candidates.tsv"
CATALOG_PATH = WEB_DIR / "data" / "seo_books_catalog.json"
MIN_SCORE = 70
# Candidates carry no publisher, so "similar title + matching author" tops out in the 60s.
RELAXED_MIN_SCORE = 60
MIN_LIBRARIES = 2
RULE_VERSION = 2


def _today():
    return datetime.now(KST).strftime("%Y-%m-%d")


def _read_candidates(path):
    rows = []
    seen = set()
    for title, author, _publisher in seo_books._SEO_BOOK_ROWS:
        key = seo_books._book_key({"title": title, "author": author})
        if key not in seen:
            seen.add(key)
            rows.append({"title": title, "author": author})
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            title = parts[0].strip()
            author = parts[1].strip() if len(parts) > 1 else ""
            key = seo_books._book_key({"title": title, "author": author})
            if title and key not in seen:
                seen.add(key)
                rows.append({"title": title, "author": author})
    return rows


def _read_catalog(path):
    if not path.exists():
        return {"version": 1, "books": [], "rejected": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "books": [], "rejected": []}
    data.setdefault("books", [])
    data.setdefault("rejected", [])
    return data


def _snapshot_libraries(item):
    libraries = []
    seen = set()
    for lib in item.get("libraries") or []:
        if not isinstance(lib, dict):
            continue
        code = (lib.get("code") or "").strip()
        service_type = lib.get("service_type") or "Owned"
        key = (code, service_type)
        if not code or key in seen:
            continue
        seen.add(key)
        libraries.append(
            {
                "code": code,
                "short": lib.get("short") or "",
                "service_type": service_type,
                "provider": lib.get("provider") or lib.get("platform_code") or "",
            }
        )
    libraries.sort(key=lambda lib: (lib["service_type"] != "Owned", lib["short"] or lib["code"]))
    return libraries


def _check(candidate, known=None):
    """known: this title's present record. When only numbered volumes are held, the volume it
    already names is checked again, so the page keeps its address; a new title gets no page."""
    payload = live_search(
        query=candidate["title"],
        field="title",
        providers_raw="",
        libraries_raw="",
        limit=20,
        offset=0,
    )
    items = (payload or {}).get("items") or []
    record, rejection = _judge(candidate, candidate["title"], items)
    pinned = seo_books.link_title(candidate["title"], known)
    if not record and pinned != candidate["title"]:
        record, rejection = _judge(candidate, pinned, items)
    return record, rejection


def _judge(candidate, title, items):
    best, score, reasons = seo_books._best_validation_match({**candidate, "title": title}, items)
    if not best:
        return None, {"score": -1, "reason": "no_result"}
    libraries = _snapshot_libraries(best)
    district_count = len({seo_books.library_guide_key(lib["code"]) for lib in libraries} - {""})
    author_ok = any(reason in reasons for reason in ("저자 일치", "저자 유사"))
    title_ok = any(reason in reasons for reason in ("제목 일치", "제목 유사"))
    passes = score >= MIN_SCORE or (score >= RELAXED_MIN_SCORE and author_ok and title_ok)
    if not passes or district_count < MIN_LIBRARIES:
        return None, {"score": score, "reason": "few_libraries" if passes else "low_score", "rule": RULE_VERSION}
    counts = best.get("counts") or {}
    record = {
        "title": candidate["title"],
        "author": candidate.get("author") or seo_books.clean_author(best.get("author")),
        "publisher": (best.get("publisher") or "").strip()[:80],
        "matched_title": (best.get("title") or "").strip()[:160],
        "image_url": best.get("image_url") or "",
        "library_count": district_count,
        "counts": {
            "kyobo": int(counts.get("kyobo") or 0),
            "yes24": int(counts.get("yes24") or 0),
            "other": int(counts.get("other") or 0),
        },
        "libraries": libraries,
        "score": score,
        "checked_at": _today(),
    }
    return record, None


def _write(path, catalog):
    path.parent.mkdir(parents=True, exist_ok=True)
    catalog["generated_at"] = _today()
    catalog["books"].sort(key=lambda book: (-int(book.get("library_count") or 0), book.get("title") or ""))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", default=str(CANDIDATES_PATH))
    parser.add_argument("--catalog", default=str(CATALOG_PATH))
    parser.add_argument("--max", type=int, default=3000, help="Max titles to check this run.")
    parser.add_argument("--refresh-days", type=int, default=21, help="Re-check books older than this.")
    parser.add_argument("--retry-rejected-days", type=int, default=45)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--time-budget", type=int, default=5 * 3600, help="Seconds before saving and stopping.")
    args = parser.parse_args()

    catalog = _read_catalog(Path(args.catalog))
    candidates = _read_candidates(Path(args.candidates))
    today = datetime.now(KST).date()

    def age_days(value):
        try:
            return (today - datetime.strptime(value, "%Y-%m-%d").date()).days
        except Exception:
            return 9999

    books = {seo_books._book_key(book): book for book in catalog["books"]}
    rejected = {seo_books._book_key(row): row for row in catalog["rejected"]}
    todo = []
    for candidate in candidates:
        key = seo_books._book_key(candidate)
        if key in books and age_days(books[key].get("checked_at")) < args.refresh_days:
            continue
        if (
            key in rejected
            and rejected[key].get("rule") == RULE_VERSION
            and age_days(rejected[key].get("checked_at")) < args.retry_rejected_days
        ):
            continue
        if key in rejected and rejected[key].get("reason") == "no_result" and age_days(rejected[key].get("checked_at")) < args.retry_rejected_days:
            continue
        todo.append(candidate)
    todo = todo[: args.max]
    print(f"candidates={len(candidates)} cached={len(books)} rejected={len(rejected)} todo={len(todo)}", flush=True)

    started = time.time()
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(_check, candidate, books.get(seo_books._book_key(candidate))): candidate for candidate in todo}
        for future in as_completed(futures):
            candidate = futures[future]
            key = seo_books._book_key(candidate)
            try:
                record, rejection = future.result()
            except Exception as exc:  # network hiccup: retry on a later run
                print(f"error {candidate['title']}: {exc}", flush=True)
                continue
            if record:
                books[key] = record
                rejected.pop(key, None)
            else:
                books.pop(key, None)
                rejected[key] = {
                    "title": candidate["title"],
                    "author": candidate.get("author") or "",
                    "checked_at": _today(),
                    **rejection,
                }
            done += 1
            if done % 100 == 0:
                catalog["books"] = list(books.values())
                catalog["rejected"] = list(rejected.values())
                _write(Path(args.catalog), catalog)
                print(f"progress {done}/{len(todo)} published={len(books)}", flush=True)
            if time.time() - started > args.time_budget:
                print("time budget reached; saving and stopping", flush=True)
                for pending in futures:
                    pending.cancel()
                break

    catalog["books"] = list(books.values())
    catalog["rejected"] = list(rejected.values())
    _write(Path(args.catalog), catalog)
    print(json.dumps({"checked": done, "published": len(books), "rejected": len(rejected)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
