import functools
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests

from live_search.models import IncompleteResults
from utils.http import DEFAULT_HEADERS, TLSAdapter, _build_ssl_context


# A library that does not accept the TCP connection within this window is not
# going to answer inside the search budget; fail it early instead of holding
# the whole fan-out until the overall per-library timeout.
# urllib3 also bounds the TLS handshake with the connect timeout, and some
# library handshakes from the US region take >2s, so keep headroom (2026-12-08).
LIVE_SEARCH_CONNECT_TIMEOUT = max(0.1, float(os.environ.get("LIVE_SEARCH_CONNECT_TIMEOUT", "3.5")))


def bounded_timeout(timeout):
    """Return (connect, read) with the connect phase capped; keep tuples as given."""
    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0:
        return (min(LIVE_SEARCH_CONNECT_TIMEOUT, float(timeout)), float(timeout))
    return timeout


class BoundedConnectSession(requests.Session):
    def request(self, method, url, **kwargs):
        if "timeout" in kwargs:
            kwargs["timeout"] = bounded_timeout(kwargs["timeout"])
        return super().request(method, url, **kwargs)


def make_session() -> requests.Session:
    session = BoundedConnectSession()
    session.trust_env = False
    session.mount("https://", TLSAdapter(ssl_context=_build_ssl_context()))
    return session


_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data")
# Author names that are also everyday words: never read them as a leading author.
_AUTHOR_WORDS = frozenset({"이상", "은유", "법정", "조국"})


@functools.lru_cache(maxsize=1)
def known_authors() -> frozenset:
    """Authors of the public book list and its candidates, read once per process."""
    from live_search.normalizer import normalize_author

    names = set()
    try:
        with open(os.path.join(_DATA_DIR, "seo_books_catalog.json"), encoding="utf-8") as handle:
            catalog = json.load(handle)
        for book in (catalog.get("books") or []) + (catalog.get("rejected") or []):
            names.add(normalize_author(book.get("author")))
        with open(os.path.join(_DATA_DIR, "seo_book_candidates.tsv"), encoding="utf-8") as handle:
            for line in handle:
                parts = line.rstrip("\n").split("\t")
                if len(parts) > 1:
                    names.add(normalize_author(parts[1]))
    except (OSError, ValueError, AttributeError):
        return frozenset()
    return frozenset(name for name in names if len(name) >= 2)


def title_fallback_query(query: str, field: str) -> str:
    """'채식주의자 한강' -> '채식주의자' for sites that search title and author separately.

    Such sites find nothing for the whole phrase in either box. The server's
    own word filter still drops books whose author does not match. The author
    is usually last; a known author at the front ('한강 채식주의자') is dropped
    from the front instead. Only one extra request either way.
    """
    words = str(query or "").split()
    if field != "title_author" or len(words) < 2:
        return ""
    from live_search.normalizer import normalize_author

    known = known_authors()
    for size in range(min(3, len(words) - 1), 0, -1):
        if normalize_author(" ".join(words[-size:])) in known:
            return " ".join(words[:-size])
    for size in range(min(3, len(words) - 1), 0, -1):
        lead = normalize_author(" ".join(words[:size]))
        if lead in known and lead not in _AUTHOR_WORDS:
            return " ".join(words[size:])
    return " ".join(words[:-1])


def quiet_fallback(fetch):
    """A failed extra request keeps the original answer (zero) instead of failing the library."""
    def run(*args):
        try:
            return fetch(*args)
        except Exception:
            return []
    return run


def ordered_field_results(fields, fetch, parallel=True, failures=None):
    """Yield fetch(field) results in the given order.

    When parallel, every field request starts at once so a library that has no
    title match does not pay a second sequential round trip for the author
    field. Results are still consumed in order, so callers keep their existing
    "first non-empty field wins" rule.

    With a failures list, a field that fails yields no books and its error is
    added to the list, so the other field's books are still read (title and
    author searched together, 12-23). Without one, the first failure is raised.
    """
    fields = list(fields)

    def outcome(get, field):
        try:
            return get(field)
        except Exception as exc:
            if failures is None:
                raise
            failures.append(exc)
            return []

    if not parallel or len(fields) < 2:
        for field in fields:
            yield outcome(fetch, field)
        return
    pool = ThreadPoolExecutor(max_workers=len(fields))
    noted = set()
    try:
        futures = [pool.submit(fetch, field) for field in fields]
        for index, future in enumerate(futures):
            result = outcome(lambda _field: future.result(), None) if index not in noted else []
            if failures is not None:
                # A later field that has already failed is noted now, without waiting for it:
                # a caller that stops at these books still says the list is not complete.
                for later in range(index + 1, len(futures)):
                    if later not in noted and futures[later].done() and futures[later].exception() is not None:
                        noted.add(later)
                        failures.append(futures[later].exception())
            yield result
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def field_failures(field):
    """A list to collect failed field requests in when title and author are searched
    together; None (fail at once, as before) when the reader chose one field."""
    return [] if field == "title_author" else None


def with_field_failures(results, failures, field_count):
    """Books from the field that answered are kept and marked as a partial list.
    Only when every field failed (and nothing was found) does the library fail."""
    if not failures:
        return results
    if len(failures) >= field_count and not results:
        raise failures[0]
    return IncompleteResults(results)


def text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def absolute_url(url: str, base_url: str) -> str:
    url = text(url)
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    return urljoin(base_url.rstrip("/") + "/", url)


def origin_from_url(url: str) -> str:
    parsed = urlparse(url or "")
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def request_headers(referer: str = "") -> dict:
    headers = dict(DEFAULT_HEADERS)
    if referer:
        headers["Referer"] = referer
    return headers
