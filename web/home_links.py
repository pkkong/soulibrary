"""Links at the bottom of the home page (2026-12-17).

The home page gets most of the site's search impressions, but until now it
linked to no district guide and no book page, so Google found those pages
only through the sitemap and left many unindexed. This module picks:

- every library guide: 서울도서관 and 서울시교육청 first, then the 25 districts
  in 가나다 order;
- 12-20 book pages: books people already reach from search (a fixed list of
  slugs in web/data/home_books.json, no numbers), then the books that the most
  district libraries could lend in the daily loan record
  (web/data/guide_availability.json, refreshed every morning and followed by a
  deploy), most-held first on ties. Without a fresh record the most-held books
  fill the list, as on /books.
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


def _pinned_slugs(path: str = DATA_PATH) -> list[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    slugs = data.get("pinned") if isinstance(data, dict) else None
    return [slug for slug in slugs if isinstance(slug, str)] if isinstance(slugs, list) else []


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


def pick_books(books: list[dict], pinned: list[str], counts: dict[str, int], limit: int = BOOK_LIMIT) -> list[dict]:
    listed = [book for book in books if book.get("snapshot") and book.get("slug")]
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


def home_books(limit: int = BOOK_LIMIT) -> list[dict]:
    """[{slug, title}] for the home page's '많이 찾는 전자책'."""
    records = [record for record in (guide_record(guide) for guide in get_library_guides()) if record]
    picked = pick_books(get_seo_books(), _pinned_slugs(), available_counts(records), limit)
    return [{"slug": book["slug"], "title": book["title"]} for book in picked]
