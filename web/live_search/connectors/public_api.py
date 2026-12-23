import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

import requests

from live_search.connectors.common import make_session, request_headers, title_fallback_query
from live_search.loan import owned, sen_item_loan, seoul_item_loan
from live_search.host_gate import slot
from live_search.models import IncompleteResults, LiveSearchResult
from live_search.normalizer import normalize_text
from utils.http import get_with_connect_retry


def _json_headers(referer: str) -> dict:
    headers = request_headers(referer)
    headers["Accept"] = "application/json, text/plain, */*"
    return headers


# Eight categories at a time per search, as before (12-23: four made slow answers twice as long).
SEOUL_PARALLEL_CATEGORIES = max(1, int(os.environ.get("SEOUL_PARALLEL_CATEGORIES", "8")))
# One category request waits at most this long, as before; the library's own time (config
# "live_timeout") bounds the whole set, so slow answers come in three waves of eight in time.
SEOUL_REQUEST_TIMEOUT = float(os.environ.get("SEOUL_REQUEST_TIMEOUT", "4.5"))


class SeoulLibraryConnector:
    platform = "SeoulLibrary"
    _categories = None
    _categories_lock = threading.Lock()

    def _fetch_categories(self, session, timeout: float):
        cls = type(self)
        if cls._categories is not None:
            return cls._categories
        with cls._categories_lock:
            if cls._categories is not None:
                return cls._categories
            response = get_with_connect_retry(
                session,
                "https://elib.seoul.go.kr/api/category/main",
                params={"contentType": "EB"},
                headers=_json_headers("https://elib.seoul.go.kr/"),
                read_timeout=timeout,
                verify=False,
            )
            response.raise_for_status()
            data = response.json()
            cls._categories = [
                item.get("categoryNo")
                for item in data.get("ContentDataList", [])
                if item.get("categoryNo")
            ]
            return cls._categories

    def search_library(self, lib_code: str, config: dict, query: str, field: str, limit: int, timeout: float):
        """Every category is asked (the site has no search across categories: an empty category
        answers with a non-JSON page, 2026-12-23). A category that fails or is late is left out
        and the answer says the list is incomplete; only when no category answers does the
        library fail. Nothing is sent after this library's time is up."""
        started = time.monotonic()
        finish_by = started + timeout
        session = make_session()
        categories = self._fetch_categories(session, timeout)
        if not categories:
            return []
        per_category_limit = max(1, min(int(limit or 20), 10))

        def fetch_category(category_no: str):
            # Waiting for one of this server's request slots comes out of the same time.
            with slot(lib_code, config, finish_by) as left:
                budget = SEOUL_REQUEST_TIMEOUT if left is None else min(SEOUL_REQUEST_TIMEOUT, left)
                response = get_with_connect_retry(
                    session,
                    "https://elib.seoul.go.kr/api/contents/catesearch",
                    params={
                        "libCode": "",
                        "majorCategory": category_no,
                        "subCategory": "",
                        "innerKeyword": query,
                        "orderOption": "1",
                        "loanable": "",
                        "currentCount": "1",
                        "pageCount": str(per_category_limit),
                        "_": int(time.time() * 1000),
                    },
                    headers=_json_headers("https://elib.seoul.go.kr/"),
                    read_timeout=max(0.1, min(budget, finish_by - time.monotonic())),
                    verify=False,
                )
                response.raise_for_status()
                return response.json().get("ContentDataList") or []

        pool = ThreadPoolExecutor(max_workers=min(SEOUL_PARALLEL_CATEGORIES, len(categories)))
        try:
            futures = [pool.submit(fetch_category, category_no) for category_no in categories]
            wait(futures, timeout=max(0.0, finish_by - time.monotonic()))
        finally:
            # Categories not started yet are never sent; ones in flight end at their own timeout.
            pool.shutdown(wait=False, cancel_futures=True)
        answered, failures = [], []
        for future in futures:
            if future.done() and not future.cancelled() and future.exception() is None:
                answered.append(future.result())
            else:
                failures.append(future.exception() if future.done() and not future.cancelled() else None)
        if not answered:
            # Counted as the library failing only when every category failed outright;
            # a late category (or one that waited for a request slot) means it was only slow.
            if any(error is None or isinstance(error, requests.Timeout) for error in failures):
                raise requests.Timeout("seoul: no category answered in time")
            raise failures[0]

        results = []
        seen = set()
        for items in answered:  # category order: the same search keeps the same books
            for item in items:
                content_id = item.get("contentsKey") or ""
                title = item.get("title") or ""
                if not title or not content_id or content_id in seen:
                    continue
                seen.add(content_id)
                results.append(self._result(lib_code, config, item, content_id, title))
        if field in ("title_author", "title", "author"):
            # Books that match the search best go first, so cutting to the limit keeps them.
            results.sort(key=lambda result: _match_rank(query, field, result.title, result.author))
        results = results[:limit]
        if failures:
            return IncompleteResults(results)
        return results

    def _result(self, lib_code, config, item, content_id, title):
        image_candidates = [
            {"url": item.get("coverMSizeUrl") or "", "hint": "medium"},
            {"url": item.get("coverUrl") or "", "hint": "primary"},
        ]
        return LiveSearchResult(
            title=title,
            author=item.get("author") or "",
            publisher=item.get("publisher") or "",
            library_code=lib_code,
            library_name=config.get("library_name") or config.get("name") or lib_code,
            library_short=config.get("short_name") or "",
            platform=self.platform,
            provider=item.get("ownerCode") or "서울도서관",
            image_url=item.get("coverMSizeUrl") or item.get("coverUrl") or "",
            image_candidates=image_candidates,
            detail_url=f"https://elib.seoul.go.kr/contents/detail?no={content_id}",
            isbn=item.get("isbn") or "",
            service_type=config.get("service_type") or "",
            identifiers={"content_id": content_id},
            loan=seoul_item_loan(item) if owned(config) else None,
        )


_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
# A set of several books sold as one ('[세트] … 1-7', '(전7권)') goes after the single books.
_BUNDLE = re.compile(r"세트|전\s*\d+\s*권|\d+\s*[-~]\s*\d+\s*권?\s*$")
_AUTHOR_ROLE = re.compile(r"(지음|저|글|옮김|역|그림|엮음|편)$")


def _author_names(author: str) -> list:
    return [_AUTHOR_ROLE.sub("", normalize_text(part)) for part in re.split(r"[,;/·]", author or "") if part.strip()]


def _match_rank(query: str, field: str, title: str, author: str) -> tuple:
    """Closest books first, so the cut to the limit keeps them. Ties keep the order the site
    sent (category order), so the same search always lists the same books.
      0  the same title (series brackets aside) or, when authors count, the same author
      1  the title starts with the search
      2  the title (or author) holds the whole search
      3  every word is there
      4  the rest; and books that do not match the chosen field at all come last
    A bundle of several books ('해리 포터 (전7권)') is never "the same title" and goes after
    the single books of its rank."""
    wanted = normalize_text(query)
    if not wanted:
        return (4, 0)
    words = [w for w in (normalize_text(word) for word in (query or "").split()) if w]
    bare = normalize_text(_BRACKETS.sub("", title or ""))
    full = normalize_text(title)
    names = _author_names(author)
    by_title, by_author = field in ("title", "title_author"), field in ("author", "title_author")
    bundle = 1 if _BUNDLE.search(title or "") else 0
    if (by_title and wanted in (bare, full) and not bundle) or (by_author and wanted in names):
        return (0, bundle)
    if by_title and bare.startswith(wanted):
        return (1, bundle)
    held = (full if by_title else "") + "|" + ("|".join(names) if by_author else "")
    if wanted in held:
        return (2, bundle)
    if words and all(word in held for word in words):
        return (3, bundle)
    return (4, bundle)


class SenConnector:
    platform = "SeoulEducation"

    def search_library(self, lib_code: str, config: dict, query: str, field: str, limit: int, timeout: float):
        search = self._search_subs if lib_code == "sen_subs" else self._search_owned
        shorter_query = title_fallback_query(query, field)
        if not shorter_query:
            return search(lib_code, config, query, limit, timeout)
        # This catalog matches titles only, so '채식주의자 한강' finds nothing.
        # The search without the last word goes out at the same time and is
        # used only when the full phrase finds nothing; the server's word
        # filter still drops books by other authors.
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            shorter = pool.submit(search, lib_code, config, shorter_query, limit, timeout)
            try:
                results = search(lib_code, config, query, limit, timeout)
            except Exception:
                # The whole phrase failed; the shorter search's books are kept as a partial list.
                try:
                    return IncompleteResults(shorter.result())
                except Exception:
                    pass
                raise
            if results:
                return results
            try:
                return shorter.result()
            except Exception:
                return results
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _search_owned(self, lib_code: str, config: dict, query: str, limit: int, timeout: float):
        search_query = re.sub(r"\s+", "", query or "")
        response = make_session().get(
            "https://e-lib.sen.go.kr/api/contents/page-data",
            params={
                "contentType": "TY01",
                "majorCategory": "",
                "subCategory": "",
                "tinyCategory": "",
                "ownerCategory": "",
                "innerSearchYN": "Y",
                "innerKeyword": search_query,
                "orderOption": "1",
                "typeOption": "1",
                "currentCount": "1",
                "pageCount": str(max(1, min(int(limit or 20), 100))),
                "loanable": "N",
                "_": int(time.time() * 1000),
            },
            headers=_json_headers("https://e-lib.sen.go.kr/"),
            timeout=timeout,
            verify=False,
        )
        response.raise_for_status()
        data = response.json()
        items = (((data.get("pageData") or {}).get("contents") or {}).get("ContentDataList") or [])
        return [self._owned_result(lib_code, config, item) for item in items if item.get("title")][:limit]

    def _search_subs(self, lib_code: str, config: dict, query: str, limit: int, timeout: float):
        search_query = re.sub(r"\s+", "", query or "")
        response = make_session().get(
            "https://e-lib.sen.go.kr/api/contents/catesearch",
            params={
                "contentType": "TY02",
                "majorCategory": "",
                "subCategory": "",
                "tinyCategory": "",
                "ownerCategory": "",
                "innerSearchYN": "Y",
                "innerKeyword": search_query,
                "orderOption": "1",
                "typeOption": "1",
                "currentCount": "1",
                "pageCount": str(max(1, min(int(limit or 20), 100))),
                "loanable": "N",
                "_": int(time.time() * 1000),
            },
            headers=_json_headers("https://e-lib.sen.go.kr/"),
            timeout=timeout,
            verify=False,
        )
        response.raise_for_status()
        data = response.json()
        container = data.get("CategoryDataList") or {}
        items = container.get("responses") or []
        return [self._subs_result(lib_code, config, item) for item in items if item.get("ucm_title")][:limit]

    def _owned_result(self, lib_code: str, config: dict, item: dict):
        content_id = item.get("contentsKey") or ""
        return LiveSearchResult(
            title=item.get("title") or "",
            author=item.get("author") or "",
            publisher=item.get("publisher") or "",
            library_code=lib_code,
            library_name=config.get("library_name") or config.get("name") or lib_code,
            library_short=config.get("short_name") or "",
            platform=self.platform,
            provider=item.get("ownerDesc") or "서울시교육청",
            image_url=item.get("coverUrl") or "",
            image_candidates=[{"url": item.get("coverUrl") or "", "hint": "primary"}],
            detail_url=f"https://e-lib.sen.go.kr/contents/detail?no={content_id}&type=TY01" if content_id else "",
            isbn=(item.get("isbn") or "").strip(),
            service_type=config.get("service_type") or "",
            identifiers={"content_id": content_id},
            loan=sen_item_loan(item) if owned(config) else None,
        )

    def _subs_result(self, lib_code: str, config: dict, item: dict):
        content_id = item.get("ucm_code") or ""
        return LiveSearchResult(
            title=item.get("ucm_title") or "",
            author=item.get("ucm_writer") or "",
            publisher=item.get("ucp_brand") or "",
            library_code=lib_code,
            library_name=config.get("library_name") or config.get("name") or lib_code,
            library_short=config.get("short_name") or "",
            platform=self.platform,
            provider=item.get("ucm_publisher") or "서울시교육청",
            image_url=item.get("ucm_cover_url") or "",
            image_candidates=[{"url": item.get("ucm_cover_url") or "", "hint": "primary"}],
            detail_url=f"https://e-lib.sen.go.kr/contents/detail?no={content_id}&type=TY02" if content_id else "",
            isbn=item.get("ucm_ebook_isbn") or item.get("isbn") or "",
            service_type=config.get("service_type") or "",
            identifiers={"content_id": content_id},
        )
