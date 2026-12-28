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
STORY_DIR = ROOT_DIR / "content" / "books"
# A check where more libraries than this failed or answered only in part says too little:
# the book keeps the record it had and is checked again on a later run.
MAX_UNANSWERED = 5
FIRST_BOOKS, WHOLE_ANSWER = 20, 100
# The run stops without saving when the list falls this much (12-27: 중랑 755 -> 61 books).
MAX_BOOKS_LOST = 10
MAX_BOOKS_LOST_SHARE = 0.01
MAX_LIBRARY_LOSS_SHARE = 0.10
LIBRARY_LOSS_FROM = 50  # only libraries holding at least this many books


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


def _unanswered(payload):
    """Libraries that failed or answered with only part of their list: their silence is not 'not held'."""
    meta = (payload or {}).get("meta") or {}
    return {code for code in [*(meta.get("failed_libraries") or []), *(meta.get("incomplete_libraries") or [])] if code}


def _check(candidate, known=None):
    """known: this title's present record. When only numbered volumes are held, the volume it
    already names is checked again, so the page keeps its address; a new title gets no page.
    Returns the record or the rejection, and the libraries that did not fully answer.
    The first 20 books are judged as before; a short title missing there ('사슴', '연수') is
    looked for in the rest of the same answer (up to 100 books, no new request), and a miss
    in an answer cut even there says "cut" in its rejection: not proof the book is gone.
    Books in another language are judged only when no Korean edition passes."""
    payload = live_search(
        query=candidate["title"],
        field="title",
        providers_raw="",
        libraries_raw="",
        limit=WHOLE_ANSWER,
        offset=0,
    )
    items = (payload or {}).get("items") or []
    pinned = seo_books.link_title(candidate["title"], known)
    # A Korean edition first; an English or German one only when no Korean one passes (12-29).
    titles = [(item or {}).get("title") for item in items]
    named = [item for item, title in zip(items, titles) if not seo_books.foreign_edition(title)]
    korean = [item for item, title in zip(items, titles)
              if not seo_books.foreign_edition(title) and not seo_books.maybe_foreign(title)]
    pools = []
    for pool in (korean, named, items):  # each wider than the last
        if not pools or len(pool) > len(pools[-1]):
            pools.append(pool)
    for pool in pools:
        for shown in (pool[:FIRST_BOOKS], pool):
            record, rejection = _judge(candidate, candidate["title"], shown)
            if not record and pinned != candidate["title"]:
                record, rejection = _judge(candidate, pinned, shown)
            if record or len(pool) <= FIRST_BOOKS:
                break
        if record:
            break
    if not record and int((payload or {}).get("total") or len(items)) > len(items):
        rejection = {**rejection, "cut": True}
    return record, rejection, _unanswered(payload)


def _provider_count_key(provider):
    provider = str(provider or "")
    return "kyobo" if "교보" in provider else "yes24" if "YES24" in provider.upper() else "other"


def _carry_over(record, known, unanswered):
    """Libraries that held the book before and did not answer this time still hold it."""
    have = {(lib["code"], lib["service_type"]) for lib in record["libraries"]}
    carried = [lib for lib in (known or {}).get("libraries") or []
               if isinstance(lib, dict) and lib.get("code") in unanswered
               and (lib.get("code"), lib.get("service_type") or "Owned") not in have]
    if not carried:
        return record
    record = {**record, "libraries": sorted(
        [*record["libraries"], *carried], key=lambda lib: (lib.get("service_type") != "Owned", lib.get("short") or lib["code"])),
        "counts": dict(record["counts"])}
    record["library_count"] = len({seo_books.library_guide_key(lib["code"]) for lib in record["libraries"]} - {""})
    for lib in carried:
        record["counts"][_provider_count_key(lib.get("provider"))] += 1
    record["carried_libraries"] = sorted({lib["code"] for lib in carried})
    return record


def _settle(known, record, rejection, unanswered, has_story, today):
    """What this check does to the list: ("book", record) to save it, ("keep", record) to keep
    the known one (a mark of a miss on it at most), ("drop", rejection) to take it out,
    ("reject", rejection) to record a new title as not held, or ("skip", None) to leave all as it is."""
    if len(unanswered) > MAX_UNANSWERED:
        return "skip", None
    if record:
        return "book", _carry_over(record, known, unanswered)
    if not known:
        # 'Few libraries' or 'nothing found' may only be the libraries that did not answer.
        if rejection.get("cut") or (unanswered and rejection.get("reason") in ("few_libraries", "no_result")):
            return "skip", None
        return "reject", rejection
    if rejection.get("cut") or unanswered & {lib.get("code") for lib in known.get("libraries") or [] if isinstance(lib, dict)}:
        return "keep", known
    missed_before = known.get("missed_at") and known.get("missed_at") != today
    if has_story or not missed_before:
        # One miss never takes a book out; a book with a write-up is only taken out by hand.
        return "keep", {**known, "missed": int(known.get("missed") or 0) + (0 if known.get("missed_at") == today else 1),
                        "missed_at": today, "missed_reason": rejection.get("reason") or ""}
    return "drop", rejection


def _story_keys(catalog_path, books):
    """Books with a write-up (content/books/<slug>.md), their pages named from this catalog."""
    slugs = {path.stem for path in STORY_DIR.glob("*.md") if not path.name.startswith("_")}
    previous = os.environ.get("SEO_BOOKS_CATALOG_PATH")
    os.environ["SEO_BOOKS_CATALOG_PATH"] = str(catalog_path)
    try:
        pages = {book["slug"]: seo_books._book_key(book) for book in seo_books.get_seo_books()}
    finally:
        if previous is None:
            os.environ.pop("SEO_BOOKS_CATALOG_PATH", None)
        else:
            os.environ["SEO_BOOKS_CATALOG_PATH"] = previous
    return {pages[slug] for slug in slugs if slug in pages} & set(books)


def _library_totals(books):
    totals = {}
    for book in books:
        for code in {lib.get("code") for lib in book.get("libraries") or [] if isinstance(lib, dict)} - {None, ""}:
            totals[code] = totals.get(code, 0) + 1
    return totals


def _sharp_falls(before, after, story_keys=()):
    """Reasons to stop instead of saving: the list or a library's share of it fell sharply,
    or a book with a write-up is gone."""
    problems = []
    lost = len(before) - len(after)
    if lost > max(MAX_BOOKS_LOST, int(len(before) * MAX_BOOKS_LOST_SHARE)):
        problems.append(f"books {len(before)} -> {len(after)}")
    old, new = _library_totals(before), _library_totals(after)
    for code, count in sorted(old.items()):
        if count >= LIBRARY_LOSS_FROM and new.get(code, 0) < count * (1 - MAX_LIBRARY_LOSS_SHARE):
            problems.append(f"library {code} {count} -> {new.get(code, 0)}")
    after_keys = {seo_books._book_key(book) for book in after}
    for key in sorted(set(story_keys) - after_keys):
        problems.append(f"book with a write-up gone: {key}")
    return problems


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


class SharpFall(SystemExit):
    pass


def _write(path, catalog, before=None, story_keys=()):
    if before is not None:
        problems = _sharp_falls(before, catalog["books"], story_keys)
        if problems:
            for problem in problems:
                print(f"stop: {problem}", flush=True)
            raise SharpFall("The catalog fell sharply; nothing saved.")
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
    before = list(catalog["books"])
    story_keys = _story_keys(args.catalog, books)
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
    tally = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(_check, candidate, books.get(seo_books._book_key(candidate))): candidate for candidate in todo}
        for future in as_completed(futures):
            candidate = futures[future]
            key = seo_books._book_key(candidate)
            try:
                record, rejection, unanswered = future.result()
            except Exception as exc:  # network hiccup: retry on a later run
                print(f"error {candidate['title']}: {exc}", flush=True)
                continue
            action, value = _settle(books.get(key), record, rejection, unanswered, key in story_keys, _today())
            tally[action] = tally.get(action, 0) + 1
            if action == "book":
                books[key] = value
                rejected.pop(key, None)
            elif action == "keep":
                books[key] = value
                if value.get("missed_at") == _today():
                    print(f"missed once {candidate['title']}: {value.get('missed_reason')}"
                          + (" (has a write-up; kept)" if key in story_keys else ""), flush=True)
            elif action in ("drop", "reject"):
                if action == "drop":
                    print(f"dropped {candidate['title']}: missed twice ({value.get('reason')})", flush=True)
                books.pop(key, None)
                rejected[key] = {
                    "title": candidate["title"],
                    "author": candidate.get("author") or "",
                    "checked_at": _today(),
                    **value,
                }
            done += 1
            if done % 100 == 0:
                catalog["books"] = list(books.values())
                catalog["rejected"] = list(rejected.values())
                _write(Path(args.catalog), catalog, before, story_keys)
                print(f"progress {done}/{len(todo)} published={len(books)}", flush=True)
            if time.time() - started > args.time_budget:
                print("time budget reached; saving and stopping", flush=True)
                for pending in futures:
                    pending.cancel()
                break

    catalog["books"] = list(books.values())
    catalog["rejected"] = list(rejected.values())
    _write(Path(args.catalog), catalog, before, story_keys)
    print(json.dumps({"checked": done, "published": len(books), "rejected": len(rejected), **tally}, ensure_ascii=False))


if __name__ == "__main__":
    main()
