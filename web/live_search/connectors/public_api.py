import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from live_search.connectors.common import make_session, request_headers, title_fallback_query
from live_search.loan import owned, sen_item_loan, seoul_item_loan
from live_search.models import LiveSearchResult
from utils.http import get_with_connect_retry


def _json_headers(referer: str) -> dict:
    headers = request_headers(referer)
    headers["Accept"] = "application/json, text/plain, */*"
    return headers


SEOUL_PARALLEL_CATEGORIES = max(1, int(os.environ.get("SEOUL_PARALLEL_CATEGORIES", "4")))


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
        session = make_session()
        categories = self._fetch_categories(session, timeout)
        if not categories:
            return []

        results = []
        seen = set()
        # The site has no search across categories (an empty category answers with a non-JSON page,
        # 2026-12-23), so each search asks every category. Four at a time instead of eight: the
        # new server's connections to this site fail most (12-23), and the answer waits for the
        # slowest category either way.
        max_workers = min(SEOUL_PARALLEL_CATEGORIES, len(categories))
        per_category_limit = max(1, min(int(limit or 20), 10))

        def fetch_category(category_no: str):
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
                read_timeout=timeout,
                verify=False,
            )
            response.raise_for_status()
            return response.json().get("ContentDataList") or []

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(fetch_category, category_no) for category_no in categories]
            # Category order, not arrival order: the same search keeps the same first books
            # however fast each category answers.
            for future in futures:
                for item in future.result():
                    content_id = item.get("contentsKey") or ""
                    title = item.get("title") or ""
                    if not title or not content_id or content_id in seen:
                        continue
                    seen.add(content_id)
                    image_candidates = [
                        {"url": item.get("coverMSizeUrl") or "", "hint": "medium"},
                        {"url": item.get("coverUrl") or "", "hint": "primary"},
                    ]
                    results.append(
                        LiveSearchResult(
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
                    )
                    if len(results) >= limit:
                        return results
        return results[:limit]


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
            results = search(lib_code, config, query, limit, timeout)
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
