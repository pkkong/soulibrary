import os
import copy
import re
import socket
import hashlib
import json
import threading
import time
from contextlib import contextmanager
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, TimeoutError, as_completed, wait
from urllib.parse import urlencode

import requests

from config import LIBRARIES, LIBRARY_SHORT, library_notice_name, live_config
from live_search.cache import TTLMemoryCache
from live_search.connectors.bookers import BookersConnector
from live_search.connectors.common import send_parts_to
from live_search.connectors.bookcube import BookcubeConnector, BookcubeSearchDocumentError
from live_search.connectors.kyobo import KyoboNewConnector
from live_search.connectors.legacy import DobongKyoboConnector, EunpyeongConnector, GangnamConnector
from live_search.connectors.public_api import SenConnector, SeoulLibraryConnector
from live_search.connectors.yes24 import Yes24Connector
from live_search.loan import lendable_or_unknown
from live_search.normalizer import merge_live_results, normalize_text
from live_search.not_held import notice_for
from live_search.relay import RelayError


LIVE_SEARCH_TTL_SEC = int(os.environ.get("LIVE_SEARCH_TTL_SEC", "600"))
LIVE_SEARCH_CACHE_SIZE = int(os.environ.get("LIVE_SEARCH_CACHE_SIZE", "256"))
LIVE_SEARCH_LIBRARY_TIMEOUT = float(os.environ.get("LIVE_SEARCH_LIBRARY_TIMEOUT", "4.5"))
LIVE_SEARCH_TOTAL_TIMEOUT = float(os.environ.get("LIVE_SEARCH_TOTAL_TIMEOUT", "7.0"))
# Streamed searches send what has arrived by this point, then the full answer.
LIVE_SEARCH_EARLY_AFTER_SEC = float(os.environ.get("LIVE_SEARCH_EARLY_AFTER_SEC", "2.0"))
LIVE_SEARCH_MAX_WORKERS = int(os.environ.get("LIVE_SEARCH_MAX_WORKERS", "40"))
LIVE_SEARCH_PER_LIBRARY_LIMIT = int(os.environ.get("LIVE_SEARCH_PER_LIBRARY_LIMIT", "10"))
LIVE_DETAIL_CACHE_SIZE = int(os.environ.get("LIVE_DETAIL_CACHE_SIZE", "1024"))
LIVE_SEARCH_PARTIAL_TTL_SEC = max(1, min(float(os.environ.get("LIVE_SEARCH_PARTIAL_TTL_SEC", "15")), LIVE_SEARCH_TTL_SEC))

# A library that keeps failing is skipped for a cooldown instead of holding
# every search until its timeout. Skips are still reported as failures.
LIVE_SEARCH_BREAKER_THRESHOLD = max(1, int(os.environ.get("LIVE_SEARCH_BREAKER_THRESHOLD", "2")))
LIVE_SEARCH_BREAKER_COOLDOWN_SEC = max(1.0, float(os.environ.get("LIVE_SEARCH_BREAKER_COOLDOWN_SEC", "300")))
LIBRARY_UNAVAILABLE_ERROR = "library_temporarily_unavailable"
# A server that has just started can see its first connections to some
# libraries refused or held (강남·동작·종로 right after deploys, 2026-12-16).
# Failures in this window are still logged but do not open the breaker.
LIVE_SEARCH_BREAKER_WARMUP_SEC = max(0.0, float(os.environ.get("LIVE_SEARCH_BREAKER_WARMUP_SEC", "60")))
_SERVER_STARTED = time.monotonic()

_CACHE = TTLMemoryCache(ttl_seconds=LIVE_SEARCH_TTL_SEC, max_items=LIVE_SEARCH_CACHE_SIZE)
_BREAKER = {}
_BREAKER_LOCK = threading.Lock()

# Log lines from a search that runs on a helper thread (the streamed search)
# are handed back to the request thread, because the host only attaches
# output printed there to the request's log.
_LOG_SINK = threading.local()


def log_line(line: str) -> None:
    sink = getattr(_LOG_SINK, "fn", None)
    if sink is None:
        print(line, flush=True)
    else:
        sink(line)


@contextmanager
def log_lines_to(sink):
    """While active, log_line on this thread calls sink(line) instead of printing."""
    previous = getattr(_LOG_SINK, "fn", None)
    _LOG_SINK.fn = sink
    try:
        yield
    finally:
        _LOG_SINK.fn = previous


# Breaker state lives in each server instance, and production runs several.
# Libraries already verified as unreachable from production start "open" on
# every instance so a fresh instance does not make users wait for them again.
# They are still probed once per cooldown and close on the first success.
# Verified 2026-12-08 and again 2026-12-17 from icn1: songpa_owned (TCP connect
# timeout on both its YES24 and Kyobo hosts). Seongdong is searched through its
# Kyobo e-library instead (config "live_search"), so it is no longer seeded.
# Set LIVE_SEARCH_KNOWN_UNAVAILABLE="" to clear.
LIVE_SEARCH_KNOWN_UNAVAILABLE = [
    code.strip() for code in os.environ.get("LIVE_SEARCH_KNOWN_UNAVAILABLE", "songpa_owned").split(",")
    if code.strip()
]


def _seed_known_unavailable(now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    with _BREAKER_LOCK:
        for code in LIVE_SEARCH_KNOWN_UNAVAILABLE:
            if code in LIBRARIES and code not in _BREAKER:
                _BREAKER[code] = {"failures": LIVE_SEARCH_BREAKER_THRESHOLD,
                                  "open_until": now + LIVE_SEARCH_BREAKER_COOLDOWN_SEC}


def _breaker_skip(code: str, now: float | None = None) -> bool:
    """True while the library's breaker is open. After the cooldown one search retries it."""
    now = time.monotonic() if now is None else now
    with _BREAKER_LOCK:
        state = _BREAKER.get(code)
        if not state or state["failures"] < LIVE_SEARCH_BREAKER_THRESHOLD:
            return False
        if now < state["open_until"]:
            return True
        # Half-open: let this search probe the library; a failure reopens it.
        state["open_until"] = now + LIVE_SEARCH_BREAKER_COOLDOWN_SEC
        return False


def _server_uptime(now: float | None = None) -> float:
    """Seconds since this server instance loaded the search code."""
    now = time.monotonic() if now is None else now
    return max(0.0, now - _SERVER_STARTED)


def _breaker_warming_up(now: float | None = None) -> bool:
    return _server_uptime(now) < LIVE_SEARCH_BREAKER_WARMUP_SEC


def _breaker_record(code: str, ok: bool, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    with _BREAKER_LOCK:
        if ok:
            _BREAKER.pop(code, None)
            return
        state = _BREAKER.setdefault(code, {"failures": 0, "open_until": 0.0})
        state["failures"] += 1
        if state["failures"] >= LIVE_SEARCH_BREAKER_THRESHOLD:
            state["open_until"] = now + LIVE_SEARCH_BREAKER_COOLDOWN_SEC


# Relay outcomes that describe the library's reachability rather than a
# single query or a short caller budget.
_LIBRARY_WIDE_RELAY_CODES = {"transport_error", "upstream_http", "redirect", "invalid_document"}


def _library_wide_failure(exc: BaseException) -> bool:
    """Count only failures that would recur for any query.

    Connection/transport errors and "this is not a search page" answers mean
    the library is not serving us. An HTTP error or a parse problem can be
    specific to one query or field, so it never opens the breaker.
    """
    if isinstance(exc, RelayError):
        return exc.code in _LIBRARY_WIDE_RELAY_CODES
    if isinstance(exc, requests.HTTPError):
        return False
    # Only a connection that never opens counts. A read/handshake timeout means
    # the library answered slowly once, which must not skip it for everyone.
    if isinstance(exc, requests.ConnectTimeout):
        return True
    if isinstance(exc, requests.Timeout):
        return False
    if isinstance(exc, requests.ConnectionError):
        return True
    return isinstance(exc, BookcubeSearchDocumentError)


def _failure_kind(exc: BaseException) -> str:
    """Error type names only: the message can carry the search URL and query."""
    if isinstance(exc, RelayError):
        return f"relay:{exc.code}"
    first = exc.args[0] if getattr(exc, "args", None) else None
    cause = getattr(first, "reason", None) or (first if isinstance(first, BaseException) else None)
    inner = cause.args[-1] if cause is not None and cause.args else None
    cause = inner if isinstance(inner, BaseException) else cause  # e.g. ProtocolError -> RemoteDisconnected
    return f"{type(exc).__name__}/{type(cause).__name__}" if cause is not None else type(exc).__name__


def _exception_chain(exc: BaseException):
    seen = set()
    stack = [exc]
    while stack:
        item = stack.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        yield item
        stack.extend([getattr(item, "reason", None), getattr(item, "_reason", None), item.__cause__, item.__context__,
                      *(arg for arg in getattr(item, "args", ()) if isinstance(arg, BaseException))])


def _public_error(exc: BaseException) -> str:
    """Short error kind for the public answer. The message itself (addresses, internals) is logged only."""
    if isinstance(exc, RelayError):
        return f"relay_{exc.code}"
    chain = list(_exception_chain(exc))
    if any(type(item).__name__ == "NameResolutionError" or isinstance(item, socket.gaierror) for item in chain):
        return "name_resolution"
    if isinstance(exc, requests.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, requests.Timeout):
        return "timeout"
    if isinstance(exc, requests.HTTPError):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return f"http_{status}" if status else "http_error"
    if isinstance(exc, requests.ConnectionError):
        return "connection_failed"
    if isinstance(exc, BookcubeSearchDocumentError):
        return "invalid_page"
    if isinstance(exc, (TimeoutError, LiveSearchDeadlineExceeded)):
        return "timeout"
    return "search_failed"


def _log_detail(exc: BaseException) -> str:
    """Error types and the system's own message (e.g. "[Errno -3] Temporary failure in name
    resolution") for the server log. Never the address or the search words."""
    detail = _failure_kind(exc)
    for item in _exception_chain(exc):
        if isinstance(item, OSError) and item.errno is not None and item.strerror:
            return f"{detail} errno={item.errno} {item.strerror}"[:200]
    return detail


def _breaker_remaining(codes, now: float | None = None) -> float:
    """Seconds until the earliest of these open breakers lets a probe through."""
    now = time.monotonic() if now is None else now
    with _BREAKER_LOCK:
        remaining = [state["open_until"] - now for code in codes
                     if (state := _BREAKER.get(code)) and state["failures"] >= LIVE_SEARCH_BREAKER_THRESHOLD]
    return max(0.0, min(remaining)) if remaining else 0.0


def _unavailable_codes(diagnostics) -> list[str]:
    return _failure_codes([
        *(code for diagnostic in diagnostics or [] for code in diagnostic.get("unavailable_libraries") or []),
        *(error.get("library_code") for diagnostic in diagnostics or []
          for error in diagnostic.get("errors") or [] if error.get("error") == LIBRARY_UNAVAILABLE_ERROR),
    ])
_DETAIL_CACHE = TTLMemoryCache(ttl_seconds=LIVE_SEARCH_TTL_SEC, max_items=LIVE_DETAIL_CACHE_SIZE)
_INFLIGHT = {}
_INFLIGHT_LOCK = threading.Lock()


class LiveSearchDeadlineExceeded(TimeoutError):
    """The caller's search budget expired; shared work may still be running."""


def _remaining_budget(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LiveSearchDeadlineExceeded("live_search_deadline_exceeded")
    return remaining


CONNECTOR_FACTORIES = {
    "Kyobo_New": KyoboNewConnector,
    "Kyobo": DobongKyoboConnector,
    "YES24": Yes24Connector,
    "Bookcube": BookcubeConnector,
    "Bookers": BookersConnector,
    "Mixed": None,
    "Unknown": None,
}

SPECIAL_CONNECTOR_FACTORIES = {
    "seoul": SeoulLibraryConnector,
    "sen_owned": SenConnector,
    "sen_subs": SenConnector,
    "gangnam": GangnamConnector,
    "eunpyeong": EunpyeongConnector,
}

PROVIDER_FILTER_ORDER = {
    "교보": 0,
    "YES24": 1,
    "기타": 2,
    "기타 도서관": 2,
}


COUNTS_PARTIAL_REASONS = ("upstream_failure", "scope_limited", "query_scope", "deadline", "library_unavailable")


def _failure_codes(values) -> list[str]:
    """Library codes once each, in the settings' library order (not the order they answered),
    so notices name the same libraries in the same order every time."""
    codes = list(dict.fromkeys(code for code in values or [] if isinstance(code, str) and code))
    order = {code: index for index, code in enumerate(LIBRARIES)}
    return sorted(codes, key=lambda code: order.get(code, len(order)))


def _incomplete_codes(diagnostics) -> list[str]:
    return _failure_codes(code for diagnostic in diagnostics or [] for code in diagnostic.get("incomplete_libraries") or [])


def counts_partial_provenance(query: str, item: dict, meta: dict | None = None) -> dict:
    meta = meta or {}
    diagnostics = meta.get("diagnostics") or []
    failed_libraries = _failure_codes([
        *(item.get("failed_libraries") or []),
        *(meta.get("failed_libraries") or []),
        *(code for diagnostic in diagnostics for code in diagnostic.get("failed_libraries") or []),
        *(error.get("library_code") for diagnostic in diagnostics for error in diagnostic.get("errors") or []),
    ])
    reasons = {reason for reason in item.get("counts_partial_reasons") or [] if reason in COUNTS_PARTIAL_REASONS}
    unavailable = set(_failure_codes([
        *(item.get("unavailable_libraries") or []),
        *(meta.get("unavailable_libraries") or []),
        *_unavailable_codes(diagnostics),
    ]))
    incomplete = _failure_codes([*(meta.get("incomplete_libraries") or []), *_incomplete_codes(diagnostics)])
    if incomplete:
        reasons.add("deadline")
    has_errors = any(diagnostic.get("error_count") or diagnostic.get("errors") for diagnostic in diagnostics)
    if failed_libraries or has_errors or (meta.get("partial") and not incomplete):
        # Libraries skipped by the breaker are a known, separately labelled gap.
        if failed_libraries and set(failed_libraries) <= unavailable:
            reasons.add("library_unavailable")
        else:
            reasons.add("upstream_failure")
    if meta.get("scope_limited"):
        reasons.add("scope_limited")
    query_key, title_key = normalize_text(query), normalize_text(item.get("title"))
    if query_key and title_key and query_key != title_key:
        reasons.add("query_scope")
    provenance = {
        # A legacy partial flag without provenance is deliberately left generic.
        "counts_partial": bool(item.get("counts_partial") or reasons),
        "counts_partial_reasons": [reason for reason in COUNTS_PARTIAL_REASONS if reason in reasons],
        "failed_libraries": failed_libraries,
    }
    known_gaps = [code for code in failed_libraries if code in unavailable]
    if known_gaps:
        # Carried on the item so a later recomputation without the search meta
        # (detail copies, cached fallbacks) keeps the same classification.
        provenance["unavailable_libraries"] = known_gaps
    return provenance


def _split_csv(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _cache_key(query: str, field: str, providers: list[str], libraries: list[str]) -> tuple:
    return (
        (query or "").strip().lower(),
        field or "title_author",
        tuple(sorted(providers or [])),
        tuple(sorted(libraries or [])),
    )


def _selected_library_codes(library_labels: list[str]) -> list[str]:
    selected = set(library_labels or [])
    codes = []
    for code, cfg in LIBRARIES.items():
        short = LIBRARY_SHORT.get(code, cfg.get("library_name") or code)
        if selected and short not in selected and code not in selected:
            continue
        codes.append(code)
    return codes


def _normalize_label(value: str) -> str:
    return str(value or "").strip().lower()


def _provider_display_label(value: str) -> str:
    raw = str(value or "").strip()
    key = raw.replace(" ", "").lower()
    if key in {"kyobo", "kyobo_new"} or "교보" in raw:
        return "교보"
    if "yes24" in key or "예스" in raw:
        return "YES24"
    if "bookcube" in key or "북큐브" in raw:
        return "기타"
    if key in {"al", "aladin"} or "알라딘" in raw:
        return "알라딘"
    if "opms" in key or "오피엠에스" in raw:
        return "OPMS"
    if "서울시교육청" in raw or "seouleducation" in key:
        return "서울교육청"
    if "서울도서관" in raw or "seoullibrary" in key:
        return "서울도서관"
    if "기타도서관" in key or key in {"other", "기타"}:
        return "기타"
    return raw


def _provider_filter_label(item: dict) -> str:
    platform = item.get("platform") or item.get("platform_code") or ""
    code = item.get("library_code") or item.get("code") or ""
    if platform in {"Kyobo", "Kyobo_New"} or code == "dobong":
        return "교보"
    if platform == "YES24":
        return "YES24"
    return "기타"


def _provider_allows_result(provider_labels: list[str], result) -> bool:
    if not provider_labels:
        return True
    wanted = {_normalize_label(_provider_display_label(label)) for label in provider_labels}
    item = result.as_dict() if hasattr(result, "as_dict") else dict(result)
    candidates = {
        _normalize_label(_provider_filter_label(item)),
        _normalize_label(_provider_display_label(item.get("platform"))),
    }
    return bool(wanted.intersection(candidates))


def _item_matches_refine(item: dict, refine: str) -> bool:
    tokens = [normalize_text(part) for part in str(refine or "").split() if normalize_text(part)]
    if not tokens:
        return True
    haystack = normalize_text(
        " ".join(
            [
                item.get("title") or "",
                item.get("author") or "",
                item.get("publisher") or "",
            ]
        )
    )
    return all(token in haystack for token in tokens)


def _result_matches_query(query: str, field: str, result) -> bool:
    query_key = normalize_text(query)
    if not query_key:
        return True
    item = result.as_dict() if hasattr(result, "as_dict") else dict(result)
    tokens = [normalize_text(part) for part in str(query or "").split() if normalize_text(part)]
    if not tokens:
        tokens = [query_key]
    if field == "title":
        fields = [item.get("title") or ""]
    elif field == "author":
        fields = [item.get("author") or ""]
    elif field == "publisher":
        fields = [item.get("publisher") or ""]
    else:
        fields = [item.get("title") or "", item.get("author") or "", item.get("publisher") or ""]
    haystack = normalize_text(" ".join(fields))
    return query_key in haystack or all(token in haystack for token in tokens)


def _detail_cache_key(item: dict) -> str:
    libraries = []
    for lib in item.get("libraries") or []:
        identifiers = {
            key: value
            for key, value in lib.items()
            if key in {
                "code",
                "platform_code",
                "detail_url",
                "brcd",
                "goods_id",
                "content_id",
                "ctts_dvsn_code",
                "ctgr_id",
                "sntn_auth_code",
                "product_cd",
                "category_id",
            }
            and value
        }
        libraries.append(identifiers)
    signature = {
        "title": item.get("title") or "",
        "author": item.get("author") or "",
        "publisher": item.get("publisher") or "",
        "libraries": sorted(libraries, key=lambda lib: json.dumps(lib, ensure_ascii=False, sort_keys=True)),
    }
    raw = json.dumps(signature, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _attach_live_detail_urls(items: list[dict]) -> None:
    for item in items:
        if not isinstance(item, dict) or not (item.get("title") or "").strip():
            continue
        key = _detail_cache_key(item)
        params = {"key": key, "title": item.get("title") or ""}
        if item.get("author"):
            params["author"] = item.get("author") or ""
        if item.get("publisher"):
            params["publisher"] = item.get("publisher") or ""
        item["live_detail_key"] = key
        item["live_detail_url"] = f"/live_book?{urlencode(params)}"
        _DETAIL_CACHE.set(key, item)


def get_cached_live_detail(key: str):
    key = (key or "").strip()
    if not key:
        return None
    return _DETAIL_CACHE.get(key)


def set_cached_live_detail(key: str, item: dict) -> None:
    key = (key or "").strip()
    if key and item:
        _DETAIL_CACHE.set(key, item)


def _filters_from_items(items: list[dict]) -> dict:
    providers_filter = sorted(
        {
            _provider_filter_label(lib)
            for item in items
            for lib in item.get("libraries", [])
        },
        key=lambda label: (PROVIDER_FILTER_ORDER.get(label, 99), label),
    )
    libraries_filter = sorted(
        {
            lib.get("short") or lib.get("name")
            for item in items
            for lib in item.get("libraries", [])
            if lib.get("short") or lib.get("name")
        }
    )
    return {"providers": providers_filter, "libraries": libraries_filter}


def _slice_response(payload: dict, refine: str, limit: int, offset: int, cache_hit: bool,
                    keep_keys=None, loan: bool = False) -> dict:
    # Requests sharing an in-flight search must never mutate each other's items.
    payload = copy.deepcopy(payload)
    base_items = payload.get("items") or []
    items = [item for item in base_items if _item_matches_refine(item, refine)]
    # "대출 가능만": the stored answer without books every library reported out.
    lendable = [item for item in items if lendable_or_unknown(item)]
    all_items = items
    if loan:
        items = lendable
    _attach_live_detail_urls(items)
    page = items[offset: offset + limit]
    if keep_keys:
        # Books already on screen from the early answer get their full data
        # even when they rank below this page. "page_size" stays the page.
        on_page = {item.get("group_key") for item in page}
        page = page + [item for item in items[offset + limit:]
                       if ({item.get("group_key")} | set(item.get("group_aliases") or [])) & set(keep_keys)
                       and item.get("group_key") not in on_page]
    return {
        **payload,
        # "total" stays the whole search; a loan=1 page's own length is loan_total.
        "total": len(all_items),
        "page_size": min(limit, max(0, len(items) - offset)),
        "items": page,
        "loan_total": len(lendable),
        "filters": _filters_from_items(all_items),
        "meta": {**payload.get("meta", {}), "cache_hit": cache_hit, "refine": bool((refine or "").strip()),
                 "loan": bool(loan)},
    }


def _pending_libraries(codes) -> list[dict]:
    """Libraries still answering, for "도서관 N곳 확인 중" / "강남 확인 중"."""
    return [{"code": code, "short": LIBRARY_SHORT.get(code, code), "name": library_notice_name(code)}
            for code in sorted(set(codes), key=list(LIBRARIES).index)]


def _closest_first(items: list, query: str, field: str) -> list:
    """Title and author searched together (12-23). Within each part below, the order stays by
    how many libraries hold the book:
      first  books with exactly the searched title, and books by exactly the searched author, when
             they are held by at least half as many libraries as the most held book whose title
             matches the search (for the author: their most held book); with no such title,
             the author's books go first
      then   every other book
      last   books that hold the search only inside a longer author name ('토지': 한국토지주택공사)
    Books held by as many libraries in the same part: a title without a bracketed lead
    ('(만화)', '(청소년 필독)') first."""
    if field != "title_author" or not query:
        return items
    from live_search.ranking import exact_author, exact_title, match_rank, only_in_an_author_name

    def held(item):
        return int((item.get("counts") or {}).get("total") or len(item.get("libraries") or []))
    most = max([held(item) for item in items
                if match_rank(query, "title", item.get("title") or "", item.get("author") or "")[0] <= 3] or [0])
    by_author = [held(item) for item in items if exact_author(query, item.get("author") or "")]
    author_first = bool(by_author) and max(by_author) * 2 >= most

    def part(item):
        title, author = item.get("title") or "", item.get("author") or ""
        if (author_first and exact_author(query, author)) or (exact_title(query, title) and held(item) * 2 >= most):
            first = 0
        else:
            first = 2 if only_in_an_author_name(query, title, author) else 1
        return first, -held(item), title.lstrip().startswith(("(", "["))
    return sorted(items, key=part)


def _early_page(raw_results: list, refine: str, limit: int, pending=(), stage: str = "early",
                query: str = "", field: str = "title_author") -> dict:
    """First page of what has arrived so far. Never cached: counts are
    incomplete, and its detail links are replaced by the full answer's."""
    merged = _closest_first(merge_live_results(raw_results), query, field)
    items = [item for item in merged if _item_matches_refine(item, refine)]
    page = items[:limit]
    for item in page:
        key = _detail_cache_key(item)
        params = {"key": key, "title": item.get("title") or ""}
        if item.get("author"):
            params["author"] = item.get("author") or ""
        if item.get("publisher"):
            params["publisher"] = item.get("publisher") or ""
        item["live_detail_key"] = key
        item["live_detail_url"] = f"/live_book?{urlencode(params)}"
        item["counts_partial"] = True
        item["counts_partial_reasons"] = ["deadline"]
    return {"stage": stage, "items": page, "pending": _pending_libraries(pending),
            "meta": {"mode": "live", "early": True}, "not_held": notice_for(query, field, merged)}


def _connector_for_library(code: str, cfg: dict):
    special_factory = SPECIAL_CONNECTOR_FACTORIES.get(code)
    if special_factory:
        return special_factory()
    factory = CONNECTOR_FACTORIES.get(cfg.get("platform"))
    if not factory:
        return None
    return factory()


def _library_may_match_providers(code: str, cfg: dict, provider_labels: list[str]) -> bool:
    if not provider_labels:
        return True
    # Public and mixed-library connectors can include multiple providers. Only
    # prune the ordinary connectors whose result platform is fixed by config.
    if code in SPECIAL_CONNECTOR_FACTORIES or cfg.get("platform") in {"Mixed", "Unknown"}:
        return True
    return _provider_allows_result(provider_labels, {"platform": cfg.get("platform"), "library_code": code})


def _search_libraries(query: str, field: str, library_codes: list[str], provider_labels: list[str],
                      *, deadline: float | None = None, on_early=None) -> tuple[list, list[dict]]:
    if not library_codes:
        return [], []

    results = []
    errors = []
    tasks = []
    for code in library_codes:
        cfg = live_config(code)
        if not _library_may_match_providers(code, cfg, provider_labels):
            continue
        cfg["short_name"] = LIBRARY_SHORT.get(code, cfg.get("library_name") or code)
        connector = _connector_for_library(code, cfg)
        if not connector:
            continue
        tasks.append((code, cfg, connector))

    if not tasks:
        return [], [{"platform": "all", "platforms": [], "elapsed_ms": 0, "errors": [], "error_count": 0,
                     "searched_libraries": 0, "successful_libraries": 0}]

    max_workers = max(1, min(LIVE_SEARCH_MAX_WORKERS, len(tasks)))
    started = time.monotonic()
    fanout_deadline = started + LIVE_SEARCH_TOTAL_TIMEOUT
    if deadline is not None:
        _remaining_budget(deadline)
        fanout_deadline = min(fanout_deadline, deadline)

    executor = ThreadPoolExecutor(max_workers=max_workers)
    futures = {}
    handled = set()

    timings = {}
    submitted = {}
    incomplete = []  # answered with part of their list (later pages ran out of time)
    # Books a library already has while it still waits (title books while its author answer is
    # on its way), for the early pages only: replaced by the library's answer, never added to it.
    parts, parts_lock = {}, threading.Lock()

    def search_one(code, connector, *args):
        if on_early is None:
            return connector.search_library(code, *args)

        def keep_part(books):
            with parts_lock:
                if code not in finished:
                    parts[code] = list(books)
        send_parts_to(keep_part)
        try:
            return connector.search_library(code, *args)
        finally:
            send_parts_to(None)

    finished = set()

    def matching(books):
        return [book for book in books
                if _provider_allows_result(provider_labels, book) and _result_matches_query(query, field, book)]

    def snapshot():
        with parts_lock:
            waiting = [book for code, books in parts.items() if code not in finished for book in books]
        return list(results) + matching(waiting)

    def collect(future):
        code, platform = futures[future]
        handled.add(future)
        with parts_lock:
            finished.add(code)
            parts.pop(code, None)
        now = time.monotonic()
        timings[code] = int((now - started) * 1000)
        try:
            library_results = future.result()
        except Exception as exc:
            # A short caller budget (detail lookups) can time out a healthy
            # library; only full-budget searches may open the breaker.
            if deadline is None and _library_wide_failure(exc):
                # Server age and this library's own time, never the query or URL.
                timing = (f"uptime_s={int(_server_uptime(now))} "
                          f"elapsed_ms={int((now - submitted.get(future, started)) * 1000)}")
                if _breaker_warming_up(now):
                    log_line(f"[live_search breaker] failure not counted (warmup) library={code} "
                             f"kind={_failure_kind(exc)} {timing}")
                else:
                    _breaker_record(code, False)
                    log_line(f"[live_search breaker] failure counted library={code} kind={_failure_kind(exc)} {timing}")
            kind = _public_error(exc)
            note = getattr(exc, "log_note", "")
            log_line(f"[live_search error] library={code} kind={kind} detail={_log_detail(exc)}"
                     + (f" {note}" if note else ""))
            errors.append({"library_code": code, "platform": platform, "error": kind})
            return
        _breaker_record(code, True)
        if getattr(library_results, "incomplete", False):
            incomplete.append(code)
            # How many parts were left out and why, for the server log only: no query, no address.
            missing = getattr(library_results, "missing", None)
            if missing:
                reasons = ",".join(f"{kind}:{count}" for kind, count in sorted(missing.items()))
                note = getattr(library_results, "log_note", "")
                log_line(f"[live_search partial] library={code} missing={sum(missing.values())} reasons={reasons}"
                         + (f" {note}" if note else ""))
        for result in library_results:
            if _provider_allows_result(provider_labels, result) and _result_matches_query(query, field, result):
                results.append(result)

    try:
        for code, cfg, connector in tasks:
            if _breaker_skip(code):
                errors.append({"library_code": code, "platform": cfg.get("platform") or "",
                               "error": LIBRARY_UNAVAILABLE_ERROR})
                continue
            remaining = fanout_deadline - time.monotonic()
            if remaining <= 0:
                errors.append({"library_code": code, "platform": cfg.get("platform") or "",
                               "error": "search_timeout"})
                continue
            library_timeout = float(cfg.get("live_timeout") or LIVE_SEARCH_LIBRARY_TIMEOUT)
            future = executor.submit(
                search_one,
                code,
                connector,
                cfg,
                query,
                field,
                LIVE_SEARCH_PER_LIBRARY_LIMIT,
                min(library_timeout, remaining) if deadline is not None else library_timeout,
            )
            futures[future] = (code, cfg.get("platform") or getattr(connector, "platform", ""))
            submitted[future] = time.monotonic()

        if on_early is None:
            for future in as_completed(futures, timeout=max(0, fanout_deadline - time.monotonic())):
                collect(future)
        else:
            # Same fan-out, but once LIVE_SEARCH_EARLY_AFTER_SEC has passed and
            # at least one result is in while libraries are still pending, hand
            # a snapshot to on_early once. Library timeouts do not change.
            pending = set(futures)
            early_at = started + LIVE_SEARCH_EARLY_AFTER_SEC
            early_sent = False
            while pending:
                now = time.monotonic()
                left = fanout_deadline - now
                if left <= 0:
                    raise TimeoutError()
                timeout = left if early_sent or now >= early_at else min(left, early_at - now)
                done, pending = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
                for future in done:
                    collect(future)
                # The early page goes once the mark has passed; after it, one
                # short update each time a library answers while others still run.
                arrived = snapshot() if pending else []
                if pending and arrived and (done if early_sent else time.monotonic() >= early_at):
                    early_sent = True
                    try:
                        on_early(arrived, [futures[future][0] for future in pending])
                    except Exception as exc:  # an early preview must never break the search
                        log_line(f"[live_search early warning] {exc}")
    except TimeoutError:
        for future, (code, platform) in futures.items():
            if future in handled:
                continue
            if future.done():
                collect(future)
            else:
                future.cancel()
                errors.append({"library_code": code, "platform": platform, "error": "search_timeout"})
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    platforms = sorted({cfg.get("platform") or "Unknown" for _code, cfg, _connector in tasks})
    unavailable = _failure_codes(
        error["library_code"] for error in errors if error.get("error") == LIBRARY_UNAVAILABLE_ERROR)
    return results, [{"platform": "all", "platforms": platforms, "elapsed_ms": elapsed_ms, "errors": errors[:10],
                     "unavailable_libraries": unavailable,
                     # Slowest finished libraries, to locate fan-out bottlenecks.
                     "slowest_libraries": [
                         {"library_code": code, "elapsed_ms": ms}
                         for code, ms in sorted(timings.items(), key=lambda item: item[1], reverse=True)[:3]],
                     "incomplete_libraries": _failure_codes(incomplete),
                     "error_count": len(errors), "failed_libraries": [error["library_code"] for error in errors],
                     "searched_libraries": len(tasks), "successful_libraries": len(tasks) - len(errors)}]


def _search_payload(query: str, field: str, providers: list[str], libraries: list[str],
                    *, deadline: float | None = None, on_early=None) -> dict:
    library_codes = _selected_library_codes(libraries)
    if deadline is None and on_early is not None:
        raw_results, diagnostics = _search_libraries(query, field, library_codes, providers, on_early=on_early)
    elif deadline is None:
        raw_results, diagnostics = _search_libraries(query, field, library_codes, providers)
    else:
        raw_results, diagnostics = _search_libraries(query, field, library_codes, providers, deadline=deadline)
    merged_items = _closest_first(merge_live_results(raw_results), query, field)
    incomplete = _incomplete_codes(diagnostics)
    partial = bool(incomplete) or any(
        diagnostic.get("error_count") or diagnostic.get("errors") for diagnostic in diagnostics)
    scope_limited = bool(providers or libraries)
    meta = {
        "mode": "live",
        "cache_hit": False,
        "partial": partial,
        "scope_limited": scope_limited,
        "connectors": sorted({platform for diagnostic in diagnostics for platform in diagnostic.get("platforms", [])}),
        "searched_libraries": sum(diagnostic.get("searched_libraries", len(library_codes)) for diagnostic in diagnostics),
        "successful_libraries": sum(diagnostic.get("successful_libraries", 0) for diagnostic in diagnostics),
        "failed_libraries": _failure_codes(code for diagnostic in diagnostics for code in diagnostic.get("failed_libraries", [])),
        "unavailable_libraries": _unavailable_codes(diagnostics),
        # Answered, but with only part of their list: shown books are real, the count is not final.
        "incomplete_libraries": incomplete,
        "diagnostics": diagnostics,
    }
    meta["unavailable_library_names"] = [
        library_notice_name(code)
        for code in meta["unavailable_libraries"]
    ]
    # Libraries that really failed this time (not the known-unreachable ones), named the same way.
    known_gaps = set(meta["unavailable_libraries"])
    meta["incomplete_library_names"] = [library_notice_name(code) for code in meta["incomplete_libraries"]]
    meta["failed_library_names"] = [
        library_notice_name(code)
        for code in meta["failed_libraries"] if code not in known_gaps
    ]
    for item in merged_items:
        item.update(counts_partial_provenance(query, item, meta))
    return {
        "total": len(merged_items),
        "items": merged_items,
        "filters": _filters_from_items(merged_items),
        "meta": meta,
    }


def live_search(
    query: str,
    field: str,
    providers_raw: str = "",
    libraries_raw: str = "",
    limit: int = 20,
    offset: int = 0,
    refine: str = "",
    *,
    deadline: float | None = None,
    on_early=None,
    loan: bool = False,
):
    """on_early, if given, receives one early page (see _early_page) while a
    fresh full-budget search is still waiting on slow libraries, then a
    "progress" page each time another library answers before the last one."""
    query = (query or "").strip()
    field = field if field in {"title_author", "title", "author", "publisher"} else "title_author"
    providers = _split_csv(providers_raw)
    libraries = _split_csv(libraries_raw)
    limit = max(1, min(int(limit or 20), 100))
    offset = max(0, int(offset or 0))

    if not query:
        return {"total": 0, "items": [], "filters": {"providers": [], "libraries": []}, "meta": {"mode": "live"}}

    def answer(payload, cache_hit, **kwargs):
        # The not-held note is decided on the whole answer, not this page or the 결과 내 재검색 slice.
        response = _slice_response(payload, refine, limit, offset, cache_hit, loan=loan, **kwargs)
        response["not_held"] = notice_for(query, field, payload.get("items"))
        return response

    cache_key = _cache_key(query, field, providers, libraries)
    cached = _CACHE.get(cache_key)
    if cached:
        return answer(cached, True)

    with _INFLIGHT_LOCK:
        # A preceding request may have populated the cache after the first read.
        cached = _CACHE.get(cache_key)
        if cached:
            return answer(cached, True)
        if deadline is not None:
            _remaining_budget(deadline)
        # Budgeted work can join normal work, but a normal request must not
        # inherit a shorter caller's fanout or deadline.
        flight_key = cache_key
        future = _INFLIGHT.get(flight_key)
        if future is None and deadline is not None:
            flight_key = (cache_key, "budgeted")
            future = _INFLIGHT.get(flight_key)
        leader = future is None
        if leader:
            future = Future()
            _INFLIGHT[flight_key] = future

    if not leader:
        wait_seconds = max(1, LIVE_SEARCH_TOTAL_TIMEOUT) + 2
        if deadline is not None:
            wait_seconds = min(wait_seconds, _remaining_budget(deadline))
        try:
            payload = future.result(timeout=wait_seconds)
        except TimeoutError as exc:
            if deadline is not None:
                raise LiveSearchDeadlineExceeded("live_search_deadline_exceeded") from exc
            raise
        return answer(payload, False)

    early_keys = set()

    def send_early(raw, pending=()):
        # The first page is "early"; later lines ("progress") carry the same
        # page as it grows and the libraries still answering.
        page = _early_page(raw, refine, limit, pending, "progress" if early_keys else "early", query, field)
        if page["items"]:
            early_keys.update(item.get("group_key") for item in page["items"])
            on_early(page)

    try:
        if deadline is None and on_early is not None:
            payload = _search_payload(query, field, providers, libraries, on_early=send_early)
        elif deadline is None:
            payload = _search_payload(query, field, providers, libraries)
        else:
            payload = _search_payload(query, field, providers, libraries, deadline=deadline)
        meta = payload["meta"]
        # A library that sent only part of its list may send all of it next time: never a known gap.
        only_known_gaps = bool(meta["failed_libraries"]) and set(meta["failed_libraries"]) <= set(
            meta.get("unavailable_libraries") or []) and not meta.get("incomplete_libraries")
        if not meta["partial"] or (only_known_gaps and deadline is None):
            # Skipped libraries stay skipped for the breaker cooldown, so the
            # rest of the answer is as complete as a fresh search would be.
            # Keep a known-gap answer only while those libraries stay skipped.
            _CACHE.set(cache_key, payload, ttl_seconds=max(1.0, min(
                LIVE_SEARCH_TTL_SEC, _breaker_remaining(meta["unavailable_libraries"])))
                       if only_known_gaps else None)
        elif payload["items"] and deadline is None:
            _CACHE.set(cache_key, payload, ttl_seconds=LIVE_SEARCH_PARTIAL_TTL_SEC)
        future.set_result(payload)
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _INFLIGHT_LOCK:
            if _INFLIGHT.get(flight_key) is future:
                _INFLIGHT.pop(flight_key, None)
    return answer(payload, False, keep_keys=early_keys)


_seed_known_unavailable()
