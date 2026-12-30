"""Which catalog books each district guide page (/libraries/<key>) lists.

Every guide used to list the books most libraries hold, so the 27 guides
showed almost the same books. Now the guides take turns: in each round every
guide takes its next most-held book that it holds and that fewer than
MOST_GUIDES_PER_BOOK guides have taken, so a book appears on at most two guide
pages and each page still starts with its best-known books.

- Only books the guide's own libraries hold (the stored catalog snapshot) are
  ever picked: a book the library does not have never appears.
- Books the district's own (owned) collection holds come before books only its
  subscription collection holds: the morning loan check can only ask the
  owned collection.
- Books held by fewer than KNOWN_FLOOR libraries are left for last, so pages
  are not filled with little-known books. A guide that runs out of books under
  these rules takes its remaining books in the old order (most-held first), so
  no page shows fewer books than before.
- The result depends only on the catalog and the guide list, so it is the same
  on every visit and changes only when the weekly catalog does.

scripts/build_guide_availability.py checks the loan status of the same books
each morning, so the page and its morning record agree.
"""

from __future__ import annotations

import threading
from collections import Counter

from config import LIBRARIES

PICK_LIMIT = 40  # books per guide: the morning record checks this many
PAGE_BOOKS = 24  # the page shows this many (the first rounds' picks)
MOST_GUIDES_PER_BOOK = 2
KNOWN_FLOOR = 15  # libraries holding a book; below this a book is only used to fill up

_lock = threading.Lock()
_cache = {"signature": None, "picks": {}}


def holding_count(book) -> int:
    snapshot = (book or {}).get("snapshot") or {}
    return int(snapshot.get("holding_count") or snapshot.get("library_count") or 0)


def guide_holdings(guide, books) -> list:
    """Catalog books with a cover that one of the guide's libraries holds, most-held first."""
    codes = set(guide.get("codes") or [])
    held = []
    for index, book in enumerate(books):
        snapshot = book.get("snapshot") or {}
        if not snapshot.get("image_url"):
            continue
        if any(lib.get("code") in codes for lib in snapshot.get("libraries") or []):
            held.append((index, book))
    held.sort(key=lambda item: (-holding_count(item[1]), item[0]))
    return [book for _index, book in held]


def owned_code(guide):
    """The guide's first owned collection (the one the morning loan check asks), or None."""
    return next((code for code in guide.get("codes") or []
                 if (LIBRARIES.get(code) or {}).get("service_type") != "Subscription"), None)


def pick_books(guides, books, limit=PICK_LIMIT) -> dict:
    """{guide key: [book, ...]} up to `limit` books each.

    The first PAGE_BOOKS (picked in the first rounds) come first, most-held first,
    then the rest, most-held first."""
    keys = [guide["key"] for guide in guides]
    held = {guide["key"]: guide_holdings(guide, books) for guide in guides}
    owned = {guide["key"]: owned_code(guide) for guide in guides}
    held_codes = {book["slug"]: {lib.get("code") for lib in (book.get("snapshot") or {}).get("libraries") or []}
                  for book in books}
    picks = {key: [] for key in keys}
    taken = {key: set() for key in keys}
    used = Counter()
    for round_no in range(limit):
        # The guide that goes first moves one place each round, so no guide always wins.
        start = round_no % len(keys) if keys else 0
        for key in keys[start:] + keys[:start]:
            own = owned.get(key)
            choice = fair = spare = None
            for book in held[key]:
                slug = book["slug"]
                if slug in taken[key]:
                    continue
                spare = spare or book
                if used[slug] < MOST_GUIDES_PER_BOOK and holding_count(book) >= KNOWN_FLOOR:
                    fair = fair or book
                    if not own or own in held_codes[slug]:
                        choice = book
                        break
            choice = choice or fair or spare
            if choice is None:
                continue
            picks[key].append(choice)
            taken[key].add(choice["slug"])
            used[choice["slug"]] += 1
    order = {}
    for key, chosen in picks.items():
        rank = {book["slug"]: index for index, book in enumerate(held[key])}
        by_rank = lambda book: rank[book["slug"]]
        order[key] = sorted(chosen[:PAGE_BOOKS], key=by_rank) + sorted(chosen[PAGE_BOOKS:], key=by_rank)
    return order


def guide_picks(guides, books, signature) -> dict:
    """pick_books for the current catalog, worked out once per catalog."""
    with _lock:
        if _cache["signature"] == signature:
            return _cache["picks"]
    picks = pick_books(guides, books)
    with _lock:
        _cache.update(signature=signature, picks=picks)
    return picks
