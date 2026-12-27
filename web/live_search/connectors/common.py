import functools
import json
import os
import re
import time
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests
import urllib3
import urllib3.connection
from http.client import RemoteDisconnected
from urllib3.exceptions import ProtocolError
from urllib3.util.retry import Retry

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
    """A new session for each search (its own cookies, nothing carried between searches or
    libraries) on connections shared by the whole server (see SharedConnections)."""
    session = BoundedConnectSession()
    session.trust_env = False
    if SHARED_CONNECTIONS:
        session.mount("https://", _SHARED_HTTPS)
        session.mount("http://", _SHARED_HTTP)
    else:
        session.mount("https://", TLSAdapter(ssl_context=_build_ssl_context()))
    return session


# Connections stay open between searches (2026-12-23): one search used to open about 63 new
# connections and look up 63 addresses, and failed connections on the new server were the
# main search failure. Off with LIVE_SEARCH_SHARED_CONNECTIONS=0.
SHARED_CONNECTIONS = os.environ.get("LIVE_SEARCH_SHARED_CONNECTIONS", "1") != "0"
# Connections kept open per library site; a busy moment may open more, which are closed after use.
KEPT_CONNECTIONS_PER_SITE = max(1, int(os.environ.get("LIVE_SEARCH_KEPT_CONNECTIONS", "4")))
# Sites that send many requests in one search keep as many connections as they use at once,
# so a search reuses them instead of opening new ones (서울도서관: 22 category requests).
KEPT_CONNECTIONS_BY_HOST = {"elib.seoul.go.kr": 8}

# A connection that rested longer than this is closed when it is taken out and a new one is
# opened: a library or something in between may have dropped it without a word, and a request
# on such a connection only ends at the time limit (12-23: 6.5s first search after a rest).
IDLE_CLOSE_SEC = float(os.environ.get("LIVE_SEARCH_IDLE_CLOSE_SEC", "60"))


_REST_CLOCKS = [time.time, time.monotonic]
if hasattr(time, "CLOCK_BOOTTIME"):
    _REST_CLOCKS.append(functools.partial(time.clock_gettime, time.CLOCK_BOOTTIME))


def rest_stamp():
    """Readings of the clocks a rest is measured with; see rested_seconds."""
    return tuple(clock() for clock in _REST_CLOCKS)


def rested_seconds(stamp) -> float:
    """How long since stamp, by the clock that saw the most time pass.

    time.time() is the wall clock: it keeps running while the process is frozen or its CPU
    is stopped (Cloud Run with no requests), but it can be set back or forward. time.monotonic()
    never goes back, but on some systems it stops while the process or machine is suspended.
    CLOCK_BOOTTIME (Linux) never goes back and counts suspended time. Taking the largest means a
    clock that stopped, or a wall clock set back, can never make a long rest look short; a
    clock that jumps ahead only closes a connection early, which costs one new connection."""
    spans = [a - b for a, b in zip(rest_stamp(), stamp)]
    return max(spans) if spans else float("inf")


_sending = threading.local()


def start_tracking_open():
    _sending.opening = False


def failed_while_opening() -> bool:
    """True when the last request on this thread failed while its new connection was being
    set up, so the site never got it (a TLS set-up that hangs ends as a read time-out)."""
    return bool(getattr(_sending, "opening", False))


def watch_stage(holder):
    """Requests on this thread note in holder where they are ("opening" a new connection, or
    "sent" on a "new" or "reused" one), so a request still out when its time is up can be
    named in the server log by where it stopped. None stops it."""
    _sending.stage = holder


def _note_stage(**values):
    holder = getattr(_sending, "stage", None)
    if holder is not None:
        holder.update(values)


def stage_text(holder):
    """waiting (not started: a request slot or the pool), opening (a new connection's set-up
    not finished), sent_new or sent_reused (out, its answer not back). A new connection is
    opened after the request starts going out, so "opened" means sent on a new one."""
    if not holder:
        return "waiting"
    if holder.get("at") == "opened" or (holder.get("at") == "sent" and not holder.get("reused")):
        return "sent_new"
    if holder.get("at") == "sent":
        return "sent_reused"
    return holder.get("at") or "waiting"


class _MarkReuse:
    """Notes on this thread whether the request goes out on a connection that already carried one."""

    def close(self):
        self._sent = 0  # the object may be opened again for a new connection
        return super().close()

    def connect(self):
        # Left True when opening the connection (TCP or TLS set-up) fails: nothing was sent.
        _sending.opening = True
        _note_stage(at="opening")
        super().connect()
        _sending.opening = False
        _note_stage(at="opened")

    def request(self, *args, **kwargs):
        _sending.reused = self.sock is not None and getattr(self, "_sent", 0) > 0
        self._sent = getattr(self, "_sent", 0) + 1
        _note_stage(at="sent", reused=_sending.reused)
        return super().request(*args, **kwargs)


class _HTTPSConnection(_MarkReuse, urllib3.connection.HTTPSConnection):
    pass


class _HTTPConnection(_MarkReuse, urllib3.connection.HTTPConnection):
    pass


class _ClosesRested:
    """Every kept library connection: one that rested longer than IDLE_CLOSE_SEC is closed when
    taken out (closing a socket does not wait on the network), so the request opens a new one."""

    def _get_conn(self, timeout=None):
        conn = super()._get_conn(timeout)
        stamp = getattr(conn, "_rest_stamp", None)
        if stamp is not None:
            conn._rest_stamp = None
            if conn.sock is not None and rested_seconds(stamp) > IDLE_CLOSE_SEC:
                conn.close()
        return conn

    def _put_conn(self, conn):
        if conn is not None:
            conn._rest_stamp = rest_stamp()
        return super()._put_conn(conn)


class _HTTPSPool(_ClosesRested, urllib3.HTTPSConnectionPool):
    ConnectionCls = _HTTPSConnection


class _HTTPPool(_ClosesRested, urllib3.HTTPConnectionPool):
    ConnectionCls = _HTTPConnection


def _stale_connection(error) -> bool:
    """A kept connection the site had already closed: the request never reached it, so it is
    sent once more on a new connection. A new connection that fails, timeouts, and errors in
    the middle of an answer are never repeated."""
    reason = getattr(error, "args", (None, None))
    cause = reason[1] if isinstance(error, ProtocolError) and len(reason) > 1 else None
    return bool(getattr(_sending, "reused", False)) and isinstance(
        cause, (RemoteDisconnected, ConnectionResetError, BrokenPipeError, ConnectionAbortedError))


class StaleConnectionRetry(Retry):
    _NO_RETRY = Retry(0, read=False)  # what requests does without a retry setting

    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        if response is None and error is not None and _stale_connection(error) and self.total:
            return super().increment(method, url, response, error, _pool, _stacktrace)
        return self._NO_RETRY.increment(method, url, response, error, _pool, _stacktrace)


class SharedConnections(TLSAdapter):
    """Connections kept per site and per certificate setting.

    Each connection group gets its own TLS settings object built exactly like before, because
    urllib3 writes the request's certificate setting into that object when it connects: one
    object shared by sites with different settings could check a certificate that should not be
    checked, or skip one that should. Closing a session never closes these shared connections."""

    def __init__(self):
        super().__init__(ssl_context=None, pool_connections=64, pool_maxsize=KEPT_CONNECTIONS_PER_SITE,
                         max_retries=StaleConnectionRetry(total=1, connect=0, read=1, redirect=0, status=0,
                                                          other=0, raise_on_status=False))
        self._contexts = {}
        self._contexts_lock = threading.Lock()

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        if host_params.get("scheme") == "https":
            key = (host_params.get("host"), host_params.get("port"), pool_kwargs.get("cert_reqs"),
                   pool_kwargs.get("ca_certs"), pool_kwargs.get("ca_cert_dir"))
            with self._contexts_lock:
                context = self._contexts.get(key)
                if context is None:
                    context = self._contexts[key] = _build_ssl_context()
            pool_kwargs["ssl_context"] = context
        kept = KEPT_CONNECTIONS_BY_HOST.get(host_params.get("host"))
        if kept:
            pool_kwargs["maxsize"] = kept
        return host_params, pool_kwargs

    def close(self):
        pass


class _SharedPlain(requests.adapters.HTTPAdapter):
    def __init__(self):
        super().__init__(pool_connections=64, pool_maxsize=KEPT_CONNECTIONS_PER_SITE,
                         max_retries=StaleConnectionRetry(total=1, connect=0, read=1, redirect=0, status=0,
                                                          other=0, raise_on_status=False))

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}

    def close(self):
        pass


_SHARED_HTTPS = SharedConnections()
_SHARED_HTTP = _SharedPlain()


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


# After the title answer, how long the author answer is still waited for. Both were sent at
# the same moment; the wait never goes past the library's own time.
AUTHOR_WAIT_SEC = max(0.0, float(os.environ.get("LIVE_SEARCH_AUTHOR_WAIT", "1.5")))


_parts = threading.local()


def send_parts_to(sink):
    """While a library searches on this thread, books it already has (title books while the
    author answer is on its way) go to sink(books), so the first screen can show them."""
    _parts.sink = sink


def _send_part(books):
    sink = getattr(_parts, "sink", None)
    if sink is not None:
        try:
            sink(books)
        except Exception:  # a preview must never break the search
            pass


def kept_from_answers(limit) -> int:
    """How many received books one library keeps when it merges several answers (title and
    author; 서울도서관's categories): every book received, up to twice the per-library limit.
    Cutting to the limit dropped books the library holds, so their cards counted fewer
    libraries than the book page (12-23: 『한강 다리 이야기』 18 → 4)."""
    return 2 * max(1, int(limit or 10))


def failure_reason(error) -> str:
    """A short kind for the server log: never the query or an address."""
    if error is None:
        return "not_sent"
    if isinstance(error, requests.ConnectTimeout):
        return "connect_timeout"
    if isinstance(error, requests.Timeout):
        return "read_timeout"
    if isinstance(error, requests.ConnectionError):
        return "connection_error"
    if isinstance(error, requests.HTTPError):
        return "http_error"
    return type(error).__name__


def title_and_author(asks, fetch, *, key, limit, query, finish_by, field_count=2):
    """Title and author asked at once; the books of both are kept (12-23: searching '한강', the
    titles holding the word used to hide every book by 한강).

    asks: [title, author, (optional quiet shorter-title fallback)], all sent at once.
    The title answer is waited for as before. The author answer then gets up to AUTHOR_WAIT_SEC
    more when the title found books (the whole time when it did not); an author answer still
    missing then marks the list as partial. The fallback is read only when both found nothing.
    The same book from both answers is kept once; the closest matches come first (a book that
    holds the search only inside a longer author name last), and every
    book received is kept (up to kept_from_answers). A partial list carries .missing for the
    server log: author_late when the author answer was still on its way after the wait."""
    from concurrent.futures import TimeoutError as WaitTimeout

    from live_search.ranking import match_rank, only_in_an_author_name

    pool = ThreadPoolExecutor(max_workers=len(asks))
    failures, missing = [], {}
    names = ("title", "author", "shorter")
    stages = [{} for _ask in asks]
    stalled = []  # for the server log: where each late or failed request stopped

    def watched(number, ask):
        watch_stage(stages[number])
        try:
            return fetch(ask)
        finally:
            watch_stage(None)

    def merged(found):
        books, seen = [], set()
        for book in found:
            mark = key(book)
            if mark in seen:
                continue
            seen.add(mark)
            books.append(book)
        books.sort(key=lambda book: (only_in_an_author_name(query, book.title, book.author),
                                     match_rank(query, "title_author", book.title, book.author)))
        return books[:kept_from_answers(limit)]

    def take(number, until):
        try:
            return futures[number].result(timeout=max(0.0, until - time.monotonic()))
        except WaitTimeout:
            failures.append(requests.Timeout("answer still on its way"))
            kind = f"{names[number]}_late"
        except Exception as exc:
            failures.append(exc)
            kind = f"{names[number]}_{failure_reason(exc)}"
        missing[kind] = missing.get(kind, 0) + 1
        stalled.append(f"{names[number]}:{stage_text(dict(stages[number]))}")
        return []

    try:
        futures = [pool.submit(watched, number, ask) for number, ask in enumerate(asks)]
        found = list(take(0, finish_by))
        until = min(finish_by, time.monotonic() + AUTHOR_WAIT_SEC) if found else finish_by
        if found and not futures[1].done():
            _send_part(IncompleteResults(merged(found)))
        # Books that hold the search only inside a longer author name ('토지' in
        # 한국토지주택공사) are kept but go after all the others.
        found += take(1, until)
        if not found and len(futures) > 2:
            found = list(take(2, finish_by))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    note = "stalled=" + ",".join(stalled) if stalled else ""
    for failure in failures:
        try:
            failure.log_note = note
        except Exception:
            pass
    kept = with_field_failures(merged(found), failures, field_count)
    if getattr(kept, "incomplete", False):
        kept.missing = missing
        kept.log_note = note
    return kept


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
