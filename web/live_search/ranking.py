"""How closely a book matches the search, used to order books before a library's list is cut
to its limit (서울도서관 22 categories; title and author answers together at 강남·교보·북큐브)."""

import re

from live_search.normalizer import normalize_text

_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
# A set of several books sold as one ('[세트] … 1-7', '(전7권)') goes after the single books.
_BUNDLE = re.compile(r"세트|전\s*\d+\s*권|\d+\s*[-~]\s*\d+\s*권?\s*$")
_AUTHOR_ROLE = re.compile(r"(지음|저|글|옮김|역|그림|엮음|편)$")


def author_names(author: str) -> list:
    return [_AUTHOR_ROLE.sub("", normalize_text(part)) for part in re.split(r"[,;/·]", author or "") if part.strip()]


def match_rank(query: str, field: str, title: str, author: str) -> tuple:
    """Closest books first, so the cut to the limit keeps them. Ties keep the order the site
    sent (category order), so the same search always lists the same books.
      0  the same title (series brackets aside) or, when authors count, the same author
      1  the title starts with the search
      2  the title (or author) holds the whole search
      3  every word is there
      4  the rest; and books that do not match the chosen field at all come last
    A bundle of several books ('해리 포터 (전7권)') is never "the same title" and goes after
    the single books of its rank."""
    wanted = normalize_text(query)
    if not wanted:
        return (4, 0)
    words = [w for w in (normalize_text(word) for word in (query or "").split()) if w]
    bare = normalize_text(_BRACKETS.sub("", title or ""))
    full = normalize_text(title)
    names = author_names(author)
    by_title, by_author = field in ("title", "title_author"), field in ("author", "title_author")
    bundle = 1 if _BUNDLE.search(title or "") else 0
    if (by_title and wanted in (bare, full) and not bundle) or (by_author and wanted in names):
        return (0, bundle)
    if by_title and bare.startswith(wanted):
        return (1, bundle)
    held = (full if by_title else "") + "|" + ("|".join(names) if by_author else "")
    if wanted in held:
        return (2, bundle)
    if words and all(word in held for word in words):
        return (3, bundle)
    return (4, bundle)
