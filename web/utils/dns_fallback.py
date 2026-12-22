"""Library sites stay reachable when a name lookup fails for a moment.

On the new server (Cloud Run, 2026-12-23) 'ebook.dongjak.go.kr' failed with
"Temporary failure in name resolution" (EAI_AGAIN) while the site itself was up. For library
hosts only, a connection whose lookup fails that way:
  1. asks once more, if the first answer came back quickly (a slow failure is not repeated, so a
     search never waits twice for a lookup);
  2. then uses the address that last worked: from this server's own successful lookups, or, for a
     server that has just started, from web/data/library_addresses.json (with its check date).

A remembered address is used only after it proves to be the same site: a TLS handshake that
verifies the certificate for the exact host name against the system's trusted roots. A library
that moved, so that the old address now serves another site or nothing, fails that check and the
search fails as before instead of talking to the wrong place. Plain-HTTP hosts never use a
remembered address, and a name that does not exist (not a temporary failure) is never bypassed.
Requests themselves are unchanged: same host name in TLS (SNI) and the same certificate settings.
"""

import json
import os
import re
import socket
import ssl
import threading
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

import urllib3.util.connection as _urllib3_connection

ADDRESS_FILE = Path(__file__).resolve().parents[1] / "data" / "library_addresses.json"
# A lookup that failed faster than this is asked once more.
QUICK_FAILURE_SEC = float(os.environ.get("DNS_FALLBACK_QUICK_FAILURE_SEC", "0.5"))
TLS_CHECK_TIMEOUT = float(os.environ.get("DNS_FALLBACK_TLS_CHECK_SEC", "1.0"))
# Addresses in the file older than this are not used.
FILE_MAX_AGE_DAYS = int(os.environ.get("DNS_FALLBACK_FILE_MAX_AGE_DAYS", "180"))
CHECK_FAILURE_TTL = 600.0

_original_create_connection = _urllib3_connection.create_connection
_lock = threading.Lock()
_hosts = set()
_last_good = {}   # host -> address that last connected after a normal lookup
_seed = {}        # host -> [addresses] from the file
_checked = {}     # (host, address, port) -> (ok, time)
_installed = False


def _log(line):
    print(line, flush=True)


def _temporary(exc):
    return isinstance(exc, socket.gaierror) and exc.errno == getattr(socket, "EAI_AGAIN", -3)


def load_seed(path=ADDRESS_FILE, today=None):
    """Addresses from the file, or {} when it is missing, unreadable or too old."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        checked = datetime.strptime(data["checked"], "%Y-%m-%d").date()
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if ((today or date.today()) - checked).days > FILE_MAX_AGE_DAYS:
        return {}
    return {host: list(addresses) for host, addresses in (data.get("hosts") or {}).items() if addresses}


# Library sites that connectors call directly rather than through a config address.
EXTRA_HOSTS = {"elib.seoul.go.kr", "e-lib.sen.go.kr", "www.bookers.life"}
_URL = re.compile(r"https?://[^\s\"'<>]+")


def library_hosts(libraries):
    """Every host named by an address in the library settings, plus EXTRA_HOSTS."""
    hosts = set(EXTRA_HOSTS)

    def walk(value):
        if isinstance(value, str):
            for url in _URL.findall(value):
                host = urlparse(url).hostname
                if host:
                    hosts.add(host.lower())
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(libraries)
    return hosts


def _verified(host, address, port, timeout):
    """True when address answers TLS with a valid certificate for host (cached)."""
    key = (host, address, port)
    now = time.monotonic()
    with _lock:
        known = _checked.get(key)
    if known and (known[0] or now - known[1] < CHECK_FAILURE_TTL):
        return known[0]
    context = ssl.create_default_context()
    try:
        import certifi

        context.load_verify_locations(certifi.where())
    except Exception:
        pass
    ok = False
    try:
        with socket.create_connection((address, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host):
                ok = True
    except (OSError, ssl.SSLError):
        ok = False
    with _lock:
        _checked[key] = (ok, now)
    return ok


def _fallback_addresses(host):
    with _lock:
        remembered = _last_good.get(host)
        seeded = list(_seed.get(host) or [])
    ordered = ([remembered] if remembered else []) + [a for a in seeded if a != remembered]
    return ordered


def create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, socket_options=None):
    host, port = address
    key = (host or "").lower()
    if key not in _hosts:
        return _original_create_connection(address, timeout, source_address, socket_options)
    started = time.monotonic()
    try:
        sock = _remember(key, _original_create_connection(address, timeout, source_address, socket_options))
        return sock
    except socket.gaierror as exc:
        if not _temporary(exc):
            raise
        failure = exc
    if time.monotonic() - started < QUICK_FAILURE_SEC:
        try:
            sock = _remember(key, _original_create_connection(address, timeout, source_address, socket_options))
            _log(f"[dns fallback] host={key} recovered=retry")
            return sock
        except socket.gaierror as exc:
            if not _temporary(exc):
                raise
    if port == 80:
        raise failure
    limit = TLS_CHECK_TIMEOUT
    if isinstance(timeout, (int, float)):
        limit = min(limit, float(timeout))
    for candidate in _fallback_addresses(key):
        if not _verified(key, candidate, port, limit):
            _log(f"[dns fallback] host={key} remembered address refused (certificate check)")
            continue
        sock = _original_create_connection((candidate, port), timeout, source_address, socket_options)
        _log(f"[dns fallback] host={key} recovered=remembered_address")
        return sock
    raise failure


def _remember(host, sock):
    try:
        peer = sock.getpeername()[0]
    except OSError:
        return sock
    with _lock:
        _last_good[host] = peer
    return sock


def install(libraries, seed_path=ADDRESS_FILE):
    """Route urllib3 (requests) connections to library hosts through create_connection above."""
    global _installed
    with _lock:
        _hosts.update(library_hosts(libraries))
        _seed.update(load_seed(seed_path))
    if not _installed:
        _urllib3_connection.create_connection = create_connection
        _installed = True


def _reset_for_tests():
    with _lock:
        _last_good.clear()
        _checked.clear()
