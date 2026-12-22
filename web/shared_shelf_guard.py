"""Limits for shared shelves kept in Firestore (used only with SHARED_SHELVES_STORAGE=firestore).

- Who is asking: one entry of X-Forwarded-For, turned into a keyed hash that lives only in this
  process's memory. Addresses are never stored, logged or sent anywhere.
  Entries a visitor adds themself come first in the header; the proxies in front of the app add
  theirs at the end. SHARED_SHELVES_CLIENT_HOP picks the entry counted from the right (1 = last).
- Sharing: at most SHARED_SHELVES_CREATE_LIMIT per visitor an hour, and, whoever asks, at most
  SHARED_SHELVES_CREATE_LIMIT_ALL per server an hour (a floor that a forged header cannot lift).
- Views: one view per visitor per shelf counts once in SHARED_SHELVES_VIEW_REPEAT_SEC.
- Writes: a daily budget shared by every server (see DailyWriteBudget).
"""

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime
from zoneinfo import ZoneInfo


def _int_env(name, default):
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


CREATE_LIMIT = _int_env("SHARED_SHELVES_CREATE_LIMIT", 10)
CREATE_LIMIT_ALL = _int_env("SHARED_SHELVES_CREATE_LIMIT_ALL", 60)
CREATE_WINDOW_SEC = 3600
VIEW_REPEAT_SEC = _int_env("SHARED_SHELVES_VIEW_REPEAT_SEC", 6 * 3600)
DAILY_WRITE_LIMIT = _int_env("SHARED_SHELVES_DAILY_WRITE_LIMIT", 10000)
RESERVE_BLOCK = 50
MAX_TRACKED = 20000
QUOTA_DAY_ZONE = ZoneInfo("America/Los_Angeles")  # Firestore's free quota resets at Pacific midnight

_SALT = secrets.token_bytes(32)  # new each start: the keys mean nothing outside this process


def client_hop():
    return max(1, _int_env("SHARED_SHELVES_CLIENT_HOP", 1))


def client_key(environ, hop=None):
    """A keyed hash of the visitor's address, or "" when there is none."""
    hop = hop or client_hop()
    entries = [entry.strip() for entry in (environ.get("HTTP_X_FORWARDED_FOR") or "").split(",") if entry.strip()]
    if len(entries) >= hop:
        address = entries[-hop]
    else:
        original = environ.get("werkzeug.proxy_fix.orig") or {}
        address = original.get("REMOTE_ADDR") or environ.get("REMOTE_ADDR") or ""
    if not address:
        return ""
    return hmac.new(_SALT, address.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:24]


class RateLimiter:
    """At most `limit` events per key in `window` seconds, kept in memory."""

    def __init__(self, limit, window, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.events = OrderedDict()
        self.lock = threading.Lock()

    def allow(self, key):
        now = self.clock()
        with self.lock:
            times = self.events.pop(key, None) or deque()
            while times and now - times[0] >= self.window:
                times.popleft()
            allowed = len(times) < self.limit
            if allowed:
                times.append(now)
            self.events[key] = times
            while len(self.events) > MAX_TRACKED:
                self.events.popitem(last=False)
            return allowed


class RecentViews:
    """True the first time a visitor opens a shelf in `window` seconds."""

    def __init__(self, window, clock=time.monotonic):
        self.window, self.clock = window, clock
        self.seen = OrderedDict()
        self.lock = threading.Lock()

    def first_view(self, key, slug):
        if not key:
            return False  # no way to tell repeats apart: do not count
        now = self.clock()
        item = (key, slug)
        with self.lock:
            last = self.seen.get(item)
            if last is not None and now - last < self.window:
                return False
            self.seen[item] = now
            self.seen.move_to_end(item)
            while len(self.seen) > MAX_TRACKED:
                self.seen.popitem(last=False)
            return True


class DailyWriteBudget:
    """Firestore writes for one quota day, shared by every server.

    Each server takes writes in blocks of RESERVE_BLOCK from a counter stored in Firestore
    (one read and one write per block). A server that restarts loses what was left of its block,
    which only makes the budget stricter. Once the day's counter is full, a server stops asking
    until the next quota day.
    """

    def __init__(self, reserve, limit=DAILY_WRITE_LIMIT, block=RESERVE_BLOCK, today=None):
        self.reserve, self.limit, self.block = reserve, limit, block
        self.today = today or (lambda: datetime.now(QUOTA_DAY_ZONE).strftime("%Y-%m-%d"))
        self.day, self.left, self.full_day = None, 0, None
        self.lock = threading.Lock()

    def take(self):
        with self.lock:
            day = self.today()
            if day != self.day:
                self.day, self.left = day, 0
            if self.full_day == day:
                return False
            if self.left <= 0:
                try:
                    granted = self.reserve(day, self.block, self.limit)
                except Exception as exc:
                    print(f"[shelf warning] write budget unavailable: {type(exc).__name__}")
                    return False
                if not granted:
                    self.full_day = day
                    return False
                self.left = self.block
            self.left -= 1
            return True


CREATES = RateLimiter(CREATE_LIMIT, CREATE_WINDOW_SEC)
CREATES_ALL = RateLimiter(CREATE_LIMIT_ALL, CREATE_WINDOW_SEC)
VIEWS = RecentViews(VIEW_REPEAT_SEC)
