"""At most N requests at a time from this server to a library that settings mark as limited.

종로 (elib.jongno.go.kr) answers about two requests at once; a third waits for one of them to
finish (artifacts 2026-12-22 jongno). Waiting counts against the request's own time: a request
that cannot start before its deadline gives up with SlotWaitTimeout instead of making the whole
search wait. Libraries without "live_max_concurrent" are not limited.
"""

import threading
import time
from contextlib import contextmanager

import requests

_lock = threading.Lock()
_gates = {}


class SlotWaitTimeout(requests.Timeout):
    """Our own queue was full until the deadline: says nothing about the library being down."""


def _gate(code, limit):
    with _lock:
        gate = _gates.get(code)
        if gate is None or gate[0] != limit:
            gate = (limit, threading.BoundedSemaphore(limit))
            _gates[code] = gate
        return gate[1]


@contextmanager
def slot(code, cfg, deadline):
    """Hold one of the library's request slots; yields the seconds left before deadline
    (None for a library without a limit, whose requests keep their own timeout)."""
    limit = int((cfg or {}).get("live_max_concurrent") or 0)
    if limit <= 0:
        yield None
        return
    gate = _gate(code, limit)
    if not gate.acquire(timeout=max(0.0, deadline - time.monotonic())):
        raise SlotWaitTimeout(f"{code}: request slots busy until the deadline")
    try:
        left = deadline - time.monotonic()
        if left <= 0:
            raise SlotWaitTimeout(f"{code}: no time left after waiting for a slot")
        yield left
    finally:
        gate.release()
