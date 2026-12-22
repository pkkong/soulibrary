"""Shared shelves kept in Firestore (SHARED_SHELVES_STORAGE=firestore).

One document per shelf in the collection `shared_shelves`, with the shelf's slug as the
document id, so a moved shelf opens at the same /shelf/<slug> address. Books are kept as a
JSON string, exactly as the Postgres table keeps them, so any book shape fits.

On Cloud Run the client signs in as the service's own account (no password or key).
The library is imported only when this storage is chosen.
"""

import hashlib
import json
import os
from datetime import datetime, timezone

COLLECTION_ENV = "SHARED_SHELVES_FIRESTORE_COLLECTION"
DATABASE_ENV = "SHARED_SHELVES_FIRESTORE_DATABASE"
PROJECT_ENV = "SHARED_SHELVES_FIRESTORE_PROJECT"
DEFAULT_COLLECTION = "shared_shelves"
USAGE_COLLECTION = "shared_shelf_usage"  # one small counter per quota day, no visitor data


class WriteBudgetExceeded(RuntimeError):
    """Today's write budget is used up."""

_CLIENT = None


def _firestore_module():
    from google.cloud import firestore  # noqa: WPS433 (optional dependency)

    return firestore


def collection_name():
    return (os.environ.get(COLLECTION_ENV) or DEFAULT_COLLECTION).strip() or DEFAULT_COLLECTION


def get_client():
    """One client per process. Project and database default to the service's own."""
    global _CLIENT
    if _CLIENT is None:
        firestore = _firestore_module()
        kwargs = {}
        project = (os.environ.get(PROJECT_ENV) or "").strip()
        database = (os.environ.get(DATABASE_ENV) or "").strip()
        if project:
            kwargs["project"] = project
        if database:
            kwargs["database"] = database
        _CLIENT = firestore.Client(**kwargs)
    return _CLIENT


def set_client(client):
    """Use this client instead (tests, the migration tool)."""
    global _CLIENT
    _CLIENT = client


def _timestamp(value):
    if not value:
        return ""
    if hasattr(value, "isoformat"):
        if getattr(value, "tzinfo", None) is not None:
            value = value.astimezone(timezone.utc)
        return value.replace(microsecond=0, tzinfo=None).isoformat() + "Z"
    return str(value)


def content_hash(title, description, books):
    """Same title, description and books (in order) -> same hash."""
    if isinstance(books, str):
        books = json.loads(books or "[]")
    basis = json.dumps([title or "공유 서재", description or "", books], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def to_document(shelf):
    """A shelf (as the Postgres or JSON stores give it) -> the stored Firestore fields."""
    books = shelf.get("books") or []
    if isinstance(books, str):
        books_json = books
    else:
        books_json = json.dumps(books, ensure_ascii=False)
    return {
        "slug": shelf["slug"],
        "title": shelf.get("title") or "공유 서재",
        "description": shelf.get("description") or "",
        "books_json": books_json,
        "content_hash": content_hash(shelf.get("title"), shelf.get("description"), books_json),
        "view_count": int(shelf.get("view_count") or 0),
        "created_at": shelf.get("created_at"),
        "updated_at": shelf.get("updated_at"),
        "deleted_at": shelf.get("deleted_at"),
    }


def from_document(data):
    if not data or data.get("deleted_at"):
        return None
    try:
        books = json.loads(data.get("books_json") or "[]")
    except Exception:
        books = []
    return {
        "slug": data.get("slug") or "",
        "title": data.get("title") or "공유 서재",
        "description": data.get("description") or "",
        "books": books if isinstance(books, list) else [],
        "view_count": int(data.get("view_count") or 0),
        "created_at": _timestamp(data.get("created_at")),
        "updated_at": _timestamp(data.get("updated_at")),
    }


def increment(amount):
    """A server-side add, so two views at once are both counted."""
    return _firestore_module().Increment(amount)


def _is_already_exists(exc):
    return type(exc).__name__ in {"AlreadyExists", "Conflict"}


def _equals(collection, field, value):
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
    except ImportError:  # the library is not installed (in-memory tests)
        return collection.where(field, "==", value)
    return collection.where(filter=FieldFilter(field, "==", value))


def find_same(title, description, books, client=None):
    """A shelf already shared with exactly this content, read only."""
    client = client or get_client()
    digest = content_hash(title, description, books)
    query = _equals(client.collection(collection_name()), "content_hash", digest).limit(5)
    for snapshot in query.stream():
        shelf = from_document(snapshot.to_dict())
        if shelf is not None:
            return shelf
    return None


def create_shelf(title, description, books, make_slug, client=None, take_write=None):
    """Reuse the address of an identical shelf; otherwise add a new one.

    Nothing already stored is ever changed here. take_write() says whether today's
    write budget allows one more write.
    """
    client = client or get_client()
    same = find_same(title, description, books, client=client)
    if same is not None:
        return same
    if take_write is not None and not take_write():
        raise WriteBudgetExceeded("daily shared shelf write budget used up")
    collection = client.collection(collection_name())
    now = datetime.now(timezone.utc)
    for _ in range(5):
        slug = make_slug()
        data = to_document({"slug": slug, "title": title, "description": description, "books": books,
                            "view_count": 0, "created_at": now, "updated_at": now, "deleted_at": None})
        try:
            collection.document(slug).create(data)  # fails if the slug is taken
        except Exception as exc:
            if _is_already_exists(exc):
                continue
            raise
        return from_document(data)
    raise RuntimeError("shared shelf slug generation failed")


def reserve_writes(day, block, limit, client=None):
    """Take `block` writes from the day's budget. False once it is full."""
    client = client or get_client()
    ref = client.collection(USAGE_COLLECTION).document(day)
    snapshot = ref.get()
    used = int((snapshot.to_dict() or {}).get("reserved") or 0) if getattr(snapshot, "exists", False) else 0
    if used + block > limit:
        return False
    ref.set({"reserved": increment(block)}, merge=True)
    return True


def get_shelf(slug, increment_view=False, client=None, take_write=None):
    client = client or get_client()
    ref = client.collection(collection_name()).document(slug)
    snapshot = ref.get()
    if not getattr(snapshot, "exists", False):
        return None
    shelf = from_document(snapshot.to_dict())
    if shelf is None:
        return None
    if increment_view and (take_write is None or take_write()):
        # Count this view. If that fails, the shelf is still shown.
        try:
            ref.update({"view_count": increment(1)})
            shelf["view_count"] += 1
        except Exception as exc:
            print(f"[shelf warning] view count not saved: {type(exc).__name__}")
    return shelf
