"""Links at the bottom of the home page (2026-12-17).

The home page gets most of the site's search impressions, but until now it
linked to no district guide and no book page, so Google found those pages
only through the sitemap and left many unindexed. This module picks:

- every library guide: 서울도서관 and 서울시교육청 first, then the 25 districts
  in 가나다 order;
- 12-20 book pages: pinned slugs from web/data/home_books.json first (none
  for now), then the books that the most district libraries could lend in the
  daily loan record (web/data/guide_availability.json, refreshed every morning
  and followed by a deploy), most-held first on ties. Without a fresh record the
  most-held books fill the list, as on /books.

Books Google already shows ("in_google" in the same file, from Search Console)
are left out: the home link is there to get the other pages found and indexed,
and the daily record turns the list over as loans change. The growth team
refreshes "in_google" from Search Console.
"""

from __future__ import annotations

import json
import os

from guide_availability import guide_record
from library_guides import get_library_guides
from seo_books import get_seo_books

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "home_books.json")
FIRST_GUIDES = ("seoul", "sen")
BOOK_LIMIT = 16


def home_guides() -> list[dict]:
    """[{key, label}] for all guides: 서울도서관, 서울시교육청, then districts 가나다순."""
    guides = get_library_guides()
    first = [guide for key in FIRST_GUIDES for guide in guides if guide["key"] == key]
    rest = sorted((guide for guide in guides if guide["key"] not in FIRST_GUIDES), key=lambda guide: guide["area"])
    return [{"key": guide["key"], "label": guide["area"]} for guide in first + rest]


def _slug_list(key: str, path: str = DATA_PATH) -> list[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    slugs = data.get(key) if isinstance(data, dict) else None
    return [slug for slug in slugs if isinstance(slug, str)] if isinstance(slugs, list) else []


def _pinned_slugs(path: str = DATA_PATH) -> list[str]:
    return _slug_list("pinned", path)


def _in_google_slugs(path: str = DATA_PATH) -> list[str]:
    return _slug_list("in_google", path)


def _holding(book: dict) -> int:
    snapshot = book.get("snapshot") or {}
    return int(snapshot.get("holding_count") or snapshot.get("library_count") or 0)


def available_counts(records: list[dict]) -> dict[str, int]:
    """How many libraries' fresh daily records say each book could be borrowed."""
    counts: dict[str, int] = {}
    for record in records:
        for slug, status in record["status"].items():
            if status == "available":
                counts[slug] = counts.get(slug, 0) + 1
    return counts


def pick_books(
    books: list[dict],
    pinned: list[str],
    counts: dict[str, int],
    limit: int = BOOK_LIMIT,
    skip: frozenset[str] | set[str] = frozenset(),
) -> list[dict]:
    listed = [book for book in books if book.get("snapshot") and book.get("slug") and book["slug"] not in skip]
    by_slug = {book["slug"]: book for book in listed}
    picked, seen = [], set()
    for slug in pinned:
        if slug in by_slug and slug not in seen and len(picked) < limit // 2:
            picked.append(by_slug[slug])
            seen.add(slug)
    ranked = sorted(listed, key=lambda book: (-counts.get(book["slug"], 0), -_holding(book)))
    for book in ranked:
        if len(picked) >= limit:
            break
        if book["slug"] not in seen:
            picked.append(book)
            seen.add(book["slug"])
    return picked


def daily_books(limit: int = BOOK_LIMIT) -> tuple[list[dict], bool]:
    """([{slug, title}], fresh): the book list, and whether a fresh daily loan record ordered it.

    Not fresh means every record is older than 48 hours (or missing) and the list fell back to
    the most-held books, so the page must not call it today's list.
    """
    records = [record for record in (guide_record(guide) for guide in get_library_guides()) if record]
    counts = available_counts(records)
    picked = pick_books(get_seo_books(), _pinned_slugs(), counts, limit, skip=set(_in_google_slugs()))
    return [{"slug": book["slug"], "title": book["title"]} for book in picked], bool(counts)


def home_books(limit: int = BOOK_LIMIT) -> list[dict]:
    """[{slug, title}]: the daily book list (shown on /libraries since design phase 2)."""
    return daily_books(limit)[0]
