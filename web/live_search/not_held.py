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


# Words that make a book about the original: a summary, a reading guide, a lecture.
_ABOUT_WORDS = ("요약", "해설", "읽기", "읽는", "리뷰", "필독서", "따라잡기", "인스타리드", "수업", "강의", "안내서",
                "핵심", "독서", "북토크", "이해하기")


def _plain(value) -> str:
    # Letters and digits only: '총·균·쇠' == '총, 균, 쇠' == '총균쇠', 『』 and ':' drop out.
    return re.sub(r"[^0-9a-z가-힣]", "", normalize_text(value))


def _kind(book: dict, query: str, item: dict) -> str:
    """What one result is next to the missing original: 'about' (a summary or guide to it), 'own' (the
    original author's own other edition, such as a comic), 'similar' (another book whose title carries
    the searched title) or 'other'."""
    title, author = _plain(item.get("title")), _plain(item.get("author"))
    book_author = _plain(book.get("author_key") or book.get("author"))
    names = {_plain(name) for name in (book.get("author"), book.get("author_key")) if name}
    keys = {_plain(name) for name in [book.get("title"), query, *(book.get("alt_titles") or [])] if name}
    carries_title = any(key and key in title for key in keys)
    # '칼 세이건 원작' is someone else's retelling; the author named plainly is the author's own edition.
    if book_author and book_author in author and "원작" not in str(item.get("author") or ""):
        return "own" if carries_title else "other"
    names_in_author = book_author and book_author in author
    raw_title = str(item.get("title") or "")
    # A word like '읽기' or '안내서' only counts beside a title of 3 letters or more: '듄' and '모순' sit
    # inside too many other titles ('나미비아 듄45 … 안내서').
    long_title = any(key and len(key) >= 3 and key in title for key in keys)
    if carries_title and (names_in_author or any(name and name in title for name in names)
                          or (long_title and any(word in raw_title.replace(" ", "") for word in _ABOUT_WORDS))
                          or re.search(r"[『「]", raw_title)):
        return "about"
    return "similar" if carries_title else "other"


def _below_line(book: dict, query: str, items) -> str:
    """'아래 결과는 …' from the results themselves; empty when there are none."""
    kinds = {_kind(book, query, item) for item in items or []}
    if not kinds:
        return ""
    parts = []
    if "about" in kinds:
        parts.append(("요약·해설서", False))
    if "own" in kinds:
        parts.append(("같은 저자의 다른 판", True))
    if "other" in kinds:
        parts.append(("다른 책", True))
    elif "similar" in kinds:
        parts.append(("제목이 비슷한 다른 책", True))
    if len(parts) == 1:
        text, final = parts[0]
        return f"아래 결과는 {text}{'이에요' if final else '예요'}."
    joined = ""
    for index, (text, final) in enumerate(parts):
        if index == len(parts) - 1:
            joined += f"{text}{'이에요' if final else '예요'}."
        elif index == len(parts) - 2:
            joined += f"{text}{'이나' if final else '나'} "
        else:
            joined += f"{text}, "
    return f"아래 결과는 {joined}"


def notice_for(query: str, field: str, items):
    """The note for this search, or None: no listed book, or the results now carry the original."""
    book = match_book(query, field)
    if not book or holds_original(book, items):
        return None
    below = _below_line(book, query, items)
    notice = {
        "id": book.get("id") or "",
        "text": f"『{book['title']}』({book['author']}) 원본 전자책은 서울 공공 전자도서관에 없어요.",
        "below": below,
        "checked": _checked_label(book.get("checked_at")),
    }
    if book.get("instead_same_author"):
        notice["author_link"] = {"label": f"{book['author']}의 다른 책 보기", "query": book["author"]}
    return notice
