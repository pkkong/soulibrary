"""Famous books whose original e-book no Seoul public e-library holds (library team list, web/data).

A search for one of them shows a note above the results instead of letting summaries and
same-title books pass for the original. The results stay as they are: '듄', '모순', '코스모스'
and '넥서스' are other books too. The note is dropped as soon as the results carry the original
(the author matches and the title starts with the original title), the library team's own test.
"""
import json
import os
import re

from live_search.normalizer import normalize_text

_DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "not_held_books.json")
_BOOKS = None


def _query_key(value) -> str:
    # '총, 균, 쇠' / '총균쇠' / '총 균 쇠' / '해리포터': spaces and punctuation do not count.
    return re.sub(r"[·,、]", "", normalize_text(value))


def _books() -> list:
    global _BOOKS
    if _BOOKS is None:
        try:
            with open(_DATA_PATH, encoding="utf-8") as handle:
                _BOOKS = json.load(handle).get("books") or []
        except (OSError, ValueError):
            _BOOKS = []
    return _BOOKS


def match_book(query: str, field: str):
    if field not in {"title", "title_author"}:
        return None
    key = _query_key(query)
    if not key:
        return None
    for book in _books():
        if any(_query_key(variant) == key for variant in book.get("queries") or []):
            return book
    return None


def holds_original(book: dict, items) -> bool:
    author = _query_key(book.get("author_key") or book.get("author"))
    titles = [_query_key(title) for title in [book.get("title")] + list(book.get("alt_titles") or []) if title]
    for item in items or []:
        if author and author in _query_key(item.get("author")) and any(
                _query_key(item.get("title")).startswith(title) for title in titles):
            return True
    return False


def _checked_label(value: str) -> str:
    match = re.match(r"^\d{4}-(\d{2})-(\d{2})$", str(value or ""))
    return f"{int(match.group(1))}월 {int(match.group(2))}일 기준" if match else ""


def notice_for(query: str, field: str, items):
    """The note for this search, or None: no listed book, or the results now carry the original."""
    book = match_book(query, field)
    if not book or holds_original(book, items):
        return None
    summaries = bool(book.get("instead_summaries"))
    others = bool(book.get("same_title_other_books"))
    if summaries and others:
        below = "아래 결과는 요약·해설서나 같은 제목의 다른 책이에요."
    elif summaries:
        below = "아래 결과는 요약·해설서예요."
    elif others:
        below = "아래 결과는 같은 제목의 다른 책이에요."
    else:
        below = ""
    notice = {
        "id": book.get("id") or "",
        "text": f"『{book['title']}』({book['author']}) 원본 전자책은 서울 공공 전자도서관에 없어요.",
        "below": below,
        "checked": _checked_label(book.get("checked_at")),
    }
    if book.get("instead_same_author"):
        notice["author_link"] = {"label": f"{book['author']}의 다른 책 보기", "query": book["author"]}
    return notice
