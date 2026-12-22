from __future__ import annotations

import copy
import json
import os
import queue
import threading
import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlencode

from flask import Blueprint, Response, jsonify, render_template, request

from config import library_notice_name

from live_search.normalizer import (
    author_names,
    normalize_author,
    normalize_text,
    normalize_title_for_group,
    title_volume,
    volumes_differ,
    result_group_key,
)
from live_search.service import (
    COUNTS_PARTIAL_REASONS,
    LiveSearchDeadlineExceeded,
    counts_partial_provenance,
    get_cached_live_detail,
    live_search,
    log_line,
    log_lines_to,
    set_cached_live_detail,
)
from seo_books import record_search_results


live_search_bp = Blueprint("live_search", __name__)
LIVE_DETAIL_TOTAL_TIMEOUT = max(0.1, float(os.environ.get("LIVE_DETAIL_TOTAL_TIMEOUT", "8")))


def _attach_summary_urls(payload: dict, query: str) -> dict:
    for item in payload.get("items") or []:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        item.update(counts_partial_provenance(query, item, payload.get("meta")))
        needs_hydration = item["counts_partial"]
        if not needs_hydration:
            item.pop("summary_url", None)
            continue
        item.pop("summary_url", None)
        set_cached_live_detail(item.get("live_detail_key"), item)
    return payload


@live_search_bp.route("/api/live_search")
def api_live_search():
    query = (request.args.get("query") or "").strip()
    if not query:
        return jsonify({"total": 0, "items": [], "filters": {"providers": [], "libraries": []}})

    try:
        limit = int(request.args.get("limit", "20"))
    except ValueError:
        limit = 20
    try:
        offset = int(request.args.get("offset", "0"))
    except ValueError:
        offset = 0

    search_args = dict(
        query=query,
        field=(request.args.get("field") or "title_author").strip(),
        providers_raw=(request.args.get("providers") or "").strip(),
        libraries_raw=(request.args.get("libraries") or "").strip(),
        limit=limit,
        offset=offset,
        refine=(request.args.get("refine") or "").strip(),
    )
    if request.args.get("stream") == "1" and offset == 0:
        # The streamed first search always carries every book; the page hides
        # loaned ones itself so cards already shown never move.
        return _stream_live_search(search_args)
    # "대출 가능만" on '더 보기': pages of the stored answer without loaned books.
    if request.args.get("loan") == "1":
        search_args["loan"] = True
    try:
        return jsonify(_full_search_payload(search_args))
    except Exception as exc:
        print(f"[live_search error] {exc}")
        print(traceback.format_exc())
        return jsonify({"error": "실시간 검색 처리 오류 발생", "total": 0, "items": []}), 502


def _full_search_payload(search_args: dict, on_early=None) -> dict:
    if on_early is None:
        payload = live_search(**search_args)
    else:
        payload = live_search(**search_args, on_early=on_early)
    payload = _attach_summary_urls(payload, search_args["query"])
    try:
        record_search_results(search_args["query"], payload)
    except Exception as exc:
        log_line(f"[seo capture warning] {exc}")
    return payload


def _stream_live_search(search_args: dict):
    """Newline-delimited JSON: at most one {"stage": "early"} line while slow
    libraries are pending, a {"stage": "progress"} line each time one more of
    them answers (same page shape, plus "pending" libraries), then one
    {"stage": "final"} line that is exactly the regular response (or
    {"stage": "final", "error": ...})."""
    lines = queue.Queue()

    def run():
        # Log lines go through the queue and are printed by generate(), which
        # runs on the request thread; they are never sent to the browser.
        with log_lines_to(lambda text: lines.put({"stage": "log", "line": text})):
            try:
                payload = _full_search_payload(search_args, on_early=lambda early: lines.put(early))
                lines.put({"stage": "final", **payload})
            except Exception as exc:
                log_line(f"[live_search error] {exc}")
                log_line(traceback.format_exc().rstrip())
                lines.put({"stage": "final", "error": "실시간 검색 처리 오류 발생", "total": 0, "items": []})

    threading.Thread(target=run, daemon=True).start()

    def generate():
        while True:
            line = lines.get()
            if line.get("stage") == "log":
                print(line["line"], flush=True)
                continue
            yield json.dumps(line, ensure_ascii=False) + "\n"
            if line.get("stage") == "final":
                return

    return Response(generate(), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _match_score(target: dict, item: dict) -> int:
    target_title = normalize_text(target.get("title"))
    item_title = normalize_text(item.get("title"))
    target_author = normalize_text(target.get("author"))
    item_author = normalize_text(item.get("author"))
    target_publisher = normalize_text(target.get("publisher"))
    item_publisher = normalize_text(item.get("publisher"))

    score = 0
    if target_title and item_title:
        if target_title == item_title:
            score += 100
        elif target_title in item_title or item_title in target_title:
            score += 70
    if target_author and item_author:
        if target_author == item_author:
            score += 40
        elif target_author in item_author or item_author in target_author:
            score += 20
    if target_publisher and item_publisher:
        if target_publisher == item_publisher:
            score += 20
        elif target_publisher in item_publisher or item_publisher in target_publisher:
            score += 10
    return score


_BRACKETED_TITLE_RE = re.compile(r"(\([^)]*\)|\[[^\]]*\])")
_LIVE_DETAIL_COMPLETE_KEY = "_live_detail_complete"


def _collapse_spaces(value: str) -> str:
    return " ".join(str(value or "").split())


def _title_family_key(book: dict) -> str:
    return normalize_title_for_group(book.get("title"))


def _author_key(book: dict) -> str:
    return normalize_author(book.get("author"))


def _authors_compatible(target: dict, item: dict) -> bool:
    target_author = _author_key(target)
    item_author = _author_key(item)
    if not target_author or not item_author:
        return False
    if target_author == item_author:
        return True
    # A coauthor card ('최재천' / '장하준, 최재천, …') is the same book as on the list.
    if target_author in author_names(item.get("author")) or item_author in author_names(target.get("author")):
        return True
    return (
        min(len(target_author), len(item_author)) >= 3
        and (target_author in item_author or item_author in target_author)
    )


def _same_book_family_with_author(target: dict, item: dict) -> bool:
    target_title = _title_family_key(target)
    item_title = _title_family_key(item)
    return bool(target_title and item_title and target_title == item_title and _authors_compatible(target, item))


def _publishers_compatible(target: dict, item: dict) -> bool:
    target_publisher = normalize_text(target.get("publisher"))
    item_publisher = normalize_text(item.get("publisher"))
    if not target_publisher or not item_publisher:
        return True
    if target_publisher == item_publisher:
        return True
    return (
        min(len(target_publisher), len(item_publisher)) >= 3
        and (target_publisher in item_publisher or item_publisher in target_publisher)
    )


class LiveVolumesOnly(LookupError):
    """The libraries hold this title only as numbered volumes, and the reader named none."""


def _same_work_other_volume(target: dict, item: dict) -> bool:
    return (bool(title_volume(target.get("title"), item.get("title")))
            and (not _author_key(target) or _authors_compatible(target, item)))


def _safe_loose_detail_match(target: dict, item: dict) -> bool:
    if volumes_differ(target.get("title"), item.get("title")):
        return False
    if _match_score(target, item) < 70:
        return False
    if _author_key(target) and not _authors_compatible(target, item):
        return False
    return _publishers_compatible(target, item)


def _add_title_candidate(candidates: list[str], value: str):
    title = _collapse_spaces(value)
    if title and title not in candidates:
        candidates.append(title)


def _title_search_candidates(title: str) -> list[str]:
    candidates = []
    _add_title_candidate(candidates, title)

    family_key = normalize_title_for_group(title)
    text = str(title or "").strip()
    for separator in (":", "：", " - ", "-"):
        left, found, _right = text.partition(separator)
        if found and normalize_title_for_group(left) == family_key:
            _add_title_candidate(candidates, left)

    without_brackets = _collapse_spaces(_BRACKETED_TITLE_RE.sub(" ", text))
    if without_brackets and normalize_title_for_group(without_brackets) == family_key:
        _add_title_candidate(candidates, without_brackets)

    bare = _bare_title(title)
    if bare:
        _add_title_candidate(candidates, bare)

    return candidates


def _bare_title(title: str) -> str:
    """The title without bracket and subtitle, when it is still the same book family. It is what people
    search: library search boxes often answer nothing for the long full title (12-18: '어린 왕자 (한글판
    영문판 세트) : …' found 1 library, '어린 왕자' 13)."""
    family_key = normalize_title_for_group(title)
    without_brackets = _collapse_spaces(_BRACKETED_TITLE_RE.sub(" ", str(title or "").strip()))
    for separator in (":", "：", " - ", "-"):
        left, found, _right = without_brackets.partition(separator)
        if found and normalize_title_for_group(left) == family_key:
            return _collapse_spaces(left)
    return ""


def _status_kind(lib: dict) -> str:
    platform = lib.get("platform_code") or ""
    code = lib.get("code") or ""
    if platform == "Kyobo_New":
        return "kyobo"
    if platform == "Kyobo" or code == "dobong":
        return "dobong"
    if platform == "YES24":
        return "yes24"
    if platform == "Bookcube":
        return "bookcube"
    if code == "gangnam" or platform == "Gangnam":
        return "gangnam"
    if code == "eunpyeong" or platform == "Eunpyeong":
        return "eunpyeong"
    if code == "seoul" or platform == "SeoulLibrary":
        return "seoul"
    if code in {"sen_owned", "sen_subs"} or platform == "SeoulEducation":
        return "sen"
    return ""


STATUS_REQUIRED_FIELDS = {
    "kyobo": ("code", "brcd"),
    "dobong": ("brcd",),
    "yes24": ("code", "goods_id"),
    "bookcube": ("code", "content_id"),
    "gangnam": ("content_id",),
    "eunpyeong": ("content_id",),
    "seoul": ("content_id",),
    "sen": ("code", "content_id"),
}


def _status_supported(lib: dict) -> bool:
    if lib.get("service_type") == "Subscription":
        return False
    kind = lib.get("status_kind") or _status_kind(lib)
    required = STATUS_REQUIRED_FIELDS.get(kind)
    return bool(required and all((lib.get(field) or "").strip() for field in required))


def _status_label(lib: dict) -> str:
    if lib.get("service_type") == "Subscription":
        return "구독형"
    if _status_supported(lib):
        return ""
    return "확인 필요"


def _group_label(lib: dict) -> str:
    kind = lib.get("status_kind") or _status_kind(lib)
    if kind in {"kyobo", "dobong"}:
        return "교보"
    if kind == "yes24":
        return "YES24"
    return "기타"


GROUP_ORDER = {
    "교보": 0,
    "YES24": 1,
    "기타": 2,
}


def _decorate_live_book(book: dict | None):
    if not book:
        return None
    groups = []
    grouped = {}
    for lib in book.get("libraries") or []:
        lib["status_kind"] = _status_kind(lib)
        lib["status_supported"] = _status_supported(lib)
        lib["status_label"] = _status_label(lib)
        label = _group_label(lib)
        if label not in grouped:
            grouped[label] = {"label": label, "libraries": [], "pending_status_count": 0}
            groups.append(grouped[label])
        grouped[label]["libraries"].append(lib)
        if lib["status_supported"]:
            grouped[label]["pending_status_count"] += 1
    groups.sort(key=lambda group: GROUP_ORDER.get(group.get("label"), 99))
    book["library_groups"] = groups
    return book


def _library_count(book: dict | None) -> int:
    if not book:
        return 0
    try:
        return int((book.get("counts") or {}).get("total") or 0)
    except Exception:
        return len(book.get("libraries") or [])


def _copy_live_book(book: dict | None, complete: bool):
    if not book:
        return None
    copied = copy.deepcopy(book)
    copied.update(counts_partial_provenance("", copied))
    copied[_LIVE_DETAIL_COMPLETE_KEY] = bool(complete)
    return copied


def _is_complete_fallback(book: dict | None) -> bool:
    return bool(book and not counts_partial_provenance("", book)["counts_partial"])


def _pop_live_detail_complete(book: dict) -> bool:
    if _LIVE_DETAIL_COMPLETE_KEY in book:
        return bool(book.pop(_LIVE_DETAIL_COMPLETE_KEY))
    return not bool(book.get("counts_partial"))


def _find_complete_live_book(target: dict, fallback: dict | None = None):
    if not target.get("title"):
        return _copy_live_book(fallback, _is_complete_fallback(fallback))
    if fallback and not (
        _same_book_family_with_author(target, fallback) or _safe_loose_detail_match(target, fallback)
    ):
        fallback = None
    candidates = []
    deadline = time.monotonic() + LIVE_DETAIL_TOTAL_TIMEOUT
    budget_exhausted = False
    search_incomplete = False
    queries = _title_search_candidates(target["title"])
    # A /books page of one volume also searches the work's own title (work=토지 for '토지 15').
    work = _collapse_spaces(target.get("work"))
    if work and title_volume(work, target["title"]) and work not in queries:
        queries.append(work)
    bare = _bare_title(target["title"])
    # The search page's own card key (title | author): the book page counts the same card.
    target_key = result_group_key(target) if target.get("author") else ""
    # The author part, without the publisher a team's key carries ('편집부@다락원').
    target_author_key = target_key.split("|", 1)[1].split("@", 1)[0] if target_key.startswith("meta:") and "|" in target_key else ""

    def search_title(query):
        # A bare title like '어린 왕자' finds 100+ books and only the first 100 come back: narrowing that
        # answer to the card's author keeps this card from falling off the end.
        refine = target_author_key if (bare and query == _collapse_spaces(bare)) or query == work else ""
        try:
            return live_search(
                query=query,
                field="title",
                providers_raw="",
                libraries_raw="",
                limit=100,
                offset=0,
                deadline=deadline,
                refine=refine,
            )
        except LiveSearchDeadlineExceeded:
            return None

    # All title candidates run at once under the one budget, so adding a candidate does not add its time.
    with ThreadPoolExecutor(max_workers=max(1, len(queries))) as pool:
        payloads = list(pool.map(search_title, queries))
    for query, payload in zip(queries, payloads):
        if payload is None:
            budget_exhausted = True
            continue
        meta = payload.get("meta") or {}
        search_complete = not counts_partial_provenance("", {}, meta)["counts_partial"]
        search_incomplete = search_incomplete or not search_complete
        for item in payload.get("items") or []:
            candidate = copy.deepcopy(item)
            candidate.update(counts_partial_provenance(query, candidate, meta))
            candidates.append((candidate, search_complete and not candidate["counts_partial"]))
        if not search_complete and time.monotonic() >= deadline:
            budget_exhausted = True

    def finish(book, complete):
        usable = bool(book and (book.get("libraries") or _library_count(book)))
        if not usable:
            if budget_exhausted:
                raise LiveSearchDeadlineExceeded("live_detail_deadline_exceeded")
            if search_incomplete:
                raise RuntimeError("live_detail_search_incomplete")
        copied = _copy_live_book(book, complete and not budget_exhausted)
        if copied and budget_exhausted:
            reasons = set(copied["counts_partial_reasons"]) | {"deadline"}
            copied["counts_partial_reasons"] = [reason for reason in COUNTS_PARTIAL_REASONS if reason in reasons]
            copied["counts_partial"] = True
        return copied

    # First choice: the very card search shows (same title | author key), however many queries found it.
    same_card = [
        (item, complete) for item, complete in candidates
        if target_key and (item.get("group_key") == target_key or target_key in (item.get("group_aliases") or []))
    ]
    if same_card:
        best, complete = max(same_card, key=lambda entry: (_library_count(entry[0]), int(entry[1])))
        return finish(best, complete)

    # Otherwise the closest card of the same edition: the bare-title query also brings other cards of the same
    # work by the same author ('어린 왕자' 열린책들 / 앙투안 드 생텍쥐페리), which are not this book.
    def same_edition(item):
        return (_same_book_family_with_author(target, item) and _publishers_compatible(target, item)
                and not volumes_differ(target.get("title"), item.get("title")))

    family_matches = [(item, complete) for item, complete in candidates if same_edition(item)]
    if fallback and same_edition(fallback):
        family_matches.append((fallback, _is_complete_fallback(fallback)))
    if family_matches:
        best, complete = max(
            family_matches,
            key=lambda entry: (_library_count(entry[0]), int(entry[1]), _match_score(target, entry[0])),
        )
        return finish(best, complete)

    ranked = sorted(
        [(item, complete) for item, complete in candidates if _safe_loose_detail_match(target, item)],
        key=lambda entry: _match_score(target, entry[0]),
        reverse=True,
    )
    best, complete = ranked[0] if ranked else (None, False)
    if not best:
        if not fallback and any(_same_work_other_volume(target, item) for item, _complete in candidates):
            raise LiveVolumesOnly(target["title"])
        return finish(fallback, _is_complete_fallback(fallback))
    if fallback and _library_count(fallback) > _library_count(best) and _same_book_family_with_author(target, fallback):
        return finish(fallback, _is_complete_fallback(fallback))
    return finish(best, complete)


def _detail_hydrate_url(cache_key: str, target: dict, fallback: dict | None = None) -> str:
    params = {}
    if cache_key:
        params["key"] = cache_key
    title = (target.get("title") or "").strip() or ((fallback or {}).get("title") or "")
    author = (target.get("author") or "").strip() or ((fallback or {}).get("author") or "")
    publisher = (target.get("publisher") or "").strip() or ((fallback or {}).get("publisher") or "")
    if title:
        params["title"] = title
    if author:
        params["author"] = author
    if publisher:
        params["publisher"] = publisher
    return f"/api/live_book_detail?{urlencode(params)}" if params.get("title") else ""


def _placeholder_live_book(target: dict) -> dict | None:
    title = (target.get("title") or "").strip()
    if not title:
        return None
    return {
        "title": title,
        "author": (target.get("author") or "").strip(),
        "publisher": (target.get("publisher") or "").strip(),
        "image_url": "",
        "counts": {"kyobo": 0, "yes24": 0, "other": 0, "total": 0},
        "libraries": [],
        "counts_partial": True,
        "counts_partial_reasons": [],
        "failed_libraries": [],
    }


@live_search_bp.route("/api/live_book_summary")
def api_live_book_summary():
    cache_key = (request.args.get("key") or "").strip()
    fallback = get_cached_live_detail(cache_key)
    target = {
        "title": (request.args.get("title") or "").strip() or ((fallback or {}).get("title") or ""),
        "author": (request.args.get("author") or "").strip() or ((fallback or {}).get("author") or ""),
        "publisher": (request.args.get("publisher") or "").strip() or ((fallback or {}).get("publisher") or ""),
    }
    if not target["title"]:
        return jsonify({"error": "도서 정보가 부족해요."}), 400

    try:
        book = _find_complete_live_book(target, fallback)
        if not book:
            return jsonify({"error": "실시간 상세 정보를 찾지 못했어요."}), 404
        return jsonify(
            {
                "title": book.get("title") or "",
                "author": book.get("author") or "",
                "publisher": book.get("publisher") or "",
                "counts": book.get("counts") or {},
                "counts_partial": not _pop_live_detail_complete(book),
                "counts_partial_reasons": book.get("counts_partial_reasons") or [],
                "failed_libraries": book.get("failed_libraries") or [],
                "live_detail_url": book.get("live_detail_url") or "",
                "live_detail_key": book.get("live_detail_key") or "",
            }
        )
    except LiveVolumesOnly:
        return jsonify({"error": "이 책은 권별로 나뉘어 있어요.", "volumes_only": True}), 404
    except Exception as exc:
        print(f"[live_book_summary error] {exc}")
        print(traceback.format_exc())
        return jsonify({"error": "실시간 요약 조회 중 오류가 생겼어요."}), 502


def _unavailable_library_names(book: dict) -> list[str]:
    """Short names of libraries skipped as temporarily unreachable for this answer."""
    if "library_unavailable" not in (book.get("counts_partial_reasons") or []):
        return []
    return [
        library_notice_name(code)
        for code in book.get("failed_libraries") or [] if isinstance(code, str)
    ]


@live_search_bp.route("/api/live_book_detail")
def api_live_book_detail():
    cache_key = (request.args.get("key") or "").strip()
    fallback = get_cached_live_detail(cache_key)
    target = {
        "title": (request.args.get("title") or "").strip() or ((fallback or {}).get("title") or ""),
        "author": (request.args.get("author") or "").strip() or ((fallback or {}).get("author") or ""),
        "publisher": (request.args.get("publisher") or "").strip() or ((fallback or {}).get("publisher") or ""),
    }
    target["work"] = (request.args.get("work") or "").strip()[:160]
    if not target["title"]:
        return jsonify({"error": "도서 정보가 부족해요."}), 400

    try:
        book = _find_complete_live_book(target, fallback)
        if not book:
            return jsonify({"error": "실시간 상세 정보를 찾지 못했어요."}), 404
        book["counts_partial"] = not _pop_live_detail_complete(book)
        if cache_key:
            set_cached_live_detail(cache_key, book)
        decorated = _decorate_live_book(book)
        response = jsonify(
            {
                "book": {
                    "title": decorated.get("title") or "",
                    "author": decorated.get("author") or "",
                    "publisher": decorated.get("publisher") or "",
                    "edition_count": int(decorated.get("edition_count") or 0),
                    "image_url": decorated.get("image_url") or "",
                    "image_candidates": decorated.get("image_candidates") or [],
                    "counts": decorated.get("counts") or {},
                    "counts_partial": decorated.get("counts_partial", False),
                    "counts_partial_reasons": decorated.get("counts_partial_reasons") or [],
                    "failed_libraries": decorated.get("failed_libraries") or [],
                    "libraries": decorated.get("libraries") or [],
                    "live_detail_key": decorated.get("live_detail_key") or cache_key,
                    "live_detail_url": decorated.get("live_detail_url") or "",
                },
                "groups_html": render_template("partials/live_library_groups.html", book=decorated),
                "counts": decorated.get("counts") or {},
                "counts_partial": decorated.get("counts_partial", False),
                "counts_partial_reasons": decorated.get("counts_partial_reasons") or [],
                "failed_libraries": decorated.get("failed_libraries") or [],
                "unavailable_library_names": _unavailable_library_names(decorated),
                "live_detail_key": decorated.get("live_detail_key") or cache_key,
            }
        )
        # A complete list is kept by the CDN for a minute; one with libraries missing is asked again.
        if not decorated.get("counts_partial"):
            response.headers["Cache-Control"] = "public, max-age=0, s-maxage=60"
        return response
    except LiveVolumesOnly:
        return jsonify({"error": "이 책은 권별로 나뉘어 있어요.", "volumes_only": True}), 404
    except Exception as exc:
        print(f"[live_book_detail error] {exc}")
        print(traceback.format_exc())
        return jsonify({"error": "실시간 상세 조회 중 오류가 생겼어요."}), 502


def _seo_page_meta(title, author):
    """If this book has a /books page, point search engines at it (canonical). Never raises."""
    try:
        from seo_books import find_seo_book

        book = find_seo_book(title, author)
        if not book:
            return {}
        base = (os.environ.get("PUBLIC_BASE_URL") or os.environ.get("SITEMAP_BASE_URL") or request.url_root).rstrip("/")
        return {"canonical_url": f"{base}/books/{quote(book['slug'])}"}
    except Exception as exc:  # the search detail page must render even if this lookup breaks
        print(f"[live_book seo meta skipped] {exc}")
        return {}


@live_search_bp.route("/live_book")
def live_book_page():
    cache_key = (request.args.get("key") or "").strip()
    target = {
        "title": (request.args.get("title") or "").strip(),
        "author": (request.args.get("author") or "").strip(),
        "publisher": (request.args.get("publisher") or "").strip(),
    }

    cached_book = get_cached_live_detail(cache_key)
    if cached_book:
        detail_hydrate_url = ""
        if cached_book.get("counts_partial"):
            detail_hydrate_url = _detail_hydrate_url(cache_key, target, cached_book)
        return render_template(
            "live_book.html",
            book=_decorate_live_book(cached_book),
            error=None,
            detail_hydrate_url=detail_hydrate_url,
            show_topbar=False,
            topbar_desc="",
            active_tab="search",
            **_seo_page_meta(cached_book.get("title") or target["title"], cached_book.get("author") or target["author"]),
        )

    if not target["title"]:
        return render_template(
            "live_book.html",
            book=None,
            error="도서 정보가 부족해요. 다시 검색해 주세요.",
            detail_hydrate_url="",
            show_topbar=False,
            topbar_desc="",
            active_tab="search",
        ), 400

    placeholder = _placeholder_live_book(target)
    return render_template(
        "live_book.html",
        book=_decorate_live_book(placeholder),
        error=None,
        detail_hydrate_url=_detail_hydrate_url("", target, placeholder),
        show_topbar=False,
        topbar_desc="",
        active_tab="search",
        **_seo_page_meta(target["title"], target["author"]),
    )
