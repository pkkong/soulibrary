import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urlencode

from lxml import html as lxml_html

from live_search.connectors.common import absolute_url, make_session, origin_from_url, request_headers, text
from live_search.loan import owned, yes24_node_loan
from live_search.host_gate import slot
from live_search.models import IncompleteResults, LiveSearchResult
from live_search.normalizer import clean_author_display
from live_search.relay import fetch_page, operation_deadline, relay_enabled, validate_search_document


FIELD_TO_ORDER = {
    "title_author": ("total",),
    "title": ("title",),
    "author": ("author",),
    "publisher": ("publisher",),
}

PROVIDER_MAP = {
    "예스24": "YES24",
    "예스이십사": "YES24",
    "yes24": "YES24",
    "교보문고": "교보",
    "교보": "교보",
    "kyobo": "교보",
    "알라딘": "알라딘",
    "aladin": "알라딘",
    "북큐브": "북큐브",
    "bookcube": "북큐브",
    "웅진씽크빅": "웅진",
    "웅진": "웅진",
    "opms": "OPMS",
    "오피엠에스": "OPMS",
}


def normalize_provider(raw: str) -> str:
    key = re.sub(r"\s+", "", raw or "").lower()
    for source, target in PROVIDER_MAP.items():
        if key == re.sub(r"\s+", "", source).lower():
            return target
    return raw.strip() if raw else "YES24"


# A YES24 e-library lists 10 books per search page, sorted by title, so an
# exact title can sit on page 2 behind longer titles that contain it. Read up
# to this many pages when the page reports more books than it shows.
MAX_SEARCH_PAGES = 3
MIN_PAGE_SECONDS = 1.0


def search_total(html: str):
    """The '총 N' count a YES24 search page reports, or None."""
    try:
        doc = lxml_html.fromstring(html)
    except (ValueError, TypeError):
        return None
    total = doc.xpath("//div[contains(concat(' ', normalize-space(@class), ' '), ' total ')]/em")
    value = "".join(total[0].itertext()).strip().replace(",", "") if total else ""
    return int(value) if value.isdigit() else None


def extra_pages(total, shown: int) -> list:
    if not total or not shown or total <= shown:
        return []
    return list(range(2, min(MAX_SEARCH_PAGES, math.ceil(total / shown)) + 1))


class Yes24Connector:
    platform = "YES24"

    def search_library(self, lib_code: str, config: dict, query: str, field: str, limit: int, timeout: float):
        base_url = origin_from_url(config.get("homepage_url") or config.get("total_count_url") or "")
        if not base_url:
            return []

        started = time.monotonic()
        finish_by = started + timeout
        use_relay = relay_enabled(lib_code)
        deadline = operation_deadline(timeout) if use_relay else None
        session = None if use_relay else make_session()
        results = []
        seen = set()
        incomplete = False
        for srch_order in FIELD_TO_ORDER.get(field, FIELD_TO_ORDER["title_author"]):
            params = {
                "srch_order": srch_order,
                "src_key": query,
            }
            url = f"{base_url}/search/?{urlencode(params)}"
            if use_relay:
                response = fetch_page(lib_code, "yes24_search", {"query": query, "field": srch_order}, deadline)
            else:
                # Time spent waiting for a free request slot comes out of this library's time.
                with slot(lib_code, config, finish_by) as left:
                    response = session.get(
                        url,
                        headers=request_headers(base_url),
                        timeout=timeout if left is None else left,
                        verify=False,
                    )
            response.raise_for_status()
            parsed = self._parse_results(response.text, base_url, lib_code, config)
            # A maintenance/login/block page parses as zero books. Direct
            # responses must prove a real zero (count 0 + list) like the relay;
            # parsed books stay accepted to avoid restricting normal results.
            if use_relay or not parsed:
                validate_search_document(response, lib_code, parsed)
            # The site's own total decides, not our per-library request size:
            # live search asks for 10, the same as one full page.
            pages = extra_pages(search_total(response.text), len(parsed))
            # Later pages share this library's time: a slow site keeps page 1
            # rather than losing everything to the search-wide deadline.
            left = finish_by - time.monotonic()
            if pages and left >= MIN_PAGE_SECONDS:
                more, all_pages = self._more_pages(lib_code, config, base_url, query, srch_order, pages,
                                                   use_relay, deadline, finish_by)
                parsed = parsed + more
                incomplete = incomplete or not all_pages
                # Books from the later pages are kept, not cut back to the request size.
                limit = max(limit, len(parsed))
            elif pages:
                incomplete = True
            for result in parsed:
                goods_id = (result.identifiers or {}).get("goods_id") or ""
                key = goods_id or f"{result.title}|{result.author}|{result.publisher}"
                if key in seen:
                    continue
                seen.add(key)
                results.append(result)
                if len(results) >= limit:
                    return IncompleteResults(results) if incomplete else results
        # Pages the site has but we did not read: the books shown are honest, the list is not complete.
        return IncompleteResults(results) if incomplete else results

    def _more_pages(self, lib_code, config, base_url, query, srch_order, pages, use_relay, deadline, finish_by):
        """Later pages only add books; a failed or late page keeps what page 1 found.

        Returns (books, every page arrived). Never waits past finish_by."""
        def fetch(page):
            if use_relay:
                response = fetch_page(lib_code, "yes24_search",
                                      {"query": query, "field": srch_order, "page": page}, deadline)
            else:
                params = {"srch_order": srch_order, "src_key": query, "sort": "title",
                          "cate_id": "", "page_num": str(page)}
                with slot(lib_code, config, finish_by) as left:
                    page_timeout = max(0.1, finish_by - time.monotonic()) if left is None else left
                    response = make_session().get(f"{base_url}/search/?{urlencode(params)}",
                                                  headers=request_headers(base_url), timeout=page_timeout,
                                                  verify=False)
            response.raise_for_status()
            return self._parse_results(response.text, base_url, lib_code, config)

        def safe(page):
            try:
                return fetch(page)
            except Exception:
                return None

        if use_relay:  # The relay shares one budget, so it stays sequential.
            pages_found = [safe(page) for page in pages]
        else:
            pool = ThreadPoolExecutor(max_workers=len(pages))
            try:
                futures = [pool.submit(safe, page) for page in pages]
                wait(futures, timeout=max(0.0, finish_by - time.monotonic()))
                pages_found = [future.result() if future.done() else None for future in futures]
            finally:
                # A page still loading is left to its own timeout; nobody waits for it.
                pool.shutdown(wait=False, cancel_futures=True)
        books = [result for found in pages_found if found for result in found]
        return books, all(found is not None for found in pages_found)

    def _parse_results(self, html: str, base_url: str, lib_code: str, config: dict):
        doc = lxml_html.fromstring(html)
        nodes = doc.xpath("//div[contains(concat(' ', normalize-space(@class), ' '), ' bx ')]")
        results = []
        for node in nodes:
            title = text(node.xpath("string(.//p[contains(@class, 'tit')]/a)"))
            if not title:
                continue

            href = text(
                node.xpath("string(.//p[contains(@class, 'tit')]/a/@href)")
                or node.xpath("string(.//a[contains(@class, 'thumb')]/@href)")
            )
            goods_id = ""
            match = re.search(r"goods_id=([0-9]+)", href)
            if match:
                goods_id = match.group(1)

            writer = text(node.xpath("string(.//p[contains(@class, 'writer')])"))
            author = clean_author_display(writer)
            details = [text(value) for value in node.xpath(".//p[contains(@class, 'detail')]/span/text()")]
            publisher = details[0] if details else ""
            provider = normalize_provider(details[2] if len(details) >= 3 else "")
            image_url = absolute_url(text(node.xpath("string(.//a[contains(@class, 'thumb')]//img/@src)")), base_url)

            results.append(
                LiveSearchResult(
                    title=title,
                    author=author,
                    publisher=publisher,
                    library_code=lib_code,
                    library_name=config.get("library_name") or config.get("name") or lib_code,
                    library_short=config.get("short_name") or "",
                    platform=self.platform,
                    provider=provider,
                    image_url=image_url,
                    detail_url=f"{base_url}/ebook/detail/?goods_id={goods_id}" if goods_id else "",
                    service_type=config.get("service_type") or "",
                    identifiers={"goods_id": goods_id},
                    loan=yes24_node_loan(node) if owned(config) else None,
                )
            )
        return results
