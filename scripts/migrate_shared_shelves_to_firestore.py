"""Copy shared shelves into Firestore, keeping each shelf's slug (so old /shelf/<slug> links work).

Reads from one source:
  --from-postgres            the current table, through DATABASE_URL (or DB_HOST ...)
  --from-csv PATH            a CSV export of the shared_shelves table (e.g. from the Supabase dashboard)
  --from-json PATH           the JSON file store (SHARED_SHELVES_FILE format)

Without --apply nothing is written: it only counts what it would copy.
With --apply each shelf is created once; a slug already in Firestore is left as it is, so the tool
can be run again safely. --apply also reads every copied shelf back and compares it.
Hidden (deleted) shelves are copied with their deleted mark, so they stay hidden.

It never prints shelf titles, descriptions, books or broken values: only counts and the slugs
of shelves it could not read or check.
Firestore project/database/collection follow SHARED_SHELVES_FIRESTORE_* like the app.
"""

import argparse
import csv
import json
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "web"))

import shared_shelf_firestore as store  # noqa: E402

COLUMNS = ("slug", "title", "description", "books", "view_count", "created_at", "updated_at", "deleted_at")


def _when(value):
    """Keep timestamps as real times in Firestore."""
    if not value or hasattr(value, "isoformat"):
        return value or None
    text = str(value).strip().replace("Z", "+00:00")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    if len(text) >= 3 and text[-3] in "+-" and ":" not in text[-6:]:
        text += ":00"  # Postgres CSV writes +00
    return datetime.fromisoformat(text)  # the caller reports only the shelf's slug


def _clean(row):
    shelf = {key: row.get(key) for key in COLUMNS}
    if not shelf["slug"]:
        raise ValueError("no slug")
    books = shelf["books"]
    if isinstance(books, str):
        books = json.loads(books or "[]")
    if not isinstance(books, list):
        raise ValueError("books is not a list")
    shelf["books"] = books
    shelf["view_count"] = int(shelf["view_count"] or 0)
    for key in ("created_at", "updated_at", "deleted_at"):
        shelf[key] = _when(shelf[key])
    return shelf


def read_postgres():
    from db import get_db

    conn = get_db()
    try:
        rows = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM shared_shelves ORDER BY id;").fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def read_csv(path):
    csv.field_size_limit(sys.maxsize)
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    return list(data.values()) if isinstance(data, dict) else list(data)


def _same(source, copied):
    return (copied is not None and copied["slug"] == source["slug"] and copied["title"] == (source["title"] or "공유 서재")
            and copied["books"] == source["books"] and copied["view_count"] == source["view_count"])


def migrate(rows, client, apply=False, out=print):
    shelves, unreadable = [], []
    for row in rows:
        try:
            shelves.append(_clean(row))
        except Exception:
            # Only the address: never the broken value itself.
            unreadable.append(str(row.get("slug") or "(no slug)")[:40])
    slugs = [shelf["slug"] for shelf in shelves]
    if len(set(slugs)) != len(slugs):
        raise SystemExit("the source has the same slug twice; nothing copied")
    hidden = sum(1 for shelf in shelves if shelf["deleted_at"])
    out(f"source: {len(rows)} rows, {len(shelves)} readable ({hidden} hidden), {len(unreadable)} unreadable")
    if unreadable:
        out("unreadable: " + ", ".join(unreadable))
    collection = client.collection(store.collection_name())
    existing = {shelf["slug"] for shelf in shelves if getattr(collection.document(shelf["slug"]).get(), "exists", False)}
    out(f"already in Firestore: {len(existing)}; to copy: {len(shelves) - len(existing)}")
    if not apply:
        out("dry run: nothing written (add --apply to copy)")
        return {"copied": 0, "skipped": len(existing), "mismatched": [], "unreadable": unreadable}

    copied, mismatched = 0, []
    for shelf in shelves:
        if shelf["slug"] in existing:
            continue
        collection.document(shelf["slug"]).create(store.to_document(shelf))
        copied += 1
    for shelf in shelves:
        if shelf["deleted_at"]:
            stays_hidden = store.get_shelf(shelf["slug"], client=client) is None
            if not stays_hidden:
                mismatched.append(shelf["slug"])
        elif shelf["slug"] not in existing and not _same(shelf, store.get_shelf(shelf["slug"], client=client)):
            mismatched.append(shelf["slug"])
    out(f"copied: {copied}; checked back: {len(shelves) - len(existing)}; mismatched: {len(mismatched)}")
    if mismatched:
        out("mismatched slugs: " + ", ".join(mismatched))
    return {"copied": copied, "skipped": len(existing), "mismatched": mismatched, "unreadable": unreadable}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-postgres", action="store_true")
    source.add_argument("--from-csv")
    source.add_argument("--from-json")
    parser.add_argument("--apply", action="store_true", help="write to Firestore (default: count only)")
    args = parser.parse_args(argv)
    if args.from_postgres:
        rows = read_postgres()
    elif args.from_csv:
        rows = read_csv(args.from_csv)
    else:
        rows = read_json(args.from_json)
    result = migrate(rows, store.get_client(), apply=args.apply)
    return 1 if result["mismatched"] or result["unreadable"] else 0


if __name__ == "__main__":
    sys.exit(main())
