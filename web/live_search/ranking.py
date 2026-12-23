"""How closely a book matches the search, used to order books before a library's list is cut
to its limit (서울도서관 22 categories; title and author answers together at 강남·교보·북큐브)."""

import re

from live_search.normalizer import normalize_text

_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
# A set of several books sold as one ('[세트] … 1-7', '(전7권)') goes after the single books.
_BUNDLE = re.compile(r"세트|전\s*\d+\s*권|\d+\s*[-~]\s*\d+\s*권?\s*$")
_AUTHOR_ROLE = re.compile(r"(지음|저|글|옮김|역|그림|엮음|편)$")
_ROLE_WORDS = frozenset({"지음", "저", "글", "옮김", "역", "그림", "엮음", "편", "지은이", "옮긴이", "외", "공저", "편저", "사진"})


def author_names(author: str) -> list:
    return [_AUTHOR_ROLE.sub("", normalize_text(part)) for part in re.split(r"[,;/·]", author or "") if part.strip()]


def exact_title(query: str, title: str) -> bool:
    """The same title, series brackets aside; a bundle of several books never is."""
    wanted = normalize_text(query)
    return bool(wanted) and not _BUNDLE.search(title or "") and wanted in (
        normalize_text(_BRACKETS.sub("", title or "")), normalize_text(title))


def exact_author(query: str, author: str) -> bool:
    wanted = normalize_text(query)
    return bool(wanted) and wanted in author_names(author)


def author_matches(query: str, author: str) -> bool:
    """The searched words are one author's whole name, or one whole part of it (성 or 이름):
    '무라카미 하루키', '하루키', '베르베르'. Not a piece of a word: '토지' is not 한국토지주택공사."""
    wanted = normalize_text(query)
    if not wanted:
        return False
    for name in re.split(r"[,;/·]", author or ""):
        name = _BRACKETS.sub(" ", name)
        words = [word for word in name.split() if word not in _ROLE_WORDS]
        if wanted == _AUTHOR_ROLE.sub("", normalize_text(" ".join(words))):
            return True
        if any(wanted == _AUTHOR_ROLE.sub("", normalize_text(word)) for word in words):
            return True
    return False


def only_in_an_author_name(query: str, title: str, author: str) -> bool:
    """The book holds the search only inside a longer author name (전국역사교사모임 for '역사',
    한국토지주택공사 for '토지'): it goes after every other book, never ahead of them."""
    if match_rank(query, "title", title, author)[0] <= 3:
        return False
    return not author_matches(query, author)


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
