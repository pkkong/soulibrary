import os

import requests
import ssl
import urllib3

class TLSAdapter(requests.adapters.HTTPAdapter):
    """Allow weaker TLS ciphers for legacy library servers."""

    def __init__(self, ssl_context=None, **kwargs):
        self.ssl_context = ssl_context
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs["ssl_context"] = self.ssl_context
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)


def _build_ssl_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1
    except Exception:
        pass
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    except ssl.SSLError:
        pass
    return ctx


_STATUS_SESSION = None


# Seoul Library sometimes drops the first connection attempt (2 of 4 probes from Seoul timed out at
# the 3.5s connect window, 2026-12-22) while a new attempt connects in well under a second. Give
# each attempt a short connect window and try once more: two tries end within 3.0s, sooner than
# the single 3.5s wait they replace, so nothing waits longer than before.
SEOUL_CONNECT_TIMEOUT = max(0.1, float(os.environ.get("SEOUL_CONNECT_TIMEOUT", "1.5")))


def get_with_connect_retry(session, url, *, read_timeout, connect_timeout=None, **kwargs):
    """GET that retries once, only when the connection itself was not accepted in time."""
    timeout = (connect_timeout or SEOUL_CONNECT_TIMEOUT, float(read_timeout))
    try:
        return session.get(url, timeout=timeout, **kwargs)
    except requests.exceptions.ConnectTimeout:
        return session.get(url, timeout=timeout, **kwargs)


def get_once(session, url, *, read_timeout, connect_timeout=None, **kwargs):
    """GET without the connection retry: the caller sends the request again on a connection
    that works (서울도서관 categories)."""
    return session.get(url, timeout=(connect_timeout or SEOUL_CONNECT_TIMEOUT, float(read_timeout)), **kwargs)


def get_status_session():
    global _STATUS_SESSION
    if _STATUS_SESSION:
        return _STATUS_SESSION
    session = requests.Session()
    session.trust_env = False
    session.mount("https://", TLSAdapter(ssl_context=_build_ssl_context()))
    _STATUS_SESSION = session
    return _STATUS_SESSION


DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

DOBONG_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# Library hosts survive a momentary name-lookup failure (see utils/dns_fallback.py).
if os.environ.get("DNS_FALLBACK", "1") != "0":
    from config import LIBRARIES as _LIBRARIES
    from utils import dns_fallback as _dns_fallback

    _dns_fallback.install(_LIBRARIES)
