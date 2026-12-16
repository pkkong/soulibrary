"""Guide-page view of the daily loan record (web/data/guide_availability.json).

scripts/build_guide_availability.py checks once a day which popular e-books
each district's own library could lend, and stores the library's book numbers.
Guide pages (/libraries/<key>) show that record: books that could be borrowed
come first and carry a small mark, under a line saying when it was checked.

Only facts from the record are shown. A guide with no record, an unreadable
record, or one older than RECORD_MAX_AGE shows the page as before (no time
line, no marks): numbers are never made up.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "guide_availability.json")
RECORD_MAX_AGE = timedelta(hours=48)
KST = timezone(timedelta(hours=9))
# Fields the page may pass to library_status.js to ask one book's status now
# (its KEEP list). Nothing else from the record reaches the page.
STATUS_FIELDS = ("code", "platform_code", "service_type", "brcd", "ctts_dvsn_code", "ctgr_id",
                 "sntn_auth_code", "goods_id", "content_id", "product_cd", "category_id")

_lock = threading.Lock()
_cache = {"mtime": None, "data": None}


def _load(path: str = DATA_PATH) -> dict:
    """The record file, re-read only when it changes. {} when missing or broken."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    with _lock:
        if _cache["mtime"] == mtime and _cache.get("path") == path:
            return _cache["data"]
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or data.get("version") != 1:
            data = {}
    except (OSError, ValueError):
        data = {}
    with _lock:
        _cache.update(mtime=mtime, data=data, path=path)
    return data


def _parse_time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def time_label(checked: datetime) -> str:
    """'12월 15일 오전 6:40' in Korea time: a date, never '오늘', so a cached copy stays true."""
    local = checked.astimezone(KST)
    hour = local.hour % 12 or 12
    return f"{local.month}월 {local.day}일 {'오전' if local.hour < 12 else '오후'} {hour}:{local.minute:02d}"


def guide_record(guide: dict, now: datetime | None = None, data: dict | None = None) -> dict | None:
    """The guide's fresh daily record, or None (no record, unreadable, or older than 48 hours).

    {"code", "checked_at", "label", "morning", "status": {slug: "available"|...}, "ids": {slug: fields}}
    """
    data = _load() if data is None else data
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    libraries = data.get("libraries")
    if not isinstance(libraries, dict):
        return None
    now = now or datetime.now(timezone.utc)
    for code in guide.get("codes") or []:
        entry = libraries.get(code)
        if not isinstance(entry, dict) or entry.get("guide") != guide.get("key"):
            continue
        checked = _parse_time(entry.get("checked_at"))
        if checked is None or checked > now + timedelta(minutes=5) or now - checked > RECORD_MAX_AGE:
            return None
        books = entry.get("books")
        if not isinstance(books, list):
            return None
        status = {}
        for row in books:
            if isinstance(row, dict) and isinstance(row.get("slug"), str) and row["slug"] not in status:
                status[row["slug"]] = row.get("status")
        if not status:
            return None
        ids = {}
        for slug, known in ((data.get("book_ids") or {}).get(code) or {}).items():
            fields = (known or {}).get("fields") if isinstance(known, dict) else None
            if isinstance(fields, dict) and fields.get("code") == code:
                ids[slug] = {key: str(fields[key]) for key in STATUS_FIELDS if fields.get(key)}
                if fields.get("title"):
                    ids[slug]["title"] = str(fields["title"])
        local_hour = checked.astimezone(KST).hour
        return {
            "code": code,
            "checked_at": checked,
            "label": time_label(checked),
            # The job is scheduled for the morning but GitHub can start it hours late:
            # say "아침" only when the check really ran in the morning.
            "morning": 5 <= local_hour < 12,
            "status": status,
            "order": [slug for slug in status],
            "ids": ids,
        }
    return None


def order_books(record: dict, books_by_slug: dict, fallback: list, limit: int = 24) -> list:
    """Recorded books that could be borrowed first, then the other recorded books,
    both in the record's order (most-held first), then the usual list to fill up."""
    available = [slug for slug in record["order"] if record["status"].get(slug) == "available"]
    others = [slug for slug in record["order"] if record["status"].get(slug) != "available"]
    picked, seen = [], set()
    for slug in available + others:
        book = books_by_slug.get(slug)
        if book and slug not in seen:
            picked.append(book)
            seen.add(slug)
    for book in fallback:
        if book.get("slug") not in seen:
            picked.append(book)
            seen.add(book.get("slug"))
    return picked[:limit]
