import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests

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


def title_fallback_query(query: str, field: str) -> str:
    """'채식주의자 한강' -> '채식주의자' for sites that search title and author separately.

    Such sites find nothing for the whole phrase in either box. The server's
    own word filter still drops books whose author does not match.
    """
    words = str(query or "").split()
    return " ".join(words[:-1]) if field == "title_author" and len(words) >= 2 else ""


def quiet_fallback(fetch):
    """A failed extra request keeps the original answer (zero) instead of failing the library."""
    def run(*args):
        try:
            return fetch(*args)
        except Exception:
            return []
    return run


def ordered_field_results(fields, fetch, parallel=True):
    """Yield fetch(field) results in the given order.

    When parallel, every field request starts at once so a library that has no
    title match does not pay a second sequential round trip for the author
    field. Results are still consumed in order, so callers keep their existing
    "first non-empty field wins" rule and error behaviour.
    """
    fields = list(fields)
    if not parallel or len(fields) < 2:
        for field in fields:
            yield fetch(field)
        return
    pool = ThreadPoolExecutor(max_workers=len(fields))
    try:
        futures = [pool.submit(fetch, field) for field in fields]
        for future in futures:
            yield future.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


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
