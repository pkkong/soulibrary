"""The day each book page's content last changed, for the sitemap's lastmod.

The catalog refresh re-checks every book's holdings and stamps checked_at even
when nothing a reader sees has changed, so lastmod used to move for every book
page on every refresh. Google then stops trusting lastmod.

A book page counts as changed when something a reader sees on it changes:
title, author, publisher, edition mark, how many libraries hold it, or
which districts hold it in which kind of collection from which app. The day
the holdings were checked ("12월 28일 확인") does not count by itself, nor does
the cover's address: refreshes switch it between libraries' copies of the same
cover.
Write-ups (content/books/<slug>.md) carry their own "updated" day; the sitemap
takes the later of the two.

web/data/book_page_changes.json keeps, per book, a short mark of that content
and the day it last changed. scripts/update_book_page_changes.py updates it
after each catalog refresh (.github/workflows/seo-book-catalog.yml). A book whose
mark no longer matches (the catalog was edited by hand since) is dated by the
catalog's own date until the next refresh records it.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading

from seo_books import foreign_edition, library_guide_key

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "book_page_changes.json")
VERSION = 1

_lock = threading.Lock()
_cache = {"key": None, "data": {}}


def page_mark(book) -> str:
    """A short fingerprint of what the book page shows from the catalog."""
    snapshot = book.get("snapshot") or {}
    places = sorted({
        (library_guide_key(lib.get("code")), lib.get("service_type") or "", lib.get("provider") or "")
        for lib in snapshot.get("libraries") or []
        if isinstance(lib, dict) and lib.get("code")
    })
    seen = {
        "title": book.get("title") or "",
        "link_title": book.get("link_title") or "",
        "author": book.get("author") or "",
        "publisher": book.get("publisher") or "",
        "edition": foreign_edition(snapshot.get("matched_title")),
        "count": int(snapshot.get("holding_count") or snapshot.get("library_count") or 0),
        "places": places,
    }
    text = json.dumps(seen, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load(path: str = DATA_PATH) -> dict:
    """{slug: {"mark", "day"}}; {} when the file is missing or unreadable."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return {}
    with _lock:
        if _cache["key"] == key:
            return _cache["data"]
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
        books = raw.get("books") if isinstance(raw, dict) and raw.get("version") == VERSION else None
        data = {slug: row for slug, row in (books or {}).items()
                if isinstance(row, dict) and row.get("mark") and row.get("day")}
    except (OSError, ValueError, AttributeError):
        data = {}
    with _lock:
        _cache.update(key=key, data=data)
    return data


def changed_day(book, fallback: str, records: dict | None = None) -> str:
    """The recorded day if the page still shows what was recorded, else `fallback`."""
    records = load() if records is None else records
    row = records.get(book.get("slug"))
    if row and row["mark"] == page_mark(book):
        return row["day"]
    return fallback


def updated(records: dict, books, today: str) -> dict:
    """The records after a catalog refresh: a book whose mark changed, or a new book, gets
    `today`; books no longer in the catalog are dropped."""
    out = {}
    for book in books:
        slug = book.get("slug")
        if not slug or slug in out:
            continue
        mark = page_mark(book)
        row = records.get(slug)
        out[slug] = row if row and row.get("mark") == mark else {"mark": mark, "day": today}
    return out


def dump(records: dict) -> str:
    """The data file: one book per line, so a refresh's diff shows which pages changed."""
    lines = [f'  {json.dumps(slug, ensure_ascii=False)}: {{"day": "{row["day"]}", "mark": "{row["mark"]}"}}'
             for slug, row in sorted(records.items())]
    return '{"version": %d, "books": {\n%s\n}}\n' % (VERSION, ",\n".join(lines))
