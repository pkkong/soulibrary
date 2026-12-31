"""Offline regressions for book-specific loan counts and author identity."""

import ast
import contextlib
import io
import json
import re
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))

import requests
from urllib.parse import urlencode
from flask import Flask, template_rendered

from adapters.status_parsers import (
    parse_bookcube_detail_status, parse_bookcube_status, parse_gangnam_detail_status,
    parse_gangnam_status, parse_seoul_status, parse_sen_status, parse_sen_xml_status,
    parse_yes24_status,
)
from live_search.connectors.yes24 import Yes24Connector
from live_search.models import LiveSearchResult
from live_search.normalizer import author_names, clean_author_display, merge_live_results, normalize_author, result_group_key
from live_search.relay import RelayError, yes24_status_html
import status_api_routes


def stat(owned=3, loaned=1, reserved=2):
    return (f'<div class="stat clearfix"><ul><li>보유 <strong>{owned}</strong></li>'
            f'<li>대출 <strong>{loaned}</strong></li><li>예약 <strong>{reserved}</strong></li></ul></div>')


def book(goods_id="222", counts=None):
    return (f'<div class="bx clearfix"><a href="/ebook/detail/?goods_id={goods_id}">검증 도서</a>'
            + (stat() if counts is None else counts) + '</div>')


def listing(*books):
    return '<html><body><div class="ebook-list">' + ''.join(books) + '</div></body></html>'


def detail(goods_id="222", counts=None):
    return ('<html><body><div class="ebook-wrap ebook-view"><div class="top">'
            + (stat() if counts is None else counts) + '</div></div>'
            + f'<input name="return_url" value="/ebook/detail/?goods_id={goods_id}"></body></html>')


def blank_return_detail(goods_id="222", counts=None, cover=None, action=None, extra=""):
    """Gangseo-style skin: return_url/goods_id inputs are empty for signed-out visitors."""
    cover = goods_id if cover is None else cover
    action = goods_id if action is None else action
    return ('<html><body><div class="ebook-wrap ebook-view"><div class="top">'
            + (f'<div class="thumb"><img src="https://image.yes24.com/goods/{cover}/L" alt="검증 도서"></div>' if cover else '')
            + (stat() if counts is None else counts)
            + (f'<a href="javascript:#" onclick="action_go(\'검증 도서을(를) 관심도서등록 하시겠습니까?\',\'zzim\',\'{action}\');">관심도서</a>' if action else '')
            + extra + '</div></div>'
            + '<form action="/action/"><input name="return_url" value=""><input name="goods_id" value=""></form>'
            + '</body></html>')


def response(document, status=200):
    value = requests.Response()
    value.status_code = status
    value._content = document.encode("utf-8")
    value.encoding = "utf-8"
    value.headers["Content-Type"] = "text/html; charset=utf-8"
    return value


class Yes24IdentityTests(unittest.TestCase):
    def test_selects_requested_book_instead_of_first_status(self):
        document = listing(book("111", stat(9, 8, 7)), book())
        self.assertEqual(parse_yes24_status(document, "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        self.assertEqual(parse_yes24_status(document, "111"), {"owned": 9, "loaned": 8, "reserved": 7})

    def test_missing_and_prefix_ids_are_not_matches(self):
        document = listing(book("2220", stat(9, 8, 7)))
        for goods_id in ("222", "22", "111", "", None, 222):
            with self.subTest(goods_id=goods_id):
                self.assertIsNone(parse_yes24_status(document, goods_id))
        self.assertIsNone(parse_yes24_status(listing(book("222&goods_id=111")), "222"))

    def test_unidentified_status_fragment_cannot_claim_any_book(self):
        self.assertIsNone(parse_yes24_status(stat(), "222"))
        self.assertIsNone(parse_yes24_status('<html><body>로그인' + stat() + '</body></html>', "222"))

    def test_duplicate_books_and_conflicting_detail_identity_fail(self):
        self.assertIsNone(parse_yes24_status(listing(book(), book()), "222"))
        self.assertIsNone(parse_yes24_status(detail("111"), "222"))
        conflicting = detail().replace('</body>', '<input name="return_url" value="/ebook/detail/?goods_id=111"></body>')
        self.assertIsNone(parse_yes24_status(conflicting, "222"))

    def test_nested_books_do_not_lend_their_identity_or_status_to_parent(self):
        document = listing(book("111", stat(9, 8, 7) + book()))
        self.assertEqual(parse_yes24_status(document, "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        self.assertEqual(parse_yes24_status(document, "111"), {"owned": 9, "loaned": 8, "reserved": 7})
        self.assertIsNone(parse_yes24_status(listing(book("111", book())), "111"))

    def test_all_counts_are_required_and_ambiguous_stats_fail(self):
        invalid = (
            '<div class="stat"></div>',
            stat().replace('예약 <strong>2</strong>', '예약 대기 2'),
            stat().replace('보유 <strong>3</strong>', '누적대출 <strong>3</strong>'),
            stat().replace('<strong>3</strong>', '<strong> 3 </strong>'),
            stat().replace('<strong>3</strong>', '<strong>-3</strong>'),
            stat().replace('</ul>', '<li>보유 <strong>9</strong></li></ul>'),
            stat() + stat(9, 8, 7),
        )
        for counts in invalid:
            with self.subTest(counts=counts):
                self.assertIsNone(parse_yes24_status(detail(counts=counts), "222"))
                self.assertIsNone(parse_yes24_status(listing(book(counts=counts)), "222"))

    def test_explicit_zero_is_a_valid_status(self):
        for document in (detail(counts=stat(0, 0, 0)), listing(book(counts=stat(0, 0, 0)))):
            self.assertEqual(parse_yes24_status(document, "222"), {"owned": 0, "loaned": 0, "reserved": 0})

    def test_nested_label_markup_and_comments_preserve_counts(self):
        counts = stat().replace('보유 <strong>3</strong>', '<span>보유</span> <strong><em>3</em></strong>')
        counts = counts.replace('</ul>', '<!-- <li>보유 <strong>9</strong></li> --></ul>')
        self.assertEqual(parse_yes24_status(detail(counts=counts), "222"), {"owned": 3, "loaned": 1, "reserved": 2})

    def test_detail_recommendations_cannot_supply_missing_counts(self):
        document = detail(counts=book("111", stat(9, 8, 7)))
        self.assertIsNone(parse_yes24_status(document, "222"))
        document = detail(counts=stat() + book("111", stat(9, 8, 7)))
        self.assertEqual(parse_yes24_status(document, "222"), {"owned": 3, "loaned": 1, "reserved": 2})

    def test_blank_return_url_uses_book_cover_and_wishlist_identity(self):
        self.assertEqual(parse_yes24_status(blank_return_detail(), "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        self.assertEqual(parse_yes24_status(blank_return_detail(counts=stat(0, 0, 0)), "222"),
                         {"owned": 0, "loaned": 0, "reserved": 0})
        checked = yes24_status_html(response(blank_return_detail()), "yes24_detail", "222")
        self.assertEqual(parse_yes24_status(checked, "222", "yes24_detail"), {"owned": 3, "loaned": 1, "reserved": 2})

    def test_blank_return_url_without_matching_identity_fails(self):
        invalid = (
            blank_return_detail(cover=""),
            blank_return_detail(action=""),
            blank_return_detail(cover="111"),
            blank_return_detail(action="111"),
            blank_return_detail(cover="2220"),
            blank_return_detail(action="22"),
            blank_return_detail(extra='<img src="https://image.yes24.com/goods/111/L">'),
            blank_return_detail(extra='<a onclick="action_go(\'x\',\'zzim\',\'111\');">x</a>'),
            blank_return_detail(extra='<img src="https://image.yes24.com/goods/222/L?x=111">'),
            blank_return_detail().replace('<input name="return_url" value="">', ''),
            blank_return_detail().replace('value=""', 'value="/ebook/detail/?goods_id=111"', 1),
            blank_return_detail().replace('<input name="goods_id" value="">', '<input name="goods_id" value="111">'),
        )
        for document in invalid:
            with self.subTest(document=document):
                self.assertIsNone(parse_yes24_status(document, "222"))
                with self.assertRaises(RelayError):
                    yes24_status_html(response(document), "yes24_detail", "222")
        self.assertIsNone(parse_yes24_status(blank_return_detail("111"), "222"))
        matching = blank_return_detail().replace('<input name="goods_id" value="">', '<input name="goods_id" value="222">')
        self.assertEqual(parse_yes24_status(matching, "222"), {"owned": 3, "loaned": 1, "reserved": 2})

    def test_blank_return_url_ignores_nested_recommendations(self):
        nested = book("111", stat(9, 8, 7)).replace('<a href', '<img src="https://image.yes24.com/goods/111/M"><a href')
        nested = nested.replace('</div>', '<a onclick="action_go(\'x\',\'zzim\',\'111\');">x</a></div>', 1)
        self.assertEqual(parse_yes24_status(blank_return_detail(extra=nested), "222"),
                         {"owned": 3, "loaned": 1, "reserved": 2})

    def test_operation_contract_and_shared_helper_retain_identity(self):
        for document, operation in ((detail(), "yes24_detail"), (listing(book()), "yes24_list")):
            checked = yes24_status_html(response(document), operation, "222")
            self.assertIn('goods_id=222', checked)
            self.assertEqual(parse_yes24_status(checked, "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        for document, operation in ((listing(book()), "yes24_detail"), (detail(), "yes24_list")):
            with self.assertRaises(RelayError):
                yes24_status_html(response(document), operation, "222")


def bookcube_page(items="", notice=""):
    return ('<html><body><div class="book_list"><div class="bookset"><ul class="viewtype"></ul></div>'
            + (f'<ul class="list typelist">{items}</ul>' if items else '')
            + (f'<div class="no_data">{notice}</div>' if notice else '')
            + '</div></body></html>')


BOOKCUBE_ITEM = ('<li class="item"><div class="subject"><a href="javascript:goView(\'A123\');">검증 도서</a></div>'
                 '<div class="info"><ul class="i1"><li>홍길동 저</li><li>검증출판</li></ul></div></li>')


class BookcubeSearchDocumentTests(unittest.TestCase):
    config = {"name": "성동구 (북큐브)", "homepage_url": "https://ebook.example.test/",
              "total_count_url": "https://ebook.example.test/FxLibrary/product/list/?itemdv=1&page=1"}

    def search(self, document, field="title"):
        from live_search.connectors.bookcube import BookcubeConnector
        session = MagicMock()
        session.get.return_value = response(document)
        with patch("live_search.connectors.bookcube.make_session", return_value=session):
            return BookcubeConnector().search_library("seongdong", self.config, "검증", field, 20, 4.5)

    def test_result_page_and_explicit_no_result_page_are_valid(self):
        results = self.search(bookcube_page(BOOKCUBE_ITEM))
        self.assertEqual([(r.title, r.identifiers["content_id"]) for r in results], [("검증 도서", "A123")])
        self.assertEqual(self.search(bookcube_page(notice="[검증]에 대한 검색결과가 없습니다.")), [])

    def test_non_search_documents_fail_instead_of_returning_zero(self):
        from live_search.connectors.bookcube import BookcubeSearchDocumentError
        invalid = (
            '<html><body><img src="data:image/jpeg;base64,AAAA"></body></html>',
            '<html><body>로그인이 필요합니다</body></html>',
            bookcube_page(),
            bookcube_page(notice="잠시 후 다시 시도해 주세요"),
            bookcube_page(notice="검색결과가 없습니다") + bookcube_page(notice="검색결과가 없습니다"),
            '<html><body><div class="no_data">검색결과가 없습니다.</div></body></html>',
        )
        for document in invalid:
            with self.subTest(document=document):
                with self.assertRaises(BookcubeSearchDocumentError):
                    self.search(document)


class TitleAuthorFallbackTests(unittest.TestCase):
    """'채식주의자 한강': Kyobo and Bookcube, which search title and author separately, also try the title alone."""

    config = {"homepage_url": "https://ebook.example.test/",
              "total_count_url": "https://ebook.example.test/FxLibrary/product/list/?itemdv=1&page=1"}
    # Which (box, words) pairs a fake site answers with a book.
    FOUND = {}

    def run_search(self, kind, query, field="title_author"):
        from live_search.connectors.bookcube import BookcubeConnector
        from live_search.connectors.kyobo import KyoboNewConnector
        from live_search.connectors.legacy import GangnamConnector
        calls = []

        def get(url, params=None, **_kwargs):
            url = str(url)
            if params:  # Kyobo
                request = (params["schClst"], params["schTxt"])
            else:
                from urllib.parse import parse_qs, urlparse
                values = parse_qs(urlparse(url).query)
                if "keyoption2" in values:
                    request = (values["keyoption2"][0], values["keyword"][0])
                else:
                    raw = urlparse(url).query
                    values = parse_qs(raw, encoding="euc-kr")
                    request = (values["search"][0], values["strSearch"][0])
            calls.append(request)
            if request in self.failing:
                raise requests.ConnectionError("down")
            value = response(repr(request))
            if "strSearch" in url:  # Gangnam pages are EUC-KR
                value._content = repr(request).encode("euc-kr")
            return value

        def parse(_self, html, *args, **kwargs):
            request = ast.literal_eval(html if isinstance(html, str) else html.decode())
            return [LiveSearchResult(title=f"{request[1]} 책", author="한강", library_code="x",
                                     identifiers={"content_id": repr(request), "brcd": repr(request)})] \
                if request in self.FOUND else []

        session = MagicMock()
        session.get.side_effect = get
        if kind == "kyobo":
            connector, module = KyoboNewConnector(), "live_search.connectors.kyobo"
            extra = [patch.object(connector, "_session", return_value=session),
                     patch(module + ".validate_search_document"), patch(module + ".relay_enabled", return_value=False)]
            config = {"homepage_url": "https://ebook.example.test/elibrary-front/main.ink"}
        elif kind == "bookcube":
            connector, module = BookcubeConnector(), "live_search.connectors.bookcube"
            extra = [patch(module + ".make_session", return_value=session), patch(module + "._validate_search_document")]
            config = self.config
        else:
            connector, module = GangnamConnector(), "live_search.connectors.legacy"
            extra = [patch(module + ".make_session", return_value=session)]
            config = self.config
        with contextlib.ExitStack() as stack:
            for item in extra:
                stack.enter_context(item)
            stack.enter_context(patch.object(type(connector), "_parse_results", parse))
            results = connector.search_library("lib", config, query, field, 10, 4.5)
        return calls, [result.title for result in results]

    def setUp(self):
        self.failing = set()

    BOXES = {"kyobo": ("ctts", "autr"), "bookcube": ("1", "2")}

    def test_author_first_phrase_drops_the_known_author_instead(self):
        # '한강 채식주의자': still one extra request, now for the title words.
        for kind, (title_box, author_box) in self.BOXES.items():
            with self.subTest(kind=kind):
                self.FOUND = {(title_box, "채식주의자")}
                calls, titles = self.run_search(kind, "한강 채식주의자")
                self.assertEqual(sorted(calls), sorted([(title_box, "한강 채식주의자"), (author_box, "한강 채식주의자"),
                                                        (title_box, "채식주의자")]))
                self.assertEqual(titles, ["채식주의자 책"])

    def test_gangnam_sends_no_extra_request(self):
        # Gangnam is slow; an extra round trip was not worth one library (CEO decision).
        self.FOUND = {("title", "채식주의자")}
        calls, titles = self.run_search("gangnam", "채식주의자 한강")
        self.assertEqual((sorted(calls), titles), (sorted([("title", "채식주의자 한강"), ("author", "채식주의자 한강")]), []))

    def test_title_and_author_phrase_falls_back_to_title_alone(self):
        for kind, (title_box, author_box) in self.BOXES.items():
            with self.subTest(kind=kind):
                self.FOUND = {(title_box, "채식주의자")}
                calls, titles = self.run_search(kind, "채식주의자 한강")
                self.assertEqual(titles, ["채식주의자 책"])
                self.assertEqual(sorted(calls), sorted([(title_box, "채식주의자 한강"), (author_box, "채식주의자 한강"),
                                                        (title_box, "채식주의자")]))

    def test_found_phrase_keeps_its_own_answer(self):
        for kind, (title_box, _author) in self.BOXES.items():
            with self.subTest(kind=kind):
                self.FOUND = {(title_box, "불편한 편의점"), (title_box, "불편한")}
                calls, titles = self.run_search(kind, "불편한 편의점")
                self.assertEqual(titles, ["불편한 편의점 책"])

    def test_one_word_and_single_box_searches_are_unchanged(self):
        for kind, (title_box, author_box) in self.BOXES.items():
            with self.subTest(kind=kind):
                self.FOUND = set()
                calls, titles = self.run_search(kind, "채식주의자")
                self.assertEqual((sorted(calls), titles), (sorted([(title_box, "채식주의자"), (author_box, "채식주의자")]), []))
                calls, _titles = self.run_search(kind, "채식주의자 한강", field="title")
                self.assertEqual(calls, [(title_box, "채식주의자 한강")])

    def test_failed_extra_request_keeps_the_honest_zero(self):
        for kind, (title_box, _author) in self.BOXES.items():
            with self.subTest(kind=kind):
                self.FOUND = set()
                self.failing = {(title_box, "채식주의자")}
                _calls, titles = self.run_search(kind, "채식주의자 한강")
                self.assertEqual(titles, [])


class Yes24RouteTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LIBRARY_RELAY_ENABLED": "0"})
        self.env.start()
        self.network = patch("requests.sessions.Session.request", side_effect=AssertionError("Offline test attempted network"))
        self.network.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.network.stop)
        self.addCleanup(status_api_routes.STATUS_CACHE.clear)
        status_api_routes.STATUS_CACHE.clear()
        app = Flask("search-integrity-tests")
        app.register_blueprint(status_api_routes.status_api_bp)
        self.client = app.test_client()
        self.session = MagicMock()
        self.transport = patch.object(status_api_routes, "get_status_session", return_value=self.session)
        self.transport.start()
        self.addCleanup(self.transport.stop)

    def get(self, code="gwanak", title=None):
        url = f"/api/yes24_status?library_code={code}&goods_id=222"
        if title is not None:
            url += "&" + urlencode({"title": title})
        with contextlib.redirect_stdout(io.StringIO()):
            return self.client.get(url)

    def urls(self):
        return [call.args[0] for call in self.session.get.call_args_list]

    def test_leading_title_part_is_searched(self):
        query = status_api_routes.yes24_status_query
        self.assertEqual(query("소년이 온다 - 한강 장편소설"), "소년이 온다")
        self.assertEqual(query("트렌드 코리아 2026: 서울대 소비트렌드분석센터"), "트렌드 코리아 2026")
        self.assertEqual(query("채식주의자(개정판)"), "채식주의자")
        self.assertEqual(query("  불편한   편의점 [큰글자]"), "불편한 편의점")
        self.assertEqual(query("[큰글자] 아몬드"), "[큰글자] 아몬드", "too short a head keeps the whole title")
        self.assertEqual(query("Z - 세대"), "Z - 세대")
        self.assertEqual(query(""), "")

    def test_title_search_answers_with_one_request(self):
        for code in ("jongno", "gwanak", "gangdong_owned"):
            with self.subTest(code=code):
                status_api_routes.STATUS_CACHE.clear()
                self.session.get.reset_mock()
                self.session.get.side_effect = [response(listing(book("111", stat(9, 8, 7)), book()))]
                value = self.get(code, "검증 도서 - 부제")
                self.assertEqual(value.status_code, 200)
                self.assertEqual(value.json["status"], {"owned": 3, "loaned": 1, "reserved": 2})
                self.assertEqual(self.get(code, "검증 도서 - 부제").json, value.json, "answer reused")
                self.assertEqual(len(self.urls()), 1)
                self.assertIn("/search/?srch_order=title&src_key=%EA%B2%80%EC%A6%9D+%EB%8F%84%EC%84%9C", self.urls()[0])
                self.assertEqual(self.session.get.call_args.kwargs["timeout"], status_api_routes.YES24_SEARCH_TIMEOUT_SEC)

    def test_search_without_exactly_one_match_falls_back_to_detail(self):
        for search_page in (listing(book("111")),                      # book not in the results
                            listing(book(), book()),                    # same goods_id twice
                            listing(book("2222"), book("22")),          # only near-miss ids
                            "<html><body>점검 중</body></html>"):       # no result list
            with self.subTest(search_page=search_page):
                status_api_routes.STATUS_CACHE.clear()
                self.session.get.reset_mock()
                self.session.get.side_effect = [response(search_page), response(detail(counts=stat(5, 5, 1)))]
                value = self.get("jongno", "검증 도서")
                self.assertEqual(value.json["status"], {"owned": 5, "loaned": 5, "reserved": 1})
                self.assertEqual(len(self.urls()), 2)
                self.assertIn("/search/", self.urls()[0])
                self.assertIn("/ebook/detail/?goods_id=222", self.urls()[1])
                self.assertLessEqual(self.session.get.call_args.kwargs["timeout"], status_api_routes.YES24_STATUS_BUDGET_SEC)

    def test_both_steps_failing_is_not_cached_and_never_reads_the_new_books_list(self):
        self.session.get.side_effect = [response(listing(book("111"))), response('', 404)] * 2
        for _ in range(2):
            value = self.get(title="검증 도서")
            self.assertEqual(value.status_code, 502)
            self.assertIsNone(value.json["status"])
            self.assertIsNone(status_api_routes.STATUS_CACHE.get("yes24:gwanak:222"))
        self.assertEqual(len(self.urls()), 4, "at most two library requests per check, as before")
        self.assertFalse(any("mode=total" in url for url in self.urls()))

    def test_search_failure_leaves_the_detail_page_the_time_left(self):
        def slow_search(url, **kwargs):
            if "/search/" in url:
                raise requests.Timeout("slow")
            return response(detail())
        self.session.get.side_effect = slow_search
        self.assertEqual(self.get("jongno", "검증 도서").status_code, 200)
        self.assertEqual(len(self.urls()), 2)

    def test_without_title_only_the_detail_page_is_read(self):
        self.session.get.side_effect = [response(detail("111", stat(9, 8, 7)))]
        value = self.get()
        self.assertEqual(value.status_code, 502)
        self.assertEqual(len(self.urls()), 1)
        self.assertIn("/ebook/detail/?goods_id=222", self.urls()[0])

    def test_direct_detail_success_and_zero_are_cached_across_yes24_libraries(self):
        for code in ("gwanak", "gangdong_owned", "jongno"):
            for counts, expected in ((stat(), {"owned": 3, "loaned": 1, "reserved": 2}),
                                     (stat(0, 0, 0), {"owned": 0, "loaned": 0, "reserved": 0})):
                with self.subTest(code=code, counts=counts):
                    status_api_routes.STATUS_CACHE.clear()
                    self.session.get.reset_mock()
                    self.session.get.side_effect = None
                    self.session.get.return_value = response(detail(counts=counts))
                    value = self.get(code)
                    self.assertEqual(value.status_code, 200)
                    self.assertEqual(value.json["status"], expected)
                    self.assertEqual(self.get(code).json, value.json)
                    self.assertEqual(self.session.get.call_count, 1)

    def test_direct_missing_numeric_counts_fail_without_cache(self):
        bad_counts = '<div class="stat"><ul><li>보유</li><li>대출</li><li>예약</li></ul></div>'
        self.session.get.side_effect = [response(listing(book(counts=bad_counts))), response(detail(counts=bad_counts))]
        value = self.get(title="검증 도서")
        self.assertEqual(value.status_code, 502)
        self.assertIsNone(value.json["status"])
        self.assertIsNone(status_api_routes.STATUS_CACHE.get("yes24:gwanak:222"))

    def test_title_search_page_passes_the_identity_check(self):
        checked = yes24_status_html(response(listing(book("111"), book())), "yes24_search", "222")
        self.assertEqual(parse_yes24_status(checked, "222", "yes24_list"), {"owned": 3, "loaned": 1, "reserved": 2})
        for document in (listing(book("111")), listing(book(), book()), detail()):
            with self.assertRaises(RelayError):
                yes24_status_html(response(document), "yes24_search", "222")


# Minimal structures verified against the public sites on 2026-10-20. Keep only
# book identity and current counts; no descriptions, account fields, or loan IDs.
def cube_counts(loaned=1, total=3, reserved=2, kind="i2"):
    return f'<ul class="{kind}"><li><p>대출</p>{loaned}/{total}</li><li><p>예약</p>{reserved}</li><li>누적대출 99</li></ul>'


def cube_card(content_id="222", counts=None):
    return (f'<li class="item"><div class="subject"><a href="javascript:goView(\'{content_id}\',\'\',\'book\',\'N\');">검증 도서</a></div>'
            + (cube_counts() if counts is None else counts) + '</li>')


def cube_list(*cards):
    return '<html><body><ul id="detail_list" class="list typelist">' + ''.join(cards) + '</ul></body></html>'


def cube_detail(content_id="222", counts=None):
    return ('<html><body><div class="book_view"><div class="detail_info">'
            + (cube_counts(kind="state") if counts is None else counts) + '</div></div>'
            + f'<input type="hidden" name="book_num" value="{content_id}"></body></html>')


def gangnam_counts(owned=3, loaned=1, reserved=2):
    return (f'<div class="current"><span>보유 <strong>{owned}</strong></span>'
            f'<span>대출 <strong>{loaned}</strong></span><span>예약 <strong>{reserved}</strong></span></div>')


def gangnam_card(content_id="222", counts=None):
    return (f'<div class="book"><div class="list_info"><div class="book_title"><a href="book_detail.asp?book_num={content_id}">검증 도서</a></div>'
            + (gangnam_counts() if counts is None else counts) + '</div></div>')


def gangnam_list(*cards):
    return '<html><body><div class="contents book"><div class="book_list_body catalog">' + ''.join(cards) + '</div></div></body></html>'


def gangnam_detail(content_id="222", counts=None):
    return ('<html><body><div class="book_warp"><div class="book_info">'
            + (gangnam_counts() if counts is None else counts) + '</div></div>'
            + f'<input type="hidden" name="book_num" value="{content_id}"></body></html>')


def content_record(content_id="222", loaned=1, total=3, reserved=2):
    return {"contentsKey": content_id, "currentLoanCount": loaned, "contentsCopys": total, "currentResvCount": reserved}


def xml_record(content_id="222", loaned=1, total=3, reserved=2):
    return (f'<Contents><contentsKey>{content_id}</contentsKey><currentLoanCount>{loaned}</currentLoanCount>'
            f'<contentsCopys>{total}</contentsCopys><currentResvCount>{reserved}</currentResvCount></Contents>')


def xml_document(*records):
    return '<Map>' + ''.join(records) + '</Map>'


def api_response(value, content_type="application/json"):
    result = response(json.dumps(value) if not isinstance(value, str) else value)
    result.headers["Content-Type"] = content_type
    return result


def gangnam_response(document):
    result = response(document)
    result._content = document.encode("euc-kr")
    result.encoding = "euc-kr"
    return result


class BookcubeIdentityTests(unittest.TestCase):
    def test_list_uses_exact_card_identity_and_ignores_grid_copy(self):
        document = cube_list(cube_card("2220", cube_counts(8, 9, 7)), cube_card())
        document = document.replace('</body>', '<ul id="grid_list">' + cube_card(counts="") + '</ul></body>')
        self.assertEqual(parse_bookcube_status(document, "222"), {"loaned": 1, "total": 3, "reserved": 2})
        self.assertIsNone(parse_bookcube_status(cube_list(cube_card("2220")), "222"))

    def test_id_in_text_or_nearby_book_cannot_supply_counts(self):
        self.assertIsNone(parse_bookcube_status(cube_list(cube_card("111", cube_counts() + '222')), "222"))
        self.assertIsNone(parse_bookcube_status(cube_list(cube_card("111"), cube_card(counts="")), "222"))
        self.assertIsNone(parse_bookcube_status('<html><body>222' + cube_counts() + '</body></html>', "222"))

    def test_duplicate_cards_and_conflicting_links_are_ambiguous(self):
        self.assertIsNone(parse_bookcube_status(cube_list(cube_card(), cube_card()), "222"))
        conflicting = cube_card().replace('</li>', '<a href="/FxLibrary/product/view/?num=111">다른 책</a></li>', 1)
        self.assertIsNone(parse_bookcube_status(cube_list(conflicting), "222"))
        ambiguous = cube_card().replace("javascript:goView('222','','book','N');", "/FxLibrary/product/view/?num=222&amp;num=111")
        self.assertIsNone(parse_bookcube_status(cube_list(ambiguous), "222"))

    def test_detail_requires_matching_hidden_identity_and_own_state(self):
        self.assertEqual(parse_bookcube_detail_status(cube_detail(), "222"), {"loaned": 1, "total": 3, "reserved": 2})
        for document in (cube_detail("2220"), cube_detail().replace('name="book_num"', 'name="other"'), cube_counts(kind="state")):
            self.assertIsNone(parse_bookcube_detail_status(document, "222"))
        self.assertIsNone(parse_bookcube_detail_status(cube_detail().replace('</body>', '<input name="book_num" value="111"></body>'), "222"))
        self.assertIsNone(parse_bookcube_detail_status(cube_detail(counts=cube_card("111", cube_counts(kind="state"))), "222"))
        repeated = cube_detail().replace('</body>', '<input name="book_num" value="222"></body>')
        self.assertEqual(parse_bookcube_detail_status(repeated, "222"), {"loaned": 1, "total": 3, "reserved": 2})

    def test_missing_invalid_and_duplicate_counts_fail_but_explicit_zero_succeeds(self):
        invalid = (cube_counts(reserved=""), cube_counts(reserved=-1), cube_counts(total="1,2"),
                   cube_counts(loaned="oops"), cube_counts().replace('</ul>', '<li>예약 9</li></ul>'),
                   cube_counts() + cube_counts())
        for counts in invalid:
            with self.subTest(counts=counts):
                self.assertIsNone(parse_bookcube_status(cube_list(cube_card(counts=counts)), "222"))
                self.assertIsNone(parse_bookcube_detail_status(cube_detail(counts=counts.replace('class="i2"', 'class="state"')), "222"))
        self.assertEqual(parse_bookcube_detail_status(cube_detail(counts=cube_counts(0, 0, 0, "state")), "222"), {"loaned": 0, "total": 0, "reserved": 0})
        self.assertEqual(parse_bookcube_status(cube_list(cube_card(counts=cube_counts(0, 0, 0))), "222"), {"loaned": 0, "total": 0, "reserved": 0})


class GangnamIdentityTests(unittest.TestCase):
    def test_list_selects_requested_book_instead_of_prefix_or_parent(self):
        document = gangnam_list(gangnam_card("2220", gangnam_counts(9, 8, 7)), gangnam_card())
        self.assertEqual(parse_gangnam_status(document, "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        self.assertIsNone(parse_gangnam_status(gangnam_list(gangnam_card("2220")), "222"))
        self.assertIsNone(parse_gangnam_status(gangnam_list(gangnam_card("111"), gangnam_card(counts="")), "222"))

    def test_detail_requires_matching_identity_and_ignores_due_date_numbers(self):
        counts = gangnam_counts().replace('<div class="current">', '<div class="current"><span>대출예정일 <span><strong>2026-11-13</strong></span>')
        self.assertEqual(parse_gangnam_detail_status(gangnam_detail(counts=counts), "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        for document in (gangnam_detail("2220"), gangnam_detail().replace('name="book_num"', 'name="other"'), '보유 3 대출 1 예약 2'):
            self.assertIsNone(parse_gangnam_detail_status(document, "222"))
        self.assertIsNone(parse_gangnam_detail_status(gangnam_detail(counts=gangnam_card("111")), "222"))
        repeated = gangnam_detail().replace('</body>', '<input name="book_num" value="222"></body>')
        self.assertEqual(parse_gangnam_detail_status(repeated, "222"), {"owned": 3, "loaned": 1, "reserved": 2})
        self.assertIsNone(parse_gangnam_detail_status(repeated.replace('value="222"', 'value="111"', 1), "222"))

    def test_duplicates_conflicting_identity_and_partial_numbers_fail(self):
        self.assertIsNone(parse_gangnam_status(gangnam_list(gangnam_card(), gangnam_card()), "222"))
        conflicting = gangnam_card().replace('</a>', '</a><a href="book_detail.asp?book_num=111">다른 책</a>', 1)
        self.assertIsNone(parse_gangnam_status(gangnam_list(conflicting), "222"))
        for counts in (gangnam_counts(reserved=""), gangnam_counts(owned=-1), gangnam_counts(loaned="1.0"),
                       gangnam_counts().replace('</div>', '<span>보유 <strong>9</strong></span></div>'), gangnam_counts() + gangnam_counts()):
            with self.subTest(counts=counts):
                self.assertIsNone(parse_gangnam_status(gangnam_list(gangnam_card(counts=counts)), "222"))
                self.assertIsNone(parse_gangnam_detail_status(gangnam_detail(counts=counts), "222"))

    def test_explicit_zero_is_valid(self):
        expected = {"owned": 0, "loaned": 0, "reserved": 0}
        self.assertEqual(parse_gangnam_status(gangnam_list(gangnam_card(counts=gangnam_counts(0, 0, 0))), "222"), expected)
        self.assertEqual(parse_gangnam_detail_status(gangnam_detail(counts=gangnam_counts(0, 0, 0)), "222"), expected)


class PublicApiIdentityTests(unittest.TestCase):
    def test_json_selects_requested_record_instead_of_first_and_supports_dict(self):
        expected = {"loaned": 1, "total": 3, "reserved": 2}
        for parse in (parse_seoul_status, parse_sen_status):
            self.assertEqual(parse({"Contents": [content_record("111", 8, 9, 7), content_record()]}, "222"), expected)
            self.assertEqual(parse({"Contents": content_record()}, "222"), expected)

    def test_json_missing_wrong_duplicate_ids_and_empty_contents_are_failures(self):
        without_id = content_record(); without_id.pop("contentsKey")
        for parse in (parse_seoul_status, parse_sen_status):
            for data in ({"Contents": {}}, {"Contents": []}, {"Contents": content_record("2220")},
                         {"Contents": without_id}, {"Contents": [content_record(), content_record()]}, content_record()):
                with self.subTest(parse=parse.__name__, data=data):
                    self.assertIsNone(parse(data, "222"))

    def test_json_all_counts_must_be_explicit_integers(self):
        for parse in (parse_seoul_status, parse_sen_status):
            for key in ("currentLoanCount", "contentsCopys", "currentResvCount"):
                for value in (None, "", -1, True, False, 1.5, "1.0", "-1", "1,2", [], {}):
                    record = content_record(); record[key] = value
                    with self.subTest(parse=parse.__name__, key=key, value=value):
                        self.assertIsNone(parse({"Contents": record}, "222"))
                record = content_record(); record.pop(key)
                self.assertIsNone(parse({"Contents": record}, "222"))
            self.assertEqual(parse({"Contents": content_record(loaned=0, total="0", reserved=0)}, "222"), {"loaned": 0, "total": 0, "reserved": 0})

    def test_xml_uses_same_record_for_id_and_all_counts(self):
        self.assertEqual(parse_sen_xml_status(xml_document(xml_record("111", 8, 9, 7), xml_record()), "222"), {"loaned": 1, "total": 3, "reserved": 2})
        self.assertEqual(parse_sen_xml_status(xml_document(xml_record(loaned=0, total=0, reserved=0)), "222"), {"loaned": 0, "total": 0, "reserved": 0})
        for document in (xml_document(xml_record("2220")), xml_document(xml_record(), xml_record()),
                         xml_document(xml_record().replace('<contentsKey>222</contentsKey>', '')),
                         xml_document(xml_record().replace('<currentResvCount>2</currentResvCount>', '')),
                         xml_document(xml_record().replace('</Contents>', '<contentsCopys>9</contentsCopys></Contents>')),
                         xml_document(xml_record().replace('</Contents>', '<contentsKey>222</contentsKey></Contents>')),
                         xml_document(xml_record(loaned=-1)), xml_document(xml_record(total="1.0")),
                         '<Map><Contents><contentsKey>222</contentsKey></Contents><currentLoanCount>1</currentLoanCount><contentsCopys>3</contentsCopys><currentResvCount>2</currentResvCount></Map>',
                         '<!DOCTYPE Map [<!ENTITY id "222">]><Map><Contents><contentsKey>&id;</contentsKey></Contents></Map>'):
            with self.subTest(document=document):
                self.assertIsNone(parse_sen_xml_status(document, "222"))


class OtherStatusRouteTests(unittest.TestCase):
    def setUp(self):
        self.network = patch("requests.sessions.Session.request", side_effect=AssertionError("Offline test attempted network"))
        self.network.start(); self.addCleanup(self.network.stop)
        self.addCleanup(status_api_routes.STATUS_CACHE.clear)
        status_api_routes.STATUS_CACHE.clear()
        app = Flask("other-status-integrity-tests"); app.register_blueprint(status_api_routes.status_api_bp)
        self.client = app.test_client(); self.session = MagicMock()
        self.transport = patch.object(status_api_routes, "get_status_session", return_value=self.session)
        self.transport.start(); self.addCleanup(self.transport.stop)

    def get(self, route):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.client.get(route)

    def test_wrong_detail_and_fallback_never_cache_another_book(self):
        cases = (
            ("/api/bookcube_status?library_code=geumcheon&content_id=222", "bookcube:geumcheon:222", cube_detail("111"), cube_list(cube_card("2220", cube_counts(8, 9, 7)))),
            ("/api/gangnam_status?library_code=gangnam&content_id=222", "gangnam:gangnam:222", gangnam_detail("111"), gangnam_list(gangnam_card("2220", gangnam_counts(9, 8, 7)))),
        )
        for route, key, wrong_detail, wrong_list in cases:
            with self.subTest(route=route):
                self.session.get.reset_mock()
                encode = gangnam_response if route.startswith('/api/gangnam_status') else response
                self.session.get.side_effect = [encode(wrong_detail), encode(wrong_list)] * 2
                for _ in range(2):
                    self.assertEqual(self.get(route).status_code, 502)
                    self.assertIsNone(status_api_routes.STATUS_CACHE.get(key))
                self.assertEqual(self.session.get.call_count, 4)

    def test_correct_requested_fallback_is_cached(self):
        for route, key, bad, good, expected in (
            ("/api/bookcube_status?library_code=geumcheon&content_id=222", "bookcube:geumcheon:222", cube_detail("111"), cube_list(cube_card("111"), cube_card()), {"loaned": 1, "total": 3, "reserved": 2}),
            ("/api/gangnam_status?library_code=gangnam&content_id=222", "gangnam:gangnam:222", gangnam_detail("111"), gangnam_list(gangnam_card("111"), gangnam_card()), {"owned": 3, "loaned": 1, "reserved": 2}),
        ):
            with self.subTest(route=route):
                encode = gangnam_response if route.startswith('/api/gangnam_status') else response
                self.session.get.reset_mock(); self.session.get.side_effect = [encode(bad), encode(good)]
                value = self.get(route)
                self.assertEqual(value.status_code, 200); self.assertEqual(value.json["status"], expected)
                self.assertEqual(self.get(route).json, value.json); self.assertEqual(self.session.get.call_count, 2)

    def test_gangnam_asks_one_page_at_a_time_title_search_first(self):
        # Asking the detail page and the title search at once (12-22) left a request open while
        # the next book was asked; the morning record's 강남 failures rose from about 1 in 100 to
        # about 1 in 4. One request at a time, the quick title search first.
        import threading
        lock = threading.Lock()
        open_now, most_open, asked = [0], [0], []

        def answering(pages):
            def fake_get(url, **kwargs):
                with lock:
                    open_now[0] += 1
                    most_open[0] = max(most_open[0], open_now[0])
                kind = "detail" if "book_detail.asp" in url else "search" if "strSearch" in url else "list"
                asked.append(kind)
                try:
                    return gangnam_response(pages[kind])
                finally:
                    with lock:
                        open_now[0] -= 1
            return fake_get

        route = "/api/gangnam_status?library_code=gangnam&content_id=222&title=%EA%B2%80%EC%A6%9D"
        found = {"owned": 3, "loaned": 1, "reserved": 2}
        cases = (
            ("the title search has the book", {"search": gangnam_list(gangnam_card("111"), gangnam_card())}, ["search"]),
            ("only the detail page has it", {"search": gangnam_list(gangnam_card("111")), "detail": gangnam_detail()}, ["search", "detail"]),
        )
        for label, pages, order in cases:
            with self.subTest(label):
                status_api_routes.STATUS_CACHE.clear()
                asked.clear(); most_open[0] = 0
                self.session.get.reset_mock(); self.session.get.side_effect = answering(pages)
                value = self.get(route)
                self.assertEqual(value.status_code, 200)
                self.assertEqual(value.json["status"], found)
                self.assertEqual(asked, order)
                self.assertEqual(most_open[0], 1)
                self.assertEqual(open_now[0], 0, "no request is left open once the answer is sent")

        # Without a title (an older link) the detail page is asked first, as before 12-22.
        status_api_routes.STATUS_CACHE.clear(); asked.clear()
        self.session.get.side_effect = answering({"detail": gangnam_detail()})
        self.assertEqual(self.get("/api/gangnam_status?library_code=gangnam&content_id=222").json["status"], found)
        self.assertEqual(asked, ["detail"])

    def test_public_api_wrong_missing_or_duplicate_record_is_failure_not_cached_zero(self):
        for route, key in (("/api/seoul_status?content_id=222", "seoul:222"), ("/api/sen_status?library_code=sen_owned&content_id=222", "sen:sen_owned:222")):
            for data in ({"Contents": {}}, {"Contents": content_record("2220")}, {"Contents": [content_record(), content_record()]}, {"Contents": {"contentsKey": "222"}}):
                with self.subTest(route=route, data=data):
                    self.session.get.reset_mock(); self.session.get.side_effect = None; self.session.get.return_value = api_response(data)
                    for _ in range(2):
                        value = self.get(route); self.assertEqual(value.status_code, 502); self.assertIsNone(value.json["status"])
                        self.assertIsNone(status_api_routes.STATUS_CACHE.get(key))
                    self.assertEqual(self.session.get.call_count, 2)

    def test_duplicate_json_fields_and_invalid_xml_counts_do_not_cache(self):
        duplicate = '{"Contents":{"contentsKey":"222","contentsCopys":3,"contentsCopys":9,"currentLoanCount":1,"currentResvCount":2}}'
        for route, key in (("/api/seoul_status?content_id=222", "seoul:222"), ("/api/sen_status?library_code=sen_owned&content_id=222", "sen:sen_owned:222")):
            self.session.get.return_value = api_response(duplicate)
            self.assertEqual(self.get(route).status_code, 502); self.assertIsNone(status_api_routes.STATUS_CACHE.get(key))
        self.session.get.return_value = api_response(xml_document(xml_record(reserved="")), "application/xhtml+xml")
        self.assertEqual(self.get('/api/sen_status?library_code=sen_owned&content_id=222').status_code, 502)
        self.assertIsNone(status_api_routes.STATUS_CACHE.get('sen:sen_owned:222'))

    def test_explicit_zero_success_is_cached_and_subscription_contract_is_unchanged(self):
        cases = (
            ("/api/bookcube_status?library_code=geumcheon&content_id=222", response(cube_detail(counts=cube_counts(0, 0, 0, "state")))),
            ("/api/gangnam_status?library_code=gangnam&content_id=222", gangnam_response(gangnam_detail(counts=gangnam_counts(0, 0, 0)))),
            ("/api/seoul_status?content_id=222", api_response({"Contents": content_record(loaned=0, total=0, reserved=0)})),
            ("/api/sen_status?library_code=sen_owned&content_id=222", api_response(xml_document(xml_record(loaned=0, total=0, reserved=0)), "application/xhtml+xml")),
        )
        for route, value in cases:
            with self.subTest(route=route):
                self.session.get.reset_mock(); self.session.get.side_effect = None; self.session.get.return_value = value
                first = self.get(route); self.assertEqual(first.status_code, 200)
                self.assertEqual(set(first.json["status"].values()), {0})
                self.assertEqual(self.get(route).json, first.json); self.assertEqual(self.session.get.call_count, 1)
        self.session.get.reset_mock()
        subs = self.get('/api/sen_status?library_code=sen_subs&content_id=unlimited')
        self.assertEqual(subs.status_code, 200); self.assertEqual(subs.json["status"], {"loaned": 0, "total": 1, "reserved": 0})
        self.session.get.assert_not_called()


class AuthorIdentityTests(unittest.TestCase):
    def test_role_letters_within_names_are_preserved(self):
        for author in ("더글러스 애덤스", "저스틴 크로닌", "한강", "김민역", "저우하오후이"):
            with self.subTest(author=author):
                self.assertEqual(clean_author_display(author), author)
                self.assertEqual(normalize_author(author), author.replace(" ", ""))

    def test_roles_require_metadata_boundaries(self):
        variants = ("더글러스 애덤스 저", "더글러스 애덤스 지음", "더글러스 애덤스 (지은이)",
                    "더글러스 애덤스 [저]", "지은이: 더글러스 애덤스", "저자 더글러스 애덤스",
                    "<더글러스 애덤스>저", "&lt;더글러스 애덤스&gt; 저", "<span>더글러스 애덤스</span> 저")
        for author in variants:
            with self.subTest(author=author):
                self.assertEqual(clean_author_display(author), "더글러스 애덤스")
                self.assertEqual(normalize_author(author), "더글러스애덤스")
        self.assertEqual(clean_author_display("김민역"), "김민역")
        self.assertEqual(clean_author_display("김민역 역"), "김민역")
        self.assertEqual(clean_author_display("한강저"), "한강저")

    def test_primary_author_separators_and_aliases_stay_compatible(self):
        for separator in ("/", ",", ";", "|", "·"):
            self.assertEqual(clean_author_display(f"더글러스 애덤스 저{separator}김철수 역"), "더글러스 애덤스")
        for author in ("프리다 맥파든 지음, 황성연 옮김", "프라다 맥파든", "Freida McFadden"):
            self.assertEqual(normalize_author(author), "프리다맥파든")
            self.assertEqual(clean_author_display(author), "프리다 맥파든")
        self.assertEqual(normalize_author("Andy Weir"), normalize_author("앤디 위어 저"))

    def test_same_title_different_authors_remain_separate(self):
        # The former global deletion collapsed these distinct names to 더러스.
        items = [LiveSearchResult(title="같은 제목", author=author, library_code=str(index))
                 for index, author in enumerate(("더글러스 애덤스", "더러스 애덤스"))]
        merged = merge_live_results(items)
        self.assertEqual(len(merged), 2)
        self.assertEqual({item["author"] for item in merged}, {"더글러스 애덤스", "더러스 애덤스"})

    def test_same_author_role_variants_merge_with_intact_display(self):
        items = [LiveSearchResult(title="검증 도서", author=author, library_code=str(index))
                 for index, author in enumerate(("저스틴 크로닌", "저스틴 크로닌 저", "<저스틴 크로닌> 지음"))]
        merged = merge_live_results(items)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["author"], "저스틴 크로닌")
        self.assertEqual(merged[0]["counts"]["total"], 3)
        for item in items:
            display = clean_author_display(item.author)
            self.assertEqual(result_group_key(item.as_dict()), result_group_key({"title": item.title, "author": display}))

    def test_yes24_connector_preserves_names_before_merging(self):
        connector = Yes24Connector()
        for author in ("로버트 저메키스", "더글러스 애덤스", "저스틴 크로닌"):
            with self.subTest(author=author):
                document = listing('<div class="bx"><p class="tit">'
                                   '<a href="/ebook/detail/?goods_id=222">검증 도서</a></p>'
                                   f'<p class="writer">{author} 저/김철수 역</p></div>')
                items = connector._parse_results(document, "https://offline.example", "gwanak", {"library_name": "검증도서관"})
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0].author, author)
                self.assertEqual(merge_live_results(items)[0]["author"], author)


class AuthorTailTests(unittest.TestCase):
    """'외 1명', '등저' and 〈 〉 after the first author do not split one book into two cards."""

    def test_trailing_co_author_marks_are_dropped(self):
        for author, key in (("기시미 이치로외 1명", "기시미이치로"), ("최재천 외 6명", "최재천"),
                            ("최인호 외", "최인호"), ("김영하외 2명", "김영하"),
                            ("알랭 드 보통 등저", "알랭드보통"), ("후안 호세 미야스 외/남진희 역", "후안호세미야스"),
                            ("KBS〈명견만리〉제작진", "kbs명견만리")):
            with self.subTest(author=author):
                self.assertEqual(normalize_author(author), key)

    def test_names_that_only_look_like_marks_stay_whole(self):
        for author in ("이외수", "이등", "말콤 글래드웰", "저스틴 게이츠", "한강"):
            with self.subTest(author=author):
                self.assertEqual(normalize_author(author), author.replace(" ", ""))

    def test_same_book_with_and_without_co_author_mark_is_one_card(self):
        plain = LiveSearchResult(library_code="a", library_name="A", platform="Kyobo", title="미움받을 용기",
                                 author="기시미 이치로", publisher="인플루엔셜")
        marked = LiveSearchResult(library_code="b", library_name="B", platform="Kyobo", title="미움받을 용기",
                                  author="기시미 이치로외 1명", publisher="인플루엔셜")
        self.assertEqual(result_group_key(plain.as_dict()), result_group_key(marked.as_dict()))


class ShorterTitleQueryTests(unittest.TestCase):
    """Which end of a '제목 저자' phrase the one extra request leaves out."""

    def test_author_at_either_end(self):
        from live_search.connectors.common import title_fallback_query
        for query, shorter in (("채식주의자 한강", "채식주의자"), ("한강 채식주의자", "채식주의자"),
                               ("김영하 살인자의 기억법", "살인자의 기억법"),
                               ("마이클 샌델 정의란 무엇인가", "정의란 무엇인가"),
                               ("사피엔스 유발 하라리", "사피엔스"),
                               # No known author: the last word, as before.
                               ("불편한 편의점", "불편한"), ("이기적 유전자 도킨스", "이기적 유전자"),
                               # Author names that are everyday words never count as a leading author.
                               ("이상 날개", "이상")):
            with self.subTest(query=query):
                self.assertEqual(title_fallback_query(query, "title_author"), shorter)

    def test_one_word_and_single_box_searches_have_no_extra_request(self):
        from live_search.connectors.common import title_fallback_query
        self.assertEqual(title_fallback_query("채식주의자", "title_author"), "")
        self.assertEqual(title_fallback_query("한강 채식주의자", "title"), "")
        self.assertEqual(title_fallback_query("한강 채식주의자", "author"), "")


class RemainingAuthorVariantTests(unittest.TestCase):
    """Production teams, a role glued to the translator, middle initials and coauthor order."""

    @staticmethod
    def row(title, author, publisher, code):
        return LiveSearchResult(title=title, author=author, publisher=publisher, library_code=code,
                                library_name=code, platform="Kyobo")

    def cards(self, rows):
        return [(item["author"], item["counts"]["total"]) for item in merge_live_results(rows)]

    def test_production_team_spellings_are_one_card(self):
        rows = [self.row("명견만리 - 공존의 시대 편", "KBS 제작진", "인플루엔셜", "a"),
                self.row("명견만리: 공존의 시대 편", "KBS 〈명견만리〉 제작팀", "인플루엔셜", "b"),
                self.row("명견만리 - 공존의 시대 편", "<KBS [명견만리] 제작진> 저", "인플루엔셜", "c"),
                self.row("명견만리_미래의 기회편", "KBS 명견만리", "인플루엔셜", "d"),
                self.row("명견만리: 미래의 기회 편", "KBS 명견만리 제작팀", "인플루엔셜", "e")]
        self.assertEqual(sorted(count for _author, count in self.cards(rows)), [2, 3])

    def test_role_glued_to_translator_is_cut(self):
        for author, key, shown in (("팀 마샬 저김미선", "팀마샬", "팀 마샬"), ("에릭 와이너 저김하현", "에릭와이너", "에릭 와이너")):
            with self.subTest(author=author):
                self.assertEqual(normalize_author(author), key)
                self.assertEqual(clean_author_display(author), shown)

    def test_middle_initial_is_dropped(self):
        self.assertEqual(normalize_author("패트릭 J. 맥기니스 지음 ;이영래 옮김"), normalize_author("패트릭 맥기니스"))
        # Leading initials are the name itself.
        self.assertEqual(normalize_author("J. R. R. 톨킨"), "jrr톨킨")
        self.assertEqual(normalize_author("J.K. 롤링"), "jk롤링")

    def test_names_that_only_look_like_these_forms_stay_whole(self):
        for author in ("말콤 글래드웰", "저스틴 게이츠", "저스틴 크로닌", "이외수", "이등", "김민역", "한강",
                       "저우하오후이", "글렌 벡", "조지 R. R. 마틴"):
            with self.subTest(author=author):
                expected = author.replace(" ", "").lower()
                if author == "조지 R. R. 마틴":
                    expected = "조지마틴"
                self.assertEqual(normalize_author(author), expected)
        # A person whose name starts the title is not a production team.
        self.assertTrue(result_group_key({"title": "최재천의 공부", "author": "최재천"}).endswith("|최재천"))
        self.assertTrue(result_group_key({"title": "한강의 기적", "author": "한강"}).endswith("|한강"))

    def test_coauthor_order_is_one_card_with_the_main_authors_name(self):
        rows = [self.row("코로나 사피엔스", "최재천", "인플루엔셜", code) for code in "abc"]
        rows.append(self.row("코로나 사피엔스", "장하준(Ha-Joon Chang), 최재천, 최재붕, 홍기빈", "인플루엔셜", "d"))
        for order in (rows, rows[::-1]):
            items = merge_live_results(order)
            self.assertEqual([(item["author"], item["counts"]["total"]) for item in items], [("최재천", 4)])
            self.assertEqual(items[0]["group_aliases"], ["meta:코로나사피엔스|장하준"])

    def test_coauthor_merge_needs_the_same_title_publisher_and_a_shared_name(self):
        other_publisher = [self.row("코로나 사피엔스", "최재천", "인플루엔셜", "a"),
                           self.row("코로나 사피엔스", "장하준, 최재천", "다른출판사", "b")]
        unrelated = [self.row("미움받을 용기", "기시미 이치로", "인플루엔셜", "a"),
                     self.row("미움받을 용기", "이재헌", "로이북스", "b"),
                     self.row("말센스", "셀레스트 헤들리", "스몰빅라이프", "c"),
                     self.row("말센스", "라이프랩", "스몰빅라이프", "d")]
        translator = [self.row("지리의 힘", "팀 마샬", "사이", "a"),
                      self.row("지리의 힘", "김미선", "사이", "b"),
                      self.row("지리의 힘", "팀 마샬 지음, 김미선 옮김", "사이", "c")]
        self.assertEqual(len(merge_live_results(other_publisher)), 2)
        self.assertEqual(len(merge_live_results(unrelated)), 4)
        # A translator listed after the author is not a coauthor.
        self.assertEqual(sorted(count for _a, count in self.cards(translator)), [1, 2])
        self.assertEqual(author_names("팀 마샬 지음, 김미선 옮김"), {"팀마샬"})

    def test_detail_page_counts_the_coauthor_listing(self):
        import live_search_routes
        target = {"title": "코로나 사피엔스", "author": "최재천", "publisher": "인플루엔셜"}
        listing = {"title": "코로나 사피엔스", "author": "장하준(Ha-Joon Chang), 최재천, 최재붕", "publisher": "인플루엔셜"}
        self.assertTrue(live_search_routes._same_book_family_with_author(target, listing))
        self.assertFalse(live_search_routes._same_book_family_with_author(
            target, {"title": "코로나 사피엔스", "author": "장하준", "publisher": "인플루엔셜"}))

    def test_early_card_under_an_alias_keeps_its_full_data(self):
        payload = {"items": [{"group_key": f"meta:책{i}|가", "title": f"책{i}", "author": "가", "libraries": []}
                             for i in range(3)], "meta": {}}
        payload["items"][2]["group_aliases"] = ["meta:책2|나"]
        from live_search import service
        page = service._slice_response(payload, "", 1, 0, False, keep_keys={"meta:책2|나"})
        self.assertEqual([item["group_key"] for item in page["items"]], ["meta:책0|가", "meta:책2|가"])


class SenTitleFallbackTests(unittest.TestCase):
    """서울시교육청 matches titles only: the search without the last word goes out alongside, used only after an empty answer."""

    def run_search(self, query, field="title_author", found=("채식주의자",), lib_code="sen"):
        from live_search.connectors.public_api import SenConnector
        connector = SenConnector()
        calls = []

        def fake(lib, config, words, limit, timeout):
            calls.append(words)
            if words in found:
                return [LiveSearchResult(library_code=lib, library_name="서울시교육청", platform="SeoulEducation",
                                         title=words, author="한강")]
            return []
        method = "_search_subs" if lib_code == "sen_subs" else "_search_owned"
        with patch.object(SenConnector, method, side_effect=fake):
            results = connector.search_library(lib_code, {}, query, field, 20, 5.0)
        return calls, [r.title for r in results]

    def test_title_and_author_phrase_retries_title_alone_after_zero(self):
        for lib_code in ("sen", "sen_subs"):
            with self.subTest(lib_code=lib_code):
                calls, titles = self.run_search("채식주의자 한강", lib_code=lib_code)
                self.assertEqual((sorted(calls), titles), (["채식주의자", "채식주의자 한강"], ["채식주의자"]))

    def test_found_phrase_keeps_its_own_answer(self):
        calls, titles = self.run_search("불편한 편의점", found=("불편한 편의점", "불편한"))
        self.assertEqual(titles, ["불편한 편의점"])
        self.assertIn("불편한 편의점", calls)

    def test_extra_request_goes_out_alongside_not_after(self):
        import threading
        from live_search.connectors.public_api import SenConnector
        both_started = threading.Barrier(2, timeout=2)

        def fake(lib, config, words, limit, timeout):
            both_started.wait()  # breaks (and fails) if the second request waits for the first
            return [] if words == "채식주의자 한강" else [LiveSearchResult(
                library_code=lib, library_name="서울시교육청", platform="SeoulEducation", title=words, author="한강")]
        with patch.object(SenConnector, "_search_owned", side_effect=fake):
            results = SenConnector().search_library("sen", {}, "채식주의자 한강", "title_author", 20, 5.0)
        self.assertEqual([r.title for r in results], ["채식주의자"])

    def test_one_word_and_single_box_searches_send_one_request(self):
        self.assertEqual(self.run_search("없는책"), (["없는책"], []))
        self.assertEqual(self.run_search("채식주의자 한강", field="title"), (["채식주의자 한강"], []))

    def test_failed_retry_keeps_the_honest_zero(self):
        from live_search.connectors.public_api import SenConnector
        def fake(lib, config, words, limit, timeout):
            if words == "채식주의자":
                raise requests.Timeout("slow")
            return []
        with patch.object(SenConnector, "_search_owned", side_effect=fake):
            self.assertEqual(SenConnector().search_library("sen", {}, "채식주의자 한강", "title_author", 20, 5.0), [])


class VolumeTitleGroupingTests(unittest.TestCase):
    """1-5·1-6: '제목: ○○ 편' names a volume, not a subtitle to drop."""

    @staticmethod
    def merge(rows):
        items = [LiveSearchResult(title=title, author=author, library_code=f"lib{index}")
                 for index, (title, author) in enumerate(rows)]
        return merge_live_results(items)

    def test_myeonggyeonmanri_volumes_stay_apart(self):
        team = "KBS 명견만리 제작팀"
        volumes = ["불평등, 병리, 금융, 지역 편", "정치, 생애, 직업, 탐구 편",
                   "인구, 경제, 북한, 의료 편", "새로운 사회 편"]
        merged = self.merge([(f"명견만리: {volume}", team) for volume in volumes for _ in range(2)])
        self.assertEqual(len(merged), 4)
        self.assertTrue(all(len(item["libraries"]) == 2 for item in merged))

    def test_same_volume_with_or_without_colon_merges(self):
        rows = [("명견만리: 윤리, 기술, 중국, 교육 편", "KBS 명견만리 제작팀")] * 2
        rows += [("명견만리 윤리, 기술, 중국, 교육 편", "KBS 명견만리 제작팀")]
        rows += [("명견만리 - 미래의 가치 편", "KBS 명견만리 제작팀"), ("명견만리 미래의 가치 편", "KBS 명견만리 제작팀")]
        merged = self.merge(rows)
        self.assertEqual(sorted(len(item["libraries"]) for item in merged), [2, 3])
        self.assertEqual(result_group_key({"title": "벌거벗은 한국사: 근현대편", "author": "tvN"}),
                         result_group_key({"title": "벌거벗은 한국사 근현대편", "author": "tvN"}))

    def test_other_titles_group_as_before(self):
        cases = [
            ("미움받을 용기", "미움받을 용기(200만 부 기념 스페셜 에디션)", True),
            ("미움받을 용기", "미움받을 용기 2", False),
            ("토지 1", "토지 2", False),
            ("채식주의자", "채식주의자: 한강 연작소설", True),
            ("불편한 편의점 2", "불편한 편의점 2(단풍 에디션)", True),
            ("테스트 제목", "테스트 제목-부제", True),
            ("편의점 인간", "편의점 인간: 무라타 사야카 장편소설", True),
        ]
        for left, right, same in cases:
            with self.subTest(left=left, right=right):
                keys = [result_group_key({"title": title, "author": "같은 저자"}) for title in (left, right)]
                self.assertEqual(keys[0] == keys[1], same)


class VolumeLinkTests(unittest.TestCase):
    """12-21: '토지' opened volume 15. One side only, or another number, is never the same book."""

    def test_volume_rule(self):
        from live_search.normalizer import volumes_differ
        cases = [
            ("토지", "토지. 15(4부 3권)", True),
            ("토지 1", "토지 15", True),
            ("고구려", "고구려 6 : 한의 바다", True),
            ("카라마조프가의 형제들", "카라마조프가의 형제들2", True),
            ("무궁화꽃이 피었습니다", "무궁화꽃이 피었습니다. 1권", True),
            ("1Q84", "1Q84. 1", True),
            ("고양이", "고양이: 1", True),
            ("장미의 이름", "장미의 이름(하)", True),
            ("푸코의 진자", "푸코의 진자(상)ㅣ세계문학 267", True),
            ("전쟁과 평화", "전쟁과 평화(6권,완결)", True),
            ("토지", "동화 토지 1부 1", True),
            ("토지 15", "토지. 15(4부 3권)", False),
            ("고구려 6", "고구려. 6: 구부의 꿈", False),
            ("장미의 이름 하", "장미의 이름(하)", False),
            ("1984", "1984", False),
            ("1984", "1984 (한글판)", False),
            ("1Q84", "1Q84", False),
            ("트렌드 코리아", "트렌드 코리아 2018", False),
            ("거의 모든 것의 역사", "거의 모든 것의 역사 2.0", False),
            ("변신", "변신 (BESTSELLER WORLDBOOK 56)", False),
        ]
        for left, right, differ in cases:
            with self.subTest(left=left, right=right):
                self.assertEqual(volumes_differ(left, right), differ)
                self.assertEqual(volumes_differ(right, left), differ)

    def find(self, target, titles):
        import live_search_routes
        items = [{"title": title, "author": "박경리", "publisher": "출판사", "image_url": "https://same/cover.jpg",
                  "libraries": [{"code": "mapo"}], "counts": {"total": 1},
                  "group_key": result_group_key({"title": title, "author": "박경리"})} for title in titles]
        queries = []

        def search(**kwargs):
            queries.append(kwargs["query"])
            return {"items": items, "meta": {}}

        with patch.object(live_search_routes, "live_search", side_effect=search):
            return live_search_routes._find_complete_live_book(target), queries

    def test_book_page_never_takes_another_volume(self):
        import live_search_routes
        target = {"title": "토지", "author": "박경리", "publisher": "출판사"}
        with self.assertRaises(live_search_routes.LiveVolumesOnly):
            self.find(target, ["토지. 1", "토지. 15(4부 3권)"])
        self.assertEqual(self.find(target, ["토지. 1", "토지"])[0]["title"], "토지")
        book, queries = self.find({**target, "title": "토지 15", "work": "토지"}, ["토지. 1", "토지. 15(4부 3권)"])
        self.assertEqual(book["title"], "토지. 15(4부 3권)")
        self.assertIn("토지", queries)
        self.assertNotIn("소설", self.find({**target, "title": "토지 15", "work": "소설"}, ["토지 15"])[1])

    def test_book_pages_say_the_volume_their_links_open(self):
        import app_search
        import seo_books
        from live_search.normalizer import volumes_differ
        client = app_search.app.test_client()
        page = client.get("/books/토지").get_data(as_text=True)
        self.assertIn('<h1 class="detail-title">토지 15</h1>', page)
        self.assertIn("토지 다른 권", page)
        for book in seo_books.get_seo_books():
            matched = (book.get("snapshot") or {}).get("matched_title")
            if matched:
                self.assertFalse(volumes_differ(book["link_title"], matched), (book["link_title"], matched))
        self.assertEqual(seo_books.get_seo_book_by_slug("1984")["link_title"], "1984")

    def test_catalog_check_keeps_a_page_and_its_volume(self):
        import build_seo_book_catalog as builder
        libraries = [{"code": "mapo", "short": "마포"}, {"code": "gangnam", "short": "강남"}, {"code": "nowon", "short": "노원"}]
        items = [{"title": title, "author": "박경리", "publisher": "출판사", "image_url": "https://same/cover.jpg",
                  "libraries": libraries, "counts": {}} for title in ("토지. 1", "토지. 15(4부 3권)")]
        candidate = {"title": "토지", "author": "박경리"}
        with patch.object(builder, "live_search", return_value={"items": items}):
            self.assertIsNone(builder._check(candidate)[0], "a new title is not tied to a volume")
            kept = builder._check(candidate, {"matched_title": "토지 15"})[0]
        self.assertEqual((kept["title"], kept["matched_title"]), ("토지", "토지. 15(4부 3권)"))


class BookIdentityTests(unittest.TestCase):
    """12-29: /books/시크릿 showed 『위대한 시크릿』: a title that only held the page's title was
    taken for the same book, in the first 20 results, before the real one (40th) was looked at."""

    def test_words_before_or_after_the_title_make_another_book(self):
        import seo_books
        other = seo_books.other_book
        for title, author, found in [
            ("시크릿", "론다 번", "위대한 시크릿"),
            ("일기", "황정은", "작은 일기"),
            ("몰입의 즐거움", "미하이 칙센트미하이", "달리기, 몰입의 즐거움"),
            ("자본론", "카를 마르크스", "피케티가 되살린 마르크스 자본론"),
            ("딥 워크", "칼 뉴포트", "디지털 미니멀리즘 : 딥 워크를 뛰어넘는 삶의 원칙"),
            ("풍수", "김진명", "풍수전쟁"),
            ("티핑 포인트", "말콤 글래드웰", "티핑 포인트의 설계자들"),
            ("사라진 스푼", "샘 킨", "청소년을 위한 사라진 스푼"),
            ("더 골", "엘리 골드렛", "The Goal(더 골)(만화판)"),
            ("자전거 도둑", "박완서", "The Bicycle Thief 세트 영어로 읽는 자전거 도둑"),
            ("삼총사", "알렉상드르 뒤마", "삼총사 브라젤론 자작"),
        ]:
            self.assertTrue(other(title, author, found), (title, found))
        for title, author, found in [
            ("시크릿", "론다 번", "시크릿"),
            ("어른답게 말합니다", "강원국", "강원국의 어른답게 말합니다"),
            ("서양철학사", "버트런드 러셀", "러셀 서양철학사"),
            ("반야심경 강의", "법륜", "법륜 스님의 반야심경 강의"),
            ("민중의 적", "헨릭 입센", "영어고전335 헨릭 입센의 민중의 적(English Classics335 An Enemy of the People)"),
            ("허생전", "박지원", "양반전·허생전·호질 외"),
            ("향연", "플라톤", "소크라테스의 변명/국가/향연"),
            ("토지", "박경리", "토지. 15(4부 3권)"),
            ("백치", "도스토옙스키", "백치1"),
            ("겨울 나그네", "최인호", "겨울나그네 1"),
            ("데미안", "헤르만 헤세", "데미안 : 나를 찾아가는 길"),
            ("마켓 사이클의 법칙", "하워드 막스", "하워드 막스 투자와 마켓 사이클의 법칙"),  # by hand
        ]:
            self.assertEqual(other(title, author, found), "", (title, found))

    def test_catalog_check_looks_past_a_similar_book_for_the_right_one(self):
        import live_search.service  # noqa: F401  (search timeouts read before the builder sets its own)
        with patch.dict(os.environ):
            import build_seo_book_catalog as builder
        libraries = [{"code": code, "short": code} for code in ("mapo", "gangnam", "nowon")]
        filler = [{"title": f"허즈번드 시크릿 {n}", "author": "리안 모리아티", "libraries": libraries, "counts": {}}
                  for n in range(25)]
        items = [{"title": "위대한 시크릿", "author": "론다 번", "publisher": "알에이치코리아", "image_url": "https://x/c.jpg",
                  "libraries": libraries, "counts": {}}, *filler,
                 {"title": "시크릿", "author": "론다 번", "publisher": "살림Biz", "image_url": "https://x/s.jpg",
                  "libraries": libraries, "counts": {}}]
        with patch.object(builder, "live_search", return_value={"items": items, "total": len(items)}):
            record = builder._check({"title": "시크릿", "author": "론다 번"})[0]
        self.assertEqual((record["matched_title"], record["publisher"]), ("시크릿", "살림Biz"))

    def test_edition_marks_and_part_of_the_author_name_stay_the_same_book(self):
        import seo_books
        for title, author, found in [
            ("코스모스", "칼 세이건", "칼 세이건의 코스모스"),
            ("코스모스", "칼 세이건", "[큰글자도서] 코스모스"),
            ("채식주의자", "한강", "(개정판) 채식주의자"),
            ("채식주의자", "한강", "리커버 채식주의자"),
            ("자전거 도둑", "박완서", "영어로 읽는 자전거 도둑"),
        ]:
            self.assertEqual(seo_books.other_book(title, author, found), "", (title, found))
        self.assertTrue(seo_books.other_book("예브게니 오네긴", "푸시킨", "예브게니 오네긴 5-6부"))
        self.assertTrue(seo_books.other_book("코스모스", "칼 세이건", "[큰글자도서] 우주의 코스모스"))

    def test_language_of_the_edition(self):
        import seo_books
        for found, label in [
            ("삼총사 / The Three Musketeers (영문판)", "영문판"),
            ("셜록 홈즈의 모험 - 영어 원서로 보는 고전 소설", "영문판"),
            ("영어고전335 헨릭 입센의 민중의 적(English Classics335 An Enemy of the People)", "영문판"),
            ("베니스에서의 죽음 (Der Tod in Venedig) 고품격 원작 독일어판", "독일어판"),
            ("미 비포 유(Me Before You)", ""),
            ("필경사 바틀비", ""),
        ]:
            self.assertEqual(seo_books.foreign_edition(found), label, found)
        self.assertTrue(seo_books.maybe_foreign("셜록 홈즈의 모험, 아서 코난 도일: The Adventures of Sherlock Holmes"))
        self.assertFalse(seo_books.maybe_foreign("미 비포 유(Me Before You)"))

    def test_catalog_takes_a_korean_edition_before_an_english_one(self):
        import live_search.service  # noqa: F401
        with patch.dict(os.environ):
            import build_seo_book_catalog as builder
        libraries = [{"code": code, "short": code} for code in ("mapo", "gangnam", "nowon")]
        english = {"title": "필경사 바틀비(Bartleby the Scrivener) - 고품격 시청각 영문판", "author": "허먼 멜빌",
                   "image_url": "https://x/e.jpg", "libraries": libraries, "counts": {}}
        korean = {"title": "필경사 바틀비", "author": "허먼 멜빌", "publisher": "새움", "image_url": "https://x/k.jpg",
                  "libraries": libraries, "counts": {}}
        candidate = {"title": "필경사 바틀비", "author": "허먼 멜빌"}
        with patch.object(builder, "live_search", return_value={"items": [english, korean]}):
            self.assertEqual(builder._check(candidate)[0]["matched_title"], "필경사 바틀비")
        with patch.object(builder, "live_search", return_value={"items": [english, {**korean, "libraries": libraries[:1]}]}):
            self.assertEqual(builder._check(candidate)[0]["matched_title"], english["title"],
                             "with no Korean edition in 2 libraries, the English one keeps the page")

    def test_a_pair_settled_by_hand_needs_no_exact_author_spelling(self):
        import seo_books
        libraries = [{"code": code} for code in ("mapo", "gangnam", "nowon")]
        candidate = {"title": "누구를 위하여 종은 울리나", "author": "어니스트 헤밍웨이"}
        item = {"title": "누구를 위하여 종은 울리나", "author": "어네스트 헤밍웨이", "libraries": libraries}
        self.assertIn("저자 일치", seo_books._score_match(candidate, item)[1])
        other = {**candidate, "title": "노인과 바다"}
        self.assertNotIn("저자 일치", seo_books._score_match(other, {**item, "title": "노인과 바다"})[1],
                         "only the books in the table")

    def test_no_book_page_is_tied_to_another_book(self):
        import seo_books
        for book in seo_books.get_seo_books():
            matched = (book.get("snapshot") or {}).get("matched_title")
            if matched:
                self.assertEqual(seo_books.other_book(book["title"], book.get("author"), matched), "",
                                 (book["title"], matched))

    def test_story_check_stops_a_write_up_on_another_books_page(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import book_story_check
        import seo_books
        page = dict(seo_books.get_seo_book_by_slug("시크릿"))
        page["snapshot"] = {**page["snapshot"], "matched_title": "위대한 시크릿"}
        story = ROOT / "content" / "books" / "시크릿.md"
        with patch.object(seo_books, "get_seo_books", return_value=[page]):
            problems = dict(book_story_check.check([story])).get("시크릿.md") or []
        self.assertTrue(any("다른 책" in problem for problem in problems), problems)


class CatalogRefreshSafetyTests(unittest.TestCase):
    """12-27: the weekly refresh took 중랑 755 -> 61 books when 중랑 timed out, and dropped books
    whose author lost a middle initial in search ('마셜 B. 로젠버그' / '마셜 로젠버그')."""

    def setUp(self):
        import live_search.service  # noqa: F401  (search timeouts read before the builder sets its own)
        with patch.dict(os.environ):
            import build_seo_book_catalog as builder
        self.b = builder

    def lib(self, code, provider="교보문고"):
        return {"code": code, "short": code, "service_type": "Owned", "provider": provider}

    def known(self, codes, **extra):
        libraries = [self.lib(code) for code in codes]
        return {"title": "책", "author": "저자", "libraries": libraries, "library_count": len(codes),
                "counts": {"kyobo": len(codes), "yes24": 0, "other": 0}, "checked_at": "2026-12-01", **extra}

    def test_a_middle_initial_is_the_same_author_and_other_authors_stay_apart(self):
        import seo_books
        same = [("마셜 B. 로젠버그", "마셜 로젠버그"), ("토머스 J. 스탠리", "토머스 스탠리"),
                ("데이비드 S. 키더", "데이비드 키더"), ("토머스 R. 체크", "토머스 체크"), ("한강", "한강")]
        for left, right in same:
            self.assertTrue(seo_books._same_author(left, right), (left, right))
        apart = [("마셜 B. 로젠버그", "마셜 골드스미스"), ("토머스 J. 스탠리", "토머스 R. 체크"),
                 ("데이비드 S. 키더", "데이비드 브룩스"), ("김영하", "김영수"), ("E. H. 카", "E. M. 포스터"), ("", "")]
        for left, right in apart:
            self.assertFalse(seo_books._same_author(left, right), (left, right))
        libraries = [self.lib(code) for code in ("mapo", "gangnam", "nowon", "dobong")]
        item = {"title": "비폭력대화", "author": "마셜 로젠버그", "publisher": "한국NVC출판사",
                "image_url": "https://cover", "libraries": libraries, "counts": {"total": 18}}
        record, _rejection = self.b._judge({"title": "비폭력대화", "author": "마셜 B. 로젠버그"}, "비폭력대화", [item])
        self.assertEqual(record["author"], "마셜 B. 로젠버그")
        other = {**item, "author": "마셜 골드스미스"}
        self.assertIsNone(self.b._judge({"title": "비폭력대화", "author": "마셜 B. 로젠버그"}, "비폭력대화", [other])[0])

    def test_a_library_that_did_not_answer_keeps_what_it_held(self):
        known = self.known(["mapo", "jungnang", "gangbuk"])
        found = {**self.known(["mapo"]), "checked_at": "2026-12-27"}
        action, record = self.b._settle(known, found, None, {"jungnang", "gangbuk"}, False, "2026-12-27")
        self.assertEqual(action, "book")
        self.assertEqual([lib["code"] for lib in record["libraries"]], ["gangbuk", "jungnang", "mapo"])
        self.assertEqual((record["library_count"], record["counts"]["kyobo"]), (3, 3))
        self.assertEqual(record["carried_libraries"], ["gangbuk", "jungnang"])
        # Too few libraries because two did not answer: the book keeps its record as it was.
        rejection = {"score": 64, "reason": "few_libraries"}
        self.assertEqual(self.b._settle(known, None, rejection, {"jungnang"}, False, "2026-12-27"), ("keep", known))
        # Many libraries without an answer: nothing changes, not even for a held book.
        many = {"a", "b", "c", "d", "e", "f"}
        self.assertEqual(self.b._settle(known, found, None, many, False, "2026-12-27"), ("skip", None))
        # A new title is not written off for what the silent libraries may hold.
        self.assertEqual(self.b._settle(None, None, rejection, {"jungnang"}, False, "2026-12-27"), ("skip", None))
        self.assertEqual(self.b._settle(None, None, rejection, set(), False, "2026-12-27"), ("reject", rejection))
        payload = {"meta": {"failed_libraries": ["jungnang"], "incomplete_libraries": ["seoul"]}}
        self.assertEqual(self.b._unanswered(payload), {"jungnang", "seoul"})

    def test_one_miss_never_takes_a_book_out_and_a_write_up_keeps_it(self):
        known = self.known(["mapo", "nowon"])
        rejection = {"score": 46, "reason": "low_score"}
        action, kept = self.b._settle(known, None, rejection, set(), False, "2026-12-27")
        self.assertEqual((action, kept["missed"], kept["checked_at"]), ("keep", 1, "2026-12-01"))
        self.assertEqual(self.b._settle(kept, None, rejection, set(), False, "2026-12-27")[1]["missed"], 1)
        self.assertEqual(self.b._settle(kept, None, rejection, set(), False, "2027-01-03"), ("drop", rejection))
        action, story = self.b._settle(kept, None, rejection, set(), True, "2027-01-03")
        self.assertEqual((action, story["missed"]), ("keep", 2))
        found = {**self.known(["mapo", "nowon"]), "checked_at": "2027-01-03"}
        self.assertNotIn("missed", self.b._settle(kept, found, None, set(), False, "2027-01-03")[1])

    def test_a_short_title_is_looked_for_in_the_whole_answer(self):
        libraries = [self.lib(code) for code in ("mapo", "gangnam", "nowon")]

        def book(title, author):
            return {"title": title, "author": author, "publisher": "", "image_url": "https://cover",
                    "libraries": libraries, "counts": {"total": 3}}
        others = [book(f"연수 강사 {n}", "다른 저자") for n in range(30)]
        candidate = {"title": "연수", "author": "장류진"}
        answer = {"items": [*others[:25], book("연수", "장류진"), *others[25:]], "total": 31}
        with patch.object(self.b, "live_search", return_value=answer) as asked:
            self.assertEqual(self.b._check(candidate)[0]["title"], "연수")
        self.assertEqual(asked.call_args.kwargs["limit"], 100)
        with patch.object(self.b, "live_search", return_value={"items": others, "total": 30}):
            self.assertNotIn("cut", self.b._check(candidate)[1])
        with patch.object(self.b, "live_search", return_value={"items": others, "total": 140}):
            rejection = self.b._check(candidate)[1]
        self.assertTrue(rejection["cut"])
        known = self.known(["mapo", "nowon"])
        self.assertEqual(self.b._settle(known, None, rejection, set(), False, "2026-12-27"), ("keep", known))
        self.assertEqual(self.b._settle(None, None, rejection, set(), False, "2026-12-27"), ("skip", None))

    def test_write_ups_are_found_from_the_catalog_being_refreshed(self):
        import json
        import tempfile
        import seo_books
        story = self.b.STORY_DIR / "비폭력대화.md"
        self.assertTrue(story.exists())
        entry = {**self.known(["mapo", "nowon"]), "title": "비폭력대화", "author": "마셜 B. 로젠버그"}
        key = seo_books._book_key(entry)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalog.json"
            path.write_text(json.dumps({"books": [entry]}, ensure_ascii=False))
            self.assertIn(key, self.b._story_keys(path, {key: entry}))
            path.write_text(json.dumps({"books": []}))
            os.utime(path, (1, 1))
            self.assertNotIn(key, self.b._story_keys(path, {key: entry}))

    def test_a_sharp_fall_stops_the_run_and_saves_nothing(self):
        before = [{**self.known(["jungnang", "mapo"]), "title": f"책{n}"} for n in range(100)]
        self.assertEqual(self.b._sharp_falls(before, before), [])
        fallen = [{**book, "libraries": [self.lib("mapo")]} for book in before]
        self.assertEqual(self.b._sharp_falls(before, fallen), ["library jungnang 100 -> 0"])
        self.assertIn("books 100 -> 89", self.b._sharp_falls(before, before[:89]))
        self.assertEqual(self.b._sharp_falls(before, before[:95]), [])
        import seo_books
        gone = seo_books._book_key(before[-1])
        self.assertEqual(self.b._sharp_falls(before, before[:99], {gone}), [f"book with a write-up gone: {gone}"])

    def test_the_refresh_keeps_a_timed_out_library_and_stops_on_a_fall(self):
        import json
        import tempfile
        b = self.b
        books = [{**self.known(["jungnang", "mapo", "nowon", "dobong"]), "title": f"검증책{n}", "author": "검증저자"}
                 for n in range(60)]
        with tempfile.TemporaryDirectory() as folder:
            catalog = Path(folder) / "catalog.json"
            candidates = Path(folder) / "candidates.tsv"
            candidates.write_text("".join(f"검증책{n}\t검증저자\n" for n in range(60)), encoding="utf-8")

            def run(answer):
                catalog.write_text(json.dumps({"version": 1, "books": books, "rejected": []}, ensure_ascii=False))
                argv = ["build", "--catalog", str(catalog), "--candidates", str(candidates), "--workers", "1"]
                with patch.object(b, "live_search", side_effect=answer), patch.object(sys, "argv", argv), \
                        patch.object(b.seo_books, "_SEO_BOOK_ROWS", []), \
                        contextlib.redirect_stdout(io.StringIO()):
                    b.main()
                return json.loads(catalog.read_text())

            def item(query, codes):
                return {"title": query, "author": "검증저자", "publisher": "", "image_url": "https://cover",
                        "libraries": [self.lib(code) for code in codes], "counts": {"total": len(codes)}}

            # 중랑 times out: every book still lists 중랑.
            saved = run(lambda query, **_k: {"items": [item(query, ["mapo", "nowon", "dobong"])],
                                               "meta": {"failed_libraries": ["jungnang"]}})
            self.assertEqual(len(saved["books"]), 60)
            self.assertTrue(all(book["checked_at"] != "2026-12-01" and book["carried_libraries"] == ["jungnang"]
                                for book in saved["books"]))
            # 중랑 answers and holds none of them: the run stops and the file stays as it was.
            with self.assertRaises(SystemExit):
                run(lambda query, **_k: {"items": [item(query, ["mapo", "nowon", "dobong"])], "meta": {}})
            self.assertEqual(json.loads(catalog.read_text())["books"], books)


class SharedShelfOffTests(unittest.TestCase):
    """12-27: no shared shelf storage on Cloud Run yet; the share button stays off until it is set."""

    def test_the_share_button_shows_only_with_storage(self):
        import app_search
        client = app_search.app.test_client()
        button = 'id="shelf-share" type="button" aria-label="공유" title="공유"'
        with patch.dict(os.environ, {"K_SERVICE": "soulib"}), patch.object(app_search, "SHARED_SHELVES_STORAGE", "auto"), \
                patch.object(app_search, "using_postgres", return_value=False):
            self.assertFalse(app_search._shared_shelves_available())
            self.assertIn(button + " hidden>", client.get("/my-shelf").get_data(as_text=True))
            with contextlib.redirect_stdout(io.StringIO()):
                old_link = client.get("/shelf/abcdefgh12345678")
            self.assertEqual(old_link.status_code, 503)
            self.assertIn("지금은 공유 서재를 열 수 없어요.", old_link.get_data(as_text=True))
            self.assertNotIn("저장소", old_link.get_data(as_text=True))
        with patch.dict(os.environ, {"K_SERVICE": "soulib"}), patch.object(app_search, "SHARED_SHELVES_STORAGE", "auto"), \
                patch.object(app_search, "using_postgres", return_value=True):
            self.assertTrue(app_search._shared_shelves_available())
            self.assertIn(button + ">", client.get("/my-shelf").get_data(as_text=True))
        with patch.object(app_search, "SHARED_SHELVES_STORAGE", "postgres"), \
                patch.object(app_search, "using_postgres", return_value=False):
            self.assertFalse(app_search._shared_shelves_available())


class BookPageEditionTests(unittest.TestCase):
    """12-29: a book page whose libraries hold only a foreign edition says so by the title."""

    def page(self, slug):
        import app_search
        with patch.object(app_search, "book_holdings_group", return_value="B"):
            return app_search.app.test_client().get(f"/books/{slug}").get_data(as_text=True)

    def test_a_foreign_edition_is_named_and_a_korean_one_is_not(self):
        page = self.page("삼총사")
        self.assertEqual(page.count('<h1 class="detail-title">삼총사 <span class="detail-title-edition">영문판</span></h1>'), 2)
        self.assertIn("<title>삼총사 영문판 전자책 무료 대출 - 서울 전자도서관", page)
        data = " ".join(json.dumps(json.loads(block), ensure_ascii=False)
                        for block in re.findall(r'application/ld\+json">(.*?)</script>', page, re.S))
        self.assertIn("삼총사 영문판 전자책은 서울 공공 전자도서관", data)
        page = self.page("베니스에서의-죽음")
        self.assertIn('베니스에서의 죽음 <span class="detail-title-edition">독일어판</span></h1>', page)
        self.assertIn('content="베니스에서의 죽음 독일어판 전자책은 서울 공공 전자도서관', page)
        page = self.page("데미안")
        self.assertNotIn("detail-title-edition", page)
        self.assertIn('<h1 class="detail-title">데미안</h1>', page)
        self.assertIn("<title>데미안 전자책 무료 대출", page)


class LibraryRegistryContextTests(unittest.TestCase):
    def test_search_and_detail_have_only_public_library_codes_and_names(self):
        import app_search

        captured = []

        def capture(_sender, template, context, **_extra):
            captured.append((template.name, context))

        expected = [{"code": code, "name": app_search.LIBRARY_SHORT.get(
            code, info.get("library_name") or info.get("name") or code),
            "kind": "subs" if info.get("service_type") == "Subscription" else "owned"}
            for code, info in app_search.LIBRARIES.items()]
        with template_rendered.connected_to(capture, app_search.app), \
                patch.object(app_search, "get_db", side_effect=AssertionError("Registry needs no DB")), \
                patch("requests.sessions.Session.request", side_effect=AssertionError("Registry needs no network")):
            client = app_search.app.test_client()
            self.assertEqual(client.get('/search').status_code, 200)
            self.assertEqual(client.get('/live_book?title=검증도서&author=검증저자').status_code, 200)
        self.assertEqual([template for template, _context in captured], ["search.html", "live_book.html"])
        for _template, context in captured:
            self.assertEqual(context["library_registry"], expected)
            self.assertTrue(all(set(entry) == {"code", "name", "kind"} for entry in context["library_registry"]))
        # 12-17 library lists: 소장·구독 both for 7 places, 34 libraries in 27 rows.
        kinds = {}
        for entry in expected:
            kinds.setdefault(entry["name"], set()).add(entry["kind"])
        self.assertEqual(len(expected), 35)
        # 12-21: taken out, no official notice on who may join.
        self.assertFalse({"songpa_bookmuseum", "seodaemun_sam"} & {entry["code"] for entry in expected})
        self.assertEqual(len(kinds), 27)
        self.assertEqual(sorted(name for name, found in kinds.items() if found == {"owned", "subs"}),
                         sorted(["강동", "강북", "광진", "서대문", "서울교육청", "서초", "송파", "양천"]))
        self.assertEqual(captured[0][1]["lib_url_map"], {})


class SearchSpeedTests(unittest.TestCase):
    """Breaker, bounded connect timeout and concurrent field searches (2026-12-08)."""

    def setUp(self):
        from live_search import service
        self.service = service
        service._BREAKER.clear()
        service._CACHE.clear() if hasattr(service._CACHE, "clear") else None
        self.addCleanup(service._BREAKER.clear)
        # These tests model a server that has been up for a while (warm-up grace: see WarmupGraceTests).
        warm = patch.object(service, "_SERVER_STARTED", service.time.monotonic() - 3600)
        warm.start()
        self.addCleanup(warm.stop)

    def fake_connector(self, failing=(), calls=None):
        calls = calls if calls is not None else []

        class Fake:
            platform = "Kyobo_New"

            def search_library(_self, code, cfg, query, field, limit, timeout):
                calls.append(code)
                if code in failing:
                    raise failing[code] if isinstance(failing, dict) else requests.ConnectTimeout("connect timeout")
                return [LiveSearchResult(title="검증 도서", author="홍길동", publisher="검증출판", library_code=code,
                                         library_name=code, library_short=code, platform="Kyobo_New", provider="교보",
                                         image_url="", detail_url="", service_type="Owned", identifiers={"brcd": code})]
        return Fake(), calls

    def test_known_unavailable_libraries_start_skipped_and_probe_later(self):
        service = self.service
        now = 100.0
        with patch.object(service, "LIVE_SEARCH_KNOWN_UNAVAILABLE", ["songpa_owned", "not_a_library"]):
            service._seed_known_unavailable(now)
        self.assertTrue(service._breaker_skip("songpa_owned", now + 1))
        self.assertNotIn("not_a_library", service._BREAKER)
        self.assertFalse(service._breaker_skip("songpa_owned", now + service.LIVE_SEARCH_BREAKER_COOLDOWN_SEC + 1),
                         "a seeded library is probed after the cooldown")
        service._breaker_record("songpa_owned", True)
        self.assertFalse(service._breaker_skip("songpa_owned", now + 2), "a successful probe closes it")

    def test_bounded_timeout_caps_only_connect_phase(self):
        from live_search.connectors.common import LIVE_SEARCH_CONNECT_TIMEOUT, bounded_timeout
        self.assertEqual(bounded_timeout(4.5), (min(LIVE_SEARCH_CONNECT_TIMEOUT, 4.5), 4.5))
        self.assertEqual(bounded_timeout(0.5), (0.5, 0.5))
        self.assertEqual(bounded_timeout((1, 9)), (1, 9))
        self.assertIsNone(bounded_timeout(None))

    def test_failed_library_names_list_only_real_failures(self):
        """Zero-fail copy (2026-12-16): real failures are named apart from known-unreachable libraries."""
        service = self.service
        service._breaker_record("seongdong", False, now=service.time.monotonic())
        service._breaker_record("seongdong", False, now=service.time.monotonic())
        fake, _calls = self.fake_connector(failing={"gangnam": requests.ConnectTimeout("connect timeout")})
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            payload = service.live_search("실패이름검사", "title_author", libraries_raw="mapo,gangnam,seongdong,gwangjin_subs")
        meta = payload["meta"]
        self.assertEqual(sorted(meta["failed_libraries"]), ["gangnam", "seongdong"])
        self.assertEqual(meta["unavailable_library_names"], ["성동"])
        self.assertEqual(meta["failed_library_names"], ["강남"], "known-unreachable libraries are not real failures")
        fake, _calls = self.fake_connector(failing={"gwangjin_subs": requests.ConnectTimeout("connect timeout")})
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            payload = service.live_search("실패이름검사 둘", "title_author", libraries_raw="mapo,gwangjin_subs")
        self.assertEqual(payload["meta"]["failed_library_names"], ["광진 구독"], "same naming rule as the known-gap notice")

    def test_ordered_field_results_starts_all_fields_and_keeps_order(self):
        import threading
        from live_search.connectors.common import ordered_field_results
        started, release = [], threading.Event()

        def fetch(field):
            started.append(field)
            if field == "ctts":
                release.wait(2)   # the author request must already be running
            return [field]
        collected = []
        worker = threading.Thread(target=lambda: collected.extend(ordered_field_results(("ctts", "autr"), fetch)))
        worker.start()
        import time as _time
        deadline = _time.monotonic() + 2
        while len(started) < 2 and _time.monotonic() < deadline:
            _time.sleep(0.01)
        self.assertEqual(sorted(started), ["autr", "ctts"], "author starts while title is still pending")
        release.set()
        worker.join(2)
        self.assertEqual(collected, [["ctts"], ["autr"]])
        self.assertEqual(list(ordered_field_results(("a", "b"), lambda f: [f], parallel=False)), [["a"], ["b"]])

    def test_ordered_field_results_raises_first_field_failure(self):
        from live_search.connectors.common import ordered_field_results

        def fetch(field):
            if field == "ctts":
                raise ValueError("title failed")
            return ["author"]
        with self.assertRaises(ValueError):
            list(ordered_field_results(("ctts", "autr"), fetch))

    def test_kyobo_title_hit_wins_and_author_is_fallback(self):
        from live_search.connectors.kyobo import KyoboNewConnector
        connector = KyoboNewConnector()
        title_row = ('<li><ul><li class="tit"><a href="#" onclick="fnContentClick(this,\'1\',\'001\',\'T1\')">제목 일치</a></li>'
                     '<li class="writer">저자A</li></ul></li>')
        author_row = title_row.replace("T1", "A1").replace("제목 일치", "저자 일치")
        pages = {"ctts": f"<html><body><ul>{title_row}</ul></body></html>",
                 "autr": f"<html><body><ul>{author_row}</ul></body></html>"}
        seen = []

        class Session:
            def get(_self, url, params=None, **kwargs):
                seen.append((params["schClst"], kwargs.get("timeout")))
                return response(pages[params["schClst"]])
        cfg = {"homepage_url": "https://ebook.example.test/", "name": "검증"}
        with patch.object(connector, "_session", return_value=Session()), \
                patch("live_search.connectors.kyobo.relay_enabled", return_value=False):
            titles = [r.title for r in connector.search_library("mapo", cfg, "검증", "title_author", 10, 4.5)]
            self.assertEqual(titles, ["제목 일치"])
            # With a title hit the author request may be cancelled before it starts.
            self.assertIn("ctts", [field for field, _ in seen])
            seen.clear()
            # A real Kyobo zero page carries the "no results" summary.
            pages["ctts"] = ('<html><body><div class="book_resultTxt"><p><strong>검증</strong> 에 대한 '
                             '검색 결과가 없습니다.</p></div></body></html>')
            titles = [r.title for r in connector.search_library("mapo", cfg, "검증", "title_author", 10, 4.5)]
            self.assertEqual(titles, ["저자 일치"])
            self.assertEqual(sorted(field for field, _ in seen), ["autr", "ctts"])

    def test_bookcube_title_first_with_concurrent_author_request(self):
        from live_search.connectors.bookcube import BookcubeConnector
        title_item = BOOKCUBE_ITEM
        author_item = BOOKCUBE_ITEM.replace("A123", "B456").replace("검증 도서", "저자 일치").replace("홍길동", "검증")
        pages = {"1": bookcube_page(title_item), "2": bookcube_page(author_item)}
        seen = []

        class Session:
            def get(_self, url, **kwargs):
                key = "1" if "keyoption2=1" in url else "2"
                seen.append(key)
                return response(pages[key])
        config = {"name": "성동구 (북큐브)", "homepage_url": "https://ebook.example.test/",
                  "total_count_url": "https://ebook.example.test/FxLibrary/product/list/?itemdv=1&page=1"}
        with patch("live_search.connectors.bookcube.make_session", return_value=Session()):
            titles = [r.title for r in BookcubeConnector().search_library("seongdong", config, "검증", "title_author", 20, 4.5)]
            # Title books and author books together (12-23), the title match first.
            self.assertEqual(titles, ["저자 일치", "검증 도서"])  # the searched name is the author
            self.assertIn("1", seen)
            seen.clear()
            pages["1"] = bookcube_page(notice="[검증]에 대한 검색결과가 없습니다.")
            titles = [r.title for r in BookcubeConnector().search_library("seongdong", config, "검증", "title_author", 20, 4.5)]
            self.assertEqual(titles, ["저자 일치"])
            self.assertEqual(sorted(seen), ["1", "2"])

    def test_gangnam_title_first_with_concurrent_author_request(self):
        from live_search.connectors.legacy import GangnamConnector

        def page(book_num, title, writer="저자"):
            return (f'<html><body><div class="book"><div class="book_title"><a href="book_detail.asp?book_num={book_num}">'
                    f'{title}</a></div><div class="writer">{writer}</div></div></body></html>').encode("euc-kr")
        pages = {"title": page("T1", "제목 일치"), "author": page("A1", "저자 일치", "검증")}
        seen = []

        class Session:
            def get(_self, url, **kwargs):
                kind = "title" if "search=title" in url else "author"
                seen.append(kind)
                value = requests.Response()
                value.status_code = 200
                value._content = pages[kind]
                return value
        config = {"homepage_url": "https://ebook.example.test/", "name": "강남"}
        with patch("live_search.connectors.legacy.make_session", return_value=Session()):
            titles = [r.title for r in GangnamConnector().search_library("gangnam", config, "검증", "title_author", 10, 4.5)]
            # Title books and author books together (12-23).
            self.assertEqual(titles, ["저자 일치", "제목 일치"])  # the searched name is the author
            self.assertIn("title", seen)
            seen.clear()
            pages["title"] = b"<html><body></body></html>"
            titles = [r.title for r in GangnamConnector().search_library("gangnam", config, "검증", "title_author", 10, 4.5)]
            self.assertEqual(titles, ["저자 일치"])
            self.assertEqual(sorted(seen), ["author", "title"])

    def test_breaker_skips_repeatedly_failing_library_and_reports_it(self):
        service = self.service
        fake, calls = self.fake_connector(failing={"songpa_owned"})
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True):
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
                service._search_libraries("검증", "title_author", ["mapo", "songpa_owned"], [])
            self.assertEqual(calls.count("songpa_owned"), service.LIVE_SEARCH_BREAKER_THRESHOLD)
            payload = service._search_payload("검증", "title_author", [], ["mapo", "songpa_owned"])
        self.assertEqual(calls.count("songpa_owned"), service.LIVE_SEARCH_BREAKER_THRESHOLD, "open breaker must skip")
        meta = payload["meta"]
        self.assertTrue(meta["partial"])
        self.assertEqual(meta["failed_libraries"], ["songpa_owned"])
        self.assertEqual(meta["unavailable_libraries"], ["songpa_owned"])
        self.assertTrue(meta["unavailable_library_names"])
        self.assertIn("library_unavailable", payload["items"][0]["counts_partial_reasons"])
        self.assertNotIn("upstream_failure", payload["items"][0]["counts_partial_reasons"])

    def test_breaker_failure_logs_library_and_error_kind_only(self):
        import http.client
        from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, NewConnectionError, ProtocolError
        from urllib3.exceptions import SSLError as Urllib3SSLError
        service = self.service
        url = "https://ebook.example.test/search?keyword=%EB%B9%84%EB%B0%80%EA%B2%80%EC%83%89%EC%96%B4"
        kinds = {
            "ConnectTimeout/ConnectTimeoutError": requests.ConnectTimeout(MaxRetryError(None, url, ConnectTimeoutError(None, "timed out"))),
            "SSLError/SSLError": requests.exceptions.SSLError(MaxRetryError(None, url, Urllib3SSLError("handshake timed out"))),
            "ConnectionError/RemoteDisconnected": requests.ConnectionError(ProtocolError("Connection aborted.", http.client.RemoteDisconnected("closed"))),
            "ConnectionError/NewConnectionError": requests.ConnectionError(MaxRetryError(None, url, NewConnectionError(None, "refused"))),
            "relay:transport_error": RelayError("transport_error"),
        }
        for kind, exc in kinds.items():
            self.assertEqual(service._failure_kind(exc), kind)
        failing = {"gangnam": kinds["ConnectTimeout/ConnectTimeoutError"]}
        fake, _calls = self.fake_connector(failing=failing)
        out = io.StringIO()
        with patch.object(service, "_connector_for_library", return_value=fake), contextlib.redirect_stdout(out):
            service._search_libraries("비밀검색어", "title_author", ["mapo", "gangnam"], [])
        lines = [line for line in out.getvalue().splitlines() if line.startswith("[live_search breaker]")]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^\[live_search breaker\] failure counted library=gangnam kind=ConnectTimeout/ConnectTimeoutError "
                                   r"uptime_s=\d+ elapsed_ms=\d+$")
        self.assertNotIn("비밀검색어", out.getvalue())
        self.assertNotIn("example.test", out.getvalue())
        # A short caller budget does not count toward the breaker, so it logs nothing.
        out = io.StringIO()
        with patch.object(service, "_connector_for_library", return_value=fake), contextlib.redirect_stdout(out):
            service._search_libraries("비밀검색어", "title_author", ["gangnam"], [], deadline=service.time.monotonic() + 2.0)
        self.assertNotIn("[live_search breaker]", out.getvalue())

    def test_bookers_libraries_share_one_list_request_per_search(self):
        import threading
        from live_search.connectors import bookers
        from incremental_config import INCREMENTAL_LIBRARY_SETTINGS
        service = self.service
        self.assertNotIn("gwangjin_subs", INCREMENTAL_LIBRARY_SETTINGS, "no 교보 list collection for 광진 (구독)")
        bookers._SHARED.clear()
        calls = []
        gate = threading.Event()

        class Session:
            def get(_self, url, params=None, **kwargs):
                calls.append(params["innerKeyword"])
                gate.wait(2)  # both libraries ask while the first request is still out
                value = MagicMock()
                value.raise_for_status.return_value = None
                value.json.return_value = {"CategoryDataList": {"responses": [
                    {"ucm_code": "UCM1", "ucm_title": "검증 도서", "ucm_writer": "홍길동", "ucp_brand": "검증출판"}]}}
                return value

        threading.Timer(0.2, gate.set).start()
        with patch("live_search.connectors.bookers.make_session", return_value=Session()), \
                patch.object(service, "_result_matches_query", return_value=True):
            results, diagnostics = service._search_libraries("검증 도서", "title_author", ["gangbuk_subs", "gwangjin_subs"], [])
            self.assertEqual(calls, ["검증도서"], "one Bookers list request for both libraries")
            self.assertEqual(diagnostics[0]["errors"], [])
            links = sorted(r.detail_url for r in results)
            self.assertEqual(len(links), 2)
            self.assertIn("paramUisCode=UIS0000000737", links[0] + links[1])
            self.assertIn("paramUisCode=UIS0000000819", links[0] + links[1])
            # A new search a few seconds later reuses it; a different query asks again.
            service._search_libraries("검증 도서", "title_author", ["gwangjin_subs"], [])
            self.assertEqual(len(calls), 1)
            service._search_libraries("다른 책", "title_author", ["gwangjin_subs"], [])
            self.assertEqual(calls, ["검증도서", "다른책"])
        bookers._SHARED.clear()

    def test_bookers_shared_failure_is_not_reused(self):
        from live_search.connectors import bookers
        bookers._SHARED.clear()
        calls = []

        def failing():
            calls.append(1)
            raise requests.ConnectTimeout("down")
        for _ in range(2):
            with self.assertRaises(requests.ConnectTimeout):
                bookers._shared_catalog("검증", 20, 1.0, failing)
        self.assertEqual(len(calls), 2, "a failed answer is not kept")
        self.assertEqual(bookers._shared_catalog("검증", 20, 1.0, lambda: {"ok": 1}), {"ok": 1})
        bookers._SHARED.clear()

    def test_gangnam_alone_gets_longer_library_timeout(self):
        service = self.service
        seen = {}

        class Fake:
            platform = "Unknown"

            def search_library(_self, code, cfg, query, field, limit, timeout):
                seen[code] = timeout
                return []

        codes = ["gangnam", "mapo", "seocho", "songpa_owned"]
        with patch.object(service, "_connector_for_library", return_value=Fake()):
            service._search_libraries("검증", "title_author", codes, [])
        self.assertEqual(seen["gangnam"], 6.5)
        for code in codes[1:]:
            self.assertEqual(seen[code], service.LIVE_SEARCH_LIBRARY_TIMEOUT, code)
        self.assertEqual(service.LIVE_SEARCH_LIBRARY_TIMEOUT, 4.5)
        self.assertEqual(service.LIVE_SEARCH_TOTAL_TIMEOUT, 7.0)
        self.assertLess(seen["gangnam"], service.LIVE_SEARCH_TOTAL_TIMEOUT, "Gangnam must answer inside the total budget")
        # 서울도서관 too (12-23): its 22 category requests share the time; late ones are left out.
        self.assertEqual([code for code, cfg in service.LIBRARIES.items() if cfg.get("live_timeout")], ["gangnam", "seoul"])
        self.assertLess(service.LIBRARIES["seoul"]["live_timeout"], service.LIVE_SEARCH_TOTAL_TIMEOUT)

        seen.clear()
        with patch.object(service, "_connector_for_library", return_value=Fake()):
            service._search_libraries("검증", "title_author", ["gangnam", "mapo"], [],
                                      deadline=service.time.monotonic() + 2.0)
        self.assertLessEqual(seen["gangnam"], 2.0, "a caller budget still caps the longer limit")
        self.assertLessEqual(seen["mapo"], 2.0)

    def test_unavailable_subscription_library_is_named_apart_from_owned(self):
        service = self.service
        fake, _calls = self.fake_connector()
        for code in ("gwangjin", "gwangjin_subs"):
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
                service._breaker_record(code, False)
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True):
            payload = service._search_payload("검증", "title_author", [], ["mapo", "gwangjin", "gwangjin_subs"])
        self.assertEqual(payload["meta"]["unavailable_library_names"], ["광진", "광진 구독"])
        import live_search_routes
        book = {"counts_partial_reasons": ["library_unavailable"], "failed_libraries": ["gwangjin_subs", "sen_subs", "mapo"]}
        self.assertEqual(live_search_routes._unavailable_library_names(book), ["광진 구독", "서울교육청 구독", "마포"])
        for code, cfg in service.LIBRARIES.items():
            if cfg.get("service_type") == "Subscription":
                self.assertTrue(service.library_notice_name(code).endswith(" 구독"), code)

    def test_breaker_half_opens_after_cooldown_and_success_resets(self):
        service = self.service
        now = 1000.0
        for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
            service._breaker_record("x", False, now)
        self.assertTrue(service._breaker_skip("x", now + 1))
        self.assertFalse(service._breaker_skip("x", now + service.LIVE_SEARCH_BREAKER_COOLDOWN_SEC + 1), "probe allowed")
        self.assertTrue(service._breaker_skip("x", now + service.LIVE_SEARCH_BREAKER_COOLDOWN_SEC + 2), "one probe only")
        service._breaker_record("x", True)
        self.assertFalse(service._breaker_skip("x", now + 2))

    def test_detail_copy_keeps_known_gap_classification(self):
        service = self.service
        meta = {"partial": True, "failed_libraries": ["songpa_owned", "seongdong"],
                "unavailable_libraries": ["songpa_owned", "seongdong"], "diagnostics": []}
        item = {"title": "데미안"}
        item.update(service.counts_partial_provenance("데미안", item, meta))
        # Named in the settings' library order, whatever order they came in.
        self.assertEqual(item["unavailable_libraries"], ["seongdong", "songpa_owned"])
        # Detail routes recompute provenance from the item alone.
        again = service.counts_partial_provenance("", item)
        self.assertIn("library_unavailable", again["counts_partial_reasons"])
        self.assertNotIn("upstream_failure", again["counts_partial_reasons"])
        from live_search_routes import _copy_live_book
        copied = _copy_live_book(item, True)
        self.assertEqual(copied["counts_partial_reasons"], ["library_unavailable"])

    def test_mixed_real_failure_stays_upstream_failure(self):
        service = self.service
        meta = {"partial": True, "failed_libraries": ["songpa_owned", "mapo"], "unavailable_libraries": ["songpa_owned"],
                "diagnostics": []}
        reasons = service.counts_partial_provenance("검증", {"title": "검증"}, meta)["counts_partial_reasons"]
        self.assertIn("upstream_failure", reasons)
        self.assertNotIn("library_unavailable", reasons)

    def test_known_gap_answer_is_cached_like_a_complete_one(self):
        service = self.service
        fake, calls = self.fake_connector(failing={"songpa_owned"})
        stored = []
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True), \
                patch.object(service._CACHE, "get", return_value=None), \
                patch.object(service._CACHE, "set", side_effect=lambda k, v, ttl_seconds=None: stored.append(ttl_seconds)):
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
                service.live_search("캐시 검증", "title_author", libraries_raw="mapo,songpa_owned")
            service.live_search("캐시 검증", "title_author", libraries_raw="mapo,songpa_owned")
        self.assertEqual(stored[0], service.LIVE_SEARCH_PARTIAL_TTL_SEC, "a fresh real failure keeps the short TTL")
        self.assertGreaterEqual(stored[-1], 1)
        self.assertLessEqual(stored[-1], service.LIVE_SEARCH_BREAKER_COOLDOWN_SEC,
                             "a known-gap answer must expire no later than the breaker probe")

    def test_known_gap_cache_ttl_follows_remaining_cooldown(self):
        service = self.service
        now = 5000.0
        for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
            service._breaker_record("songpa_owned", False, now)
        remaining = service._breaker_remaining(["songpa_owned"], now + service.LIVE_SEARCH_BREAKER_COOLDOWN_SEC - 30)
        self.assertAlmostEqual(remaining, 30, delta=0.01)
        self.assertEqual(service._breaker_remaining(["mapo"], now), 0.0)

    def test_budgeted_searches_never_open_the_breaker(self):
        service = self.service
        fake, calls = self.fake_connector(failing={"mapo": requests.ReadTimeout("read timeout")})
        import time as _time
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True):
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD + 1):
                service._search_libraries("검증", "title_author", ["mapo"], [], deadline=_time.monotonic() + 5)
        self.assertNotIn("mapo", service._BREAKER)
        self.assertFalse(service._breaker_skip("mapo"))

    def test_only_library_wide_failures_count(self):
        service = self.service
        from live_search.connectors.bookcube import BookcubeSearchDocumentError
        from live_search.relay import RelayError
        http_error = requests.HTTPError("500 Server Error")
        self.assertFalse(service._library_wide_failure(http_error))
        self.assertFalse(service._library_wide_failure(ValueError("parse")))
        self.assertFalse(service._library_wide_failure(RelayError("budget_exhausted")))
        self.assertTrue(service._library_wide_failure(requests.ConnectTimeout()))
        self.assertFalse(service._library_wide_failure(requests.ReadTimeout()), "slow answers never skip a library")
        self.assertTrue(service._library_wide_failure(requests.ConnectionError()))
        self.assertTrue(service._library_wide_failure(BookcubeSearchDocumentError("bookcube_invalid_search_document")))
        self.assertTrue(service._library_wide_failure(RelayError("transport_error")))
        fake, calls = self.fake_connector(failing={"mapo": http_error})
        with patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True):
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD + 1):
                service._search_libraries("검증", "title_author", ["mapo"], [])
        self.assertEqual(calls.count("mapo"), service.LIVE_SEARCH_BREAKER_THRESHOLD + 1, "query-specific errors never skip")

    def test_unavailable_libraries_survive_error_truncation(self):
        service = self.service
        codes = [code for code in service.LIBRARIES][:12]
        for code in codes:
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
                service._breaker_record(code, False)
        fake, _calls = self.fake_connector()
        with patch.object(service, "_connector_for_library", return_value=fake):
            _results, diagnostics = service._search_libraries("검증", "title_author", codes, [])
        self.assertEqual(len(diagnostics[0]["errors"]), 10)
        self.assertEqual(diagnostics[0]["slowest_libraries"], [])
        self.assertEqual(sorted(service._unavailable_codes(diagnostics)), sorted(codes))



class EarlyAnswerTests(unittest.TestCase):
    """2-3: a streamed search sends books that arrived by ~2s, then the full answer."""

    def setUp(self):
        from live_search import service
        self.service = service
        service._BREAKER.clear()
        self.addCleanup(service._BREAKER.clear)
        # These tests model a server that has been up for a while (warm-up grace: see WarmupGraceTests).
        warm = patch.object(service, "_SERVER_STARTED", service.time.monotonic() - 3600)
        warm.start()
        self.addCleanup(warm.stop)
        patcher = patch.object(service, "LIVE_SEARCH_EARLY_AFTER_SEC", 0.1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def connector(self, plan):
        """plan: library code -> (delay seconds, [(title, author)])."""
        import time as _time

        class Fake:
            platform = "Kyobo_New"

            def search_library(_self, code, cfg, query, field, limit, timeout):
                delay, books = plan.get(code, (0, []))
                _time.sleep(delay)
                if isinstance(books, Exception):
                    raise books
                return [LiveSearchResult(title=title, author=author, publisher="출판", library_code=code,
                                         library_name=code, library_short=code, platform="Kyobo_New",
                                         provider="교보", image_url="", detail_url="", service_type="Owned",
                                         identifiers={"brcd": f"{code}-{title}"}) for title, author in books]
        return Fake()

    def run_search(self, query, plan, limit=20):
        service = self.service
        early = []
        with patch.object(service, "_connector_for_library", return_value=self.connector(plan)), \
                patch.object(service, "_result_matches_query", return_value=True):
            final = service.live_search(query, "title_author", libraries_raw=",".join(plan), limit=limit,
                                        on_early=early.append)
        return early, final

    def test_early_answer_once_then_full_answer_with_same_keys(self):
        early, final = self.run_search("조기응답 하나", {
            "mapo": (0, [("빠른 책", "가")]),
            "seocho": (0.4, [("빠른 책", "가"), ("늦은 책", "나")]),
        })
        self.assertEqual(len(early), 1)
        self.assertEqual(early[0]["stage"], "early")
        [book] = early[0]["items"]
        self.assertEqual(book["title"], "빠른 책")
        self.assertEqual(book["counts"]["total"], 1, "counts are what arrived so far")
        self.assertEqual(book["counts_partial_reasons"], ["deadline"])
        self.assertIsNone(self.service.get_cached_live_detail(book["live_detail_key"]),
                          "early detail links are not cached as if complete")
        by_key = {item["group_key"]: item for item in final["items"]}
        self.assertEqual(by_key[book["group_key"]]["counts"]["total"], 2)
        self.assertIn("늦은 책", [item["title"] for item in final["items"]])
        self.assertNotIn("stage", final)

    def test_progress_line_each_time_a_library_answers_after_the_early_page(self):
        service = self.service
        for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
            service._breaker_record("songpa_owned", False)  # skipped: never counted as still answering
        early, final = self.run_search("진행 표시", {
            "mapo": (0, [("빠른 책", "가")]),
            "jongno": (0.3, [("빠른 책", "가"), ("종로 책", "다")]),
            "gangnam": (0.6, [("강남 책", "나")]),
            "seocho": (0.9, [("서초 책", "라")]),
            "songpa_owned": (0, [("송파 책", "마")]),
        })
        self.assertEqual([line["stage"] for line in early], ["early", "progress", "progress"])
        self.assertEqual([sorted(lib["code"] for lib in line["pending"]) for line in early],
                         [["gangnam", "jongno", "seocho"], ["gangnam", "seocho"], ["seocho"]])
        self.assertEqual(early[2]["pending"], [{"code": "seocho", "short": "서초", "name": "서초"}])
        self.assertEqual([item["title"] for item in early[1]["items"]], ["빠른 책", "종로 책"])
        self.assertTrue(all(item["counts_partial"] for line in early for item in line["items"]))
        self.assertIn("서초 책", [item["title"] for item in final["items"]])
        self.assertNotIn("stage", final)

    def test_failed_library_leaves_the_pending_list_when_it_fails(self):
        class Boom(Exception):
            pass
        service = self.service
        connector = self.connector({"mapo": (0, [("책", "가")]), "seocho": (0.9, [("책", "가")])})
        original = connector.search_library

        def search_library(code, cfg, query, field, limit, timeout):
            if code == "jongno":
                import time as _time
                _time.sleep(0.3)
                raise Boom("down")
            return original(code, cfg, query, field, limit, timeout)
        connector.search_library = search_library
        early = []
        with patch.object(service, "_connector_for_library", return_value=connector), \
                patch.object(service, "_result_matches_query", return_value=True):
            service.live_search("실패 진행", "title_author", libraries_raw="mapo,jongno,seocho", on_early=early.append)
        self.assertEqual([sorted(lib["code"] for lib in line["pending"]) for line in early], [["jongno", "seocho"], ["seocho"]])

    def test_no_early_answer_when_everything_arrives_first(self):
        early, final = self.run_search("조기응답 둘", {"mapo": (0, [("책", "가")]), "seocho": (0, [("책", "가")])})
        self.assertEqual(early, [])
        self.assertEqual(final["items"][0]["counts"]["total"], 2)

    def test_zero_books_at_the_mark_waits_for_the_first_book(self):
        early, _final = self.run_search("조기응답 셋", {
            "mapo": (0, []),
            "seocho": (0.25, [("중간 책", "가")]),
            "gangnam": (0.6, [("마지막 책", "나")]),
        })
        self.assertEqual(len(early), 1)
        self.assertEqual([item["title"] for item in early[0]["items"]], ["중간 책"])

    def test_cached_search_sends_only_the_full_answer(self):
        plan = {"mapo": (0, [("캐시 책", "가")]), "seocho": (0.3, [("캐시 책", "가")])}
        first_early, _ = self.run_search("조기응답 넷", plan)
        self.assertEqual(len(first_early), 1)
        again_early, again = self.run_search("조기응답 넷", plan)
        self.assertEqual(again_early, [])
        self.assertTrue(again["meta"]["cache_hit"])

    def test_early_books_below_the_page_still_get_full_data(self):
        early, final = self.run_search("조기응답 다섯", {
            "mapo": (0, [("먼저 온 책", "가")]),
            "seocho": (0.3, [("인기 책", "나")]),
            "gangnam": (0.3, [("인기 책", "나")]),
        }, limit=1)
        self.assertEqual([item["title"] for item in early[0]["items"]], ["먼저 온 책"])
        self.assertEqual([item["title"] for item in final["items"]], ["인기 책", "먼저 온 책"])
        self.assertEqual(final["page_size"], 1, "load more continues after the real page")
        self.assertEqual(final["total"], 2)

    def test_regular_calls_never_wait_for_an_early_mark(self):
        service = self.service
        with patch.object(service, "_connector_for_library", return_value=self.connector({"mapo": (0, [("책", "가")])})), \
                patch.object(service, "_result_matches_query", return_value=True), \
                patch.object(service, "wait", side_effect=AssertionError("regular fan-out uses as_completed")):
            payload = service.live_search("조기응답 여섯", "title_author", libraries_raw="mapo")
        self.assertEqual(payload["items"][0]["title"], "책")

    def test_stream_route_sends_early_then_the_regular_answer(self):
        import live_search_routes
        app = Flask(__name__)
        app.register_blueprint(live_search_routes.live_search_bp)
        plan = {"mapo": (0, [("흐름 책", "가")]), "seocho": (0.3, [("흐름 책", "가")])}
        with patch.object(self.service, "_connector_for_library", return_value=self.connector(plan)), \
                patch.object(self.service, "_result_matches_query", return_value=True), \
                patch.object(live_search_routes, "record_search_results", return_value=None):
            client = app.test_client()
            streamed = client.get("/api/live_search?query=흐름검사&libraries=mapo,seocho&stream=1")
            lines = [json.loads(line) for line in streamed.get_data(as_text=True).splitlines() if line]
            regular = client.get("/api/live_search?query=흐름검사&libraries=mapo,seocho").get_json()
            later_page = client.get("/api/live_search?query=흐름검사&libraries=mapo,seocho&stream=1&offset=20")
        self.assertEqual(streamed.mimetype, "application/x-ndjson")
        self.assertEqual([line["stage"] for line in lines], ["early", "final"])
        self.assertEqual(lines[1]["items"][0]["counts"]["total"], 2)
        self.assertNotIn("stage", regular)
        self.assertEqual(regular["items"][0]["group_key"], lines[1]["items"][0]["group_key"])
        self.assertEqual(later_page.mimetype, "application/json", "only the first page streams")

    def test_stream_route_logs_breaker_failures_on_the_request_thread(self):
        """The host keeps only lines printed on the request thread, so a streamed
        search hands its log lines back to the thread that writes the response."""
        import threading
        import builtins
        import live_search_routes
        app = Flask(__name__)
        app.register_blueprint(live_search_routes.live_search_bp)
        plan = {"mapo": (0, [("흐름 책", "가")]), "gangnam": (0, requests.exceptions.ConnectTimeout("http://example.test"))}
        printed = []
        real_print = builtins.print

        def recording_print(*args, **kwargs):
            printed.append((threading.get_ident(), " ".join(str(arg) for arg in args)))
            real_print(*args, **kwargs)

        out = io.StringIO()
        with patch.object(self.service, "_connector_for_library", return_value=self.connector(plan)), \
                patch.object(self.service, "_result_matches_query", return_value=True), \
                patch.object(live_search_routes, "record_search_results", return_value=None), \
                patch.object(builtins, "print", recording_print), contextlib.redirect_stdout(out):
            body = app.test_client().get("/api/live_search?query=비밀흐름검색어&libraries=mapo,gangnam&stream=1").get_data(as_text=True)
        lines = [json.loads(text) for text in body.splitlines() if text]
        self.assertEqual(lines[-1]["stage"], "final")
        self.assertNotIn("log", [line["stage"] for line in lines], "log lines never reach the browser")
        self.assertNotIn("live_search breaker", body)
        breaker = [(ident, text) for ident, text in printed if text.startswith("[live_search breaker]")]
        self.assertEqual(len(breaker), 1)
        self.assertRegex(breaker[0][1], r"^\[live_search breaker\] failure counted library=gangnam kind=ConnectTimeout uptime_s=\d+ elapsed_ms=\d+$")
        self.assertEqual(breaker[0][0], threading.get_ident(), "printed on the thread that wrote the response")
        self.assertNotIn("비밀흐름검색어", out.getvalue())
        self.assertNotIn("example.test", out.getvalue())

    def test_regular_route_still_logs_breaker_failures(self):
        import live_search_routes
        app = Flask(__name__)
        app.register_blueprint(live_search_routes.live_search_bp)
        plan = {"mapo": (0, [("흐름 책", "가")]), "gangnam": (0, requests.exceptions.ConnectTimeout("http://example.test"))}
        out = io.StringIO()
        with patch.object(self.service, "_connector_for_library", return_value=self.connector(plan)), \
                patch.object(self.service, "_result_matches_query", return_value=True), \
                patch.object(live_search_routes, "record_search_results", return_value=None), \
                contextlib.redirect_stdout(out):
            app.test_client().get("/api/live_search?query=비밀일반검색어&libraries=mapo,gangnam")
        self.assertIn("[live_search breaker] failure counted library=gangnam kind=ConnectTimeout", out.getvalue())
        self.assertNotIn("비밀일반검색어", out.getvalue())

    def test_stream_route_reports_failure_in_the_final_line(self):
        import live_search_routes
        app = Flask(__name__)
        app.register_blueprint(live_search_routes.live_search_bp)
        with patch.object(live_search_routes, "live_search", side_effect=RuntimeError("boom")), \
                contextlib.redirect_stdout(io.StringIO()):
            body = app.test_client().get("/api/live_search?query=실패검사&stream=1").get_data(as_text=True)
        [line] = [json.loads(text) for text in body.splitlines() if text]
        self.assertEqual(line["stage"], "final")
        self.assertIn("error", line)

class WarmupGraceTests(unittest.TestCase):
    """2026-12-16: 강남·동작·종로 refuse a fresh server's first connections right after deploys.
    Failures in the first 60 s are logged but do not open the 5-minute skip."""

    def setUp(self):
        from live_search import service
        self.service = service
        service._BREAKER.clear()
        self.addCleanup(service._BREAKER.clear)

    def run_search(self, uptime):
        service = self.service
        fake, calls = SearchSpeedTests.fake_connector(self, failing={"gangnam": requests.ConnectTimeout("connect timeout")})
        out = io.StringIO()
        with patch.object(service, "_SERVER_STARTED", service.time.monotonic() - uptime), \
                patch.object(service, "_connector_for_library", return_value=fake), \
                patch.object(service, "_result_matches_query", return_value=True), contextlib.redirect_stdout(out):
            service._search_libraries("워밍업검색어", "title_author", ["mapo", "gangnam"], [])
        return calls, [line for line in out.getvalue().splitlines() if line.startswith("[live_search breaker]")]

    def test_first_minute_failures_are_logged_but_never_skip(self):
        for _ in range(3):
            calls, lines = self.run_search(uptime=5)
            self.assertIn("gangnam", calls, "still asked: no skip during warm-up")
            self.assertEqual(len(lines), 1)
            self.assertRegex(lines[0], r"^\[live_search breaker\] failure not counted \(warmup\) library=gangnam "
                                       r"kind=ConnectTimeout uptime_s=[45] elapsed_ms=\d+$")
            self.assertNotIn("워밍업검색어", lines[0])
        self.assertNotIn("gangnam", self.service._BREAKER)

    def test_after_the_first_minute_the_breaker_works_as_before(self):
        service = self.service
        for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
            calls, lines = self.run_search(uptime=61)
            self.assertIn("gangnam", calls)
            self.assertRegex(lines[0], r"^\[live_search breaker\] failure counted library=gangnam kind=ConnectTimeout uptime_s=6[12] elapsed_ms=\d+$")
        calls, lines = self.run_search(uptime=62)
        self.assertNotIn("gangnam", calls, "skipped for the cooldown, as before")
        self.assertEqual(lines, [])

    def test_warmup_window(self):
        # A fixed start: with the runner's real clock (often under 100 s on a fresh
        # machine) (start + 60) - start rounds to 59.99999999999977 about one run in five.
        service = self.service
        start = 1000.0
        with patch.object(service, "_SERVER_STARTED", start):
            self.assertTrue(service._breaker_warming_up(start + 59.9))
            self.assertFalse(service._breaker_warming_up(start + 60))
            self.assertFalse(service._breaker_warming_up(start + 60.1))
        self.assertEqual(service.LIVE_SEARCH_BREAKER_WARMUP_SEC, 60)


class LoanCountTests(unittest.TestCase):
    """2-7 "대출 가능만": counts each owned group already sends with its search answer
    (markup trimmed from 2026-12-16 captures), read by status_parsers' rules."""

    @staticmethod
    def node(html, xpath):
        from lxml import html as lxml_html
        return lxml_html.fromstring(f"<div>{html}</div>").xpath(xpath)[0]

    def test_each_group_reads_its_counts(self):
        from live_search import loan
        kyobo = self.node('<li><div class="info"><p class="use"><span>[ 대출 : <strong>1/3</strong></span> 예약 : <strong>0</strong> ]</p></div></li>', '//li')
        self.assertEqual(loan.kyobo_node_loan(kyobo), {"total": 3, "loaned": 1, "reserved": 0})
        yes24 = self.node('<div class="bx"><div class="stat"><ul><li>보유 <strong>1</strong></li><li>대출 <strong>1</strong></li>'
                          '<li>예약 <strong>2</strong></li></ul></div></div>', '//div[@class="bx"]')
        self.assertEqual(loan.yes24_node_loan(yes24), {"total": 1, "loaned": 1, "reserved": 2})
        bookcube = self.node('<li class="item"><ul class="i2"><li><strong>대출 0/1</strong></li><li>예약 0</li><li>누적대출 18</li></ul></li>', '//li[@class="item"]')
        self.assertEqual(loan.bookcube_node_loan(bookcube), {"total": 1, "loaned": 0, "reserved": 0})
        gangnam = self.node('<div class="book"><div class="current"><span>보유 <strong>3</strong></span> <span>대출 <strong>2</strong> </span>'
                            ' <span>예약 <strong>0</strong></span></div></div>', '//div[@class="book"]')
        self.assertEqual(loan.gangnam_node_loan(gangnam), {"total": 3, "loaned": 2, "reserved": 0})
        self.assertEqual(loan.eunpyeong_item_loan({"copys": 1, "loanCnt": 1, "reserveCnt": 5, "unlimitCopysYn": "N"}),
                         {"total": 1, "loaned": 1, "reserved": 5})
        # 서울도서관 loanCnt is the running total of past loans; the current count is currentLoanCount.
        self.assertEqual(loan.seoul_item_loan({"copys": 1, "loanCnt": 40, "currentLoanCount": 1, "currentResvCount": 0}),
                         {"total": 1, "loaned": 1, "reserved": 0})
        self.assertEqual(loan.sen_item_loan({"copys": 5, "loanCount": 1, "resvCount": 0, "unlimitCopysYn": "N"}),
                         {"total": 5, "loaned": 1, "reserved": 0})

    def test_seoul_subscription_items_read_now(self):
        """QA 2026-12-16: 서울도서관 '전자책(구독형)' showed 보유 1 · 대출 13/16/23 and was hidden as out."""
        from adapters.status_parsers import parse_seoul_status
        from live_search.loan import book_loan_state, library_loan_state, seoul_item_loan
        subs = {"contentsKey": "PRD000155959", "contentsType": "TY02", "contentsTypeDesc": "전자책(구독형)",
                "copys": 1, "currentLoanCount": 23, "currentResvCount": 0, "loanCnt": 198}
        owned_item = {"contentsKey": "106327339", "contentsType": "TY01", "contentsTypeDesc": "전자책(소장형)",
                      "copys": 5, "currentLoanCount": 5, "currentResvCount": 0}
        loan = seoul_item_loan(subs)
        self.assertTrue(loan["subscription"])
        self.assertEqual(library_loan_state({"service_type": "Owned", "loan": loan}), "yes")
        # Loan equal to copies on a 구독형 item is still "reads now".
        self.assertEqual(library_loan_state({"service_type": "Owned", "loan": seoul_item_loan(dict(subs, currentLoanCount=1))}), "yes")
        self.assertNotIn("subscription", seoul_item_loan(owned_item))
        self.assertEqual(library_loan_state({"service_type": "Owned", "loan": seoul_item_loan(owned_item)}), "no")
        self.assertEqual(book_loan_state({"libraries": [{"service_type": "Owned", "loan": loan}]}), "yes")
        # The detail check reads the same marker from /api/contents/{id}.
        detail = {"Contents": {"contentsKey": "PRD000155959", "contentsType": "TY02", "contentsTypeDesc": "전자책(구독형)",
                               "contentsCopys": 1, "currentLoanCount": 1, "currentResvCount": 0}}
        self.assertEqual(parse_seoul_status(detail, "PRD000155959"), {"loaned": 1, "total": 1, "reserved": 0, "subscription": True})
        owned_detail = {"Contents": dict(detail["Contents"], contentsType="TY01", contentsTypeDesc="전자책(소장형)")}
        self.assertNotIn("subscription", parse_seoul_status(owned_detail, "PRD000155959"))

    def test_more_out_than_held_is_unknown(self):
        from live_search.loan import library_loan_state
        self.assertEqual(library_loan_state({"service_type": "Owned", "loan": {"total": 1, "loaned": 13, "reserved": 0}}), "unknown")
        self.assertEqual(library_loan_state({"service_type": "Owned", "loan": {"total": 1, "loaned": 1, "reserved": 0}}), "no")

    def test_unreadable_counts_are_not_attached(self):
        from live_search import loan
        closed = self.node('<div class="book"><div class="current close">예약정원이 마감되었습니다.</div></div>', '//div[@class="book"]')
        self.assertIsNone(loan.gangnam_node_loan(closed), "no numbers = unknown")
        self.assertIsNone(loan.kyobo_node_loan(self.node("<li><p>설명</p></li>", "//li")))
        self.assertIsNone(loan.eunpyeong_item_loan({"copys": 1, "loanCnt": 0, "reserveCnt": 0, "unlimitCopysYn": "Y"}), "unlimited copies")
        self.assertIsNone(loan.sen_item_loan({"copys": 5, "loanCount": "", "resvCount": 0}))
        self.assertIsNone(loan.seoul_item_loan({"copys": 1}))
        # Another book's numbers on the same page never leak into this one.
        page = self.node('<div class="bx" id="a"><div class="bx" id="b"><div class="stat"><ul><li>보유 <strong>1</strong></li>'
                         '<li>대출 <strong>0</strong></li><li>예약 <strong>0</strong></li></ul></div></div></div>', '/*')
        self.assertIsNone(loan.yes24_node_loan(page.xpath('//*[@id="a"]')[0]))
        self.assertIsNotNone(loan.yes24_node_loan(page.xpath('//*[@id="b"]')[0]))

    def test_book_rule(self):
        from live_search.loan import book_loan_state, lendable_or_unknown
        free = {"service_type": "Owned", "loan": {"total": 2, "loaned": 1, "reserved": 0}}
        out = {"service_type": "Owned", "loan": {"total": 1, "loaned": 1, "reserved": 0}}
        waiting = {"service_type": "Owned", "loan": {"total": 2, "loaned": 1, "reserved": 3}}
        unknown = {"service_type": "Owned"}
        subs = {"service_type": "Subscription"}
        self.assertEqual(book_loan_state({"libraries": [out, free]}), "yes")
        self.assertEqual(book_loan_state({"libraries": [out, subs]}), "yes")
        self.assertEqual(book_loan_state({"libraries": [out, waiting]}), "no")
        self.assertEqual(book_loan_state({"libraries": [out, unknown]}), "unknown")
        self.assertTrue(lendable_or_unknown({"libraries": [unknown]}), "unknown books are never hidden")
        self.assertFalse(lendable_or_unknown({"libraries": [out]}))

    def test_owned_groups_only_and_no_extra_requests(self):
        from config import LIBRARIES
        from live_search.connectors.yes24 import Yes24Connector
        html = ('<div class="bx"><p class="tit"><a href="/ebook/detail/?goods_id=7">책</a></p>'
                '<div class="stat"><ul><li>보유 <strong>1</strong></li><li>대출 <strong>1</strong></li><li>예약 <strong>0</strong></li></ul></div></div>')
        code = "gangseo"
        self.assertEqual((LIBRARIES[code]["platform"], LIBRARIES[code]["service_type"]), ("YES24", "Owned"))
        session = MagicMock()
        results = Yes24Connector()._parse_results(html, "https://x", code, dict(LIBRARIES[code]))
        session.get.assert_not_called()
        self.assertTrue(results and all(r.loan == {"total": 1, "loaned": 1, "reserved": 0} for r in results))
        subs_cfg = dict(LIBRARIES[code], service_type="Subscription")
        self.assertTrue(all(r.loan is None for r in Yes24Connector()._parse_results(html, "https://x", code, subs_cfg)))

    def test_loan_page_drops_only_confirmed_out_books(self):
        from live_search import service
        lib = lambda loaned, extra=None: {"code": "a", "short": "가", "service_type": "Owned", "provider": "YES24",
                                          **({"loan": {"total": 1, "loaned": loaned, "reserved": 0}} if loaned is not None else {}),
                                          **(extra or {})}
        items = [{"title": f"책{i}", "group_key": f"k{i}", "libraries": [lib(None if i % 5 == 0 else i % 2)]} for i in range(30)]
        payload = {"total": 30, "items": items, "meta": {}}
        full = service._slice_response(payload, "", 20, 0, True)
        on = service._slice_response(payload, "", 20, 0, True, loan=True)
        out_keys = {f"k{i}" for i in range(30) if i % 5 and i % 2}
        self.assertEqual(full["loan_total"], 30 - len(out_keys))
        self.assertEqual(on["loan_total"], full["loan_total"], "same count either way")
        self.assertEqual(len(full["items"]), 20)
        self.assertFalse(out_keys & {item["group_key"] for item in on["items"]})
        self.assertIn("k0", {item["group_key"] for item in on["items"]}, "unknown books stay")
        rest = service._slice_response(payload, "", 20, 20, True, loan=True)
        self.assertEqual(len(on["items"]) + len(rest["items"]), on["loan_total"])
        self.assertEqual(on["total"], full["total"], "the search's own total is unchanged")


class GuidePageRecordTests(unittest.TestCase):
    """District guide page, stage 2 (2026-12-17): daily loan record on /libraries/<key>."""

    def setUp(self):
        import guide_availability
        from datetime import datetime, timedelta, timezone
        self.ga = guide_availability
        self.now = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)  # 12:00 KST
        self.timedelta = timedelta
        from app_search import _guide_books
        from library_guides import get_library_guide
        self.guide = get_library_guide("nowon")
        usual, _total = _guide_books(self.guide, limit=40)
        self.slugs = [book["slug"] for book in usual]

    def data(self, checked_at="2026-12-17T06:40+09:00", available=(2, 5), code="nowon", guide="nowon"):
        books = [{"slug": slug, "status": "available" if i in available else "loaned", "reserved": 0}
                 for i, slug in enumerate(self.slugs)]
        ids = {slug: {"fields": {"code": code, "platform_code": "Kyobo_New", "service_type": "Owned", "brcd": f"B{i}",
                                 "title": "책", "private_note": "x"}, "found_at": "2026-12-15"}
               for i, slug in enumerate(self.slugs)}
        return {"version": 1, "libraries": {code: {"guide": guide, "checked_at": checked_at, "books": books}},
                "book_ids": {code: ids}}

    def page(self, data):
        from app_search import app
        with patch.object(self.ga, "_load", return_value=data), \
                patch.object(self.ga, "datetime", wraps=self.ga.datetime) as fake_datetime:
            fake_datetime.now.return_value = self.now
            fake_datetime.fromisoformat = self.ga.datetime.fromisoformat
            return app.test_client().get("/libraries/nowon").get_data(as_text=True)


    def test_a_card_row_without_marks_keeps_no_empty_mark_line(self):
        # Each card is cover / mark / text on rows shared with its card row (subgrid): a row where
        # no card has a mark keeps no mark line, a row with one keeps every title level.
        import re as _re
        data = self.data(available=range(12))
        for book in data["libraries"]["nowon"]["books"][12:]:
            book["status"] = "failed"
        html = self.page(data)
        grid = html.split('<ul class="seo-book-related-grid guide-books has-marks">', 1)[1].split("</ul>", 1)[0]
        cards = _re.findall(r"<li>(.*?)</li>", grid, _re.S)
        self.assertEqual(len(cards), 24)
        for card in cards:
            # cover, mark, then title and author together in one block: three rows per card
            self.assertRegex(card, r'(?s)<a [^>]*>\s*<span class="seo-book-related-cover">.*?</span>\s*'
                                   r'<span class="guide-book-mark[^"]*"[^>]*>(대출 가능|대출 중|)</span>\s*'
                                   r'<span class="guide-book-text"><span class="seo-book-related-title">')
        self.assertEqual(sum('<span class="guide-book-mark"></span>' in card for card in cards), 12)
        css = (ROOT / "public/static/css/search.css").read_text()
        rules = {
            ".page-library-guide .guide-books.has-marks": "row-gap: 0; margin-bottom: calc(-1 * var(--gap-group));",
            ".page-library-guide .guide-books.has-marks > li": "grid-row: span 3; grid-template-rows: subgrid; row-gap: 0; margin-bottom: var(--gap-group);",
            ".page-library-guide .guide-books.has-marks > li > a": "grid-row: 1 / -1; grid-template-rows: subgrid; row-gap: 0;",
            ".page-library-guide .guide-books.has-marks .guide-book-mark:empty": "min-height: 6px; margin-top: 0;",
        }
        for selector, needed in rules.items():
            with self.subTest(selector):
                body = _re.search(_re.escape(selector) + r" \{([^}]*)\}", css)
                self.assertIsNotNone(body)
                for part in needed.split(";"):
                    if part.strip():
                        self.assertIn(part.strip(), body.group(1))
        # 6px empty line + 2px title margin = the 8px a page without marks keeps under the cover
        self.assertIn(".page-library-guide .guide-books:not(.has-marks) .seo-book-related-title { margin-top: 8px; }", css)
        self.assertIn(".page-library-guide .guide-books .seo-book-related-title { margin-top: 2px;", css)
    def headline(self, html):
        found = re.search(r'<p class="guide-checked">(.*?)</p>', html, re.S)
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", found.group(1))).strip() if found else None

    def marks(self, html):
        return re.findall(r'<span class="guide-book-mark( is-loaned)?"[^>]*>([^<]*)</span>', html)

    def test_fresh_record_marks_lendable_books_first(self):
        html = self.page(self.data())
        # Of the 24 books shown, the record has all; 2 could be borrowed.
        self.assertEqual(self.headline(html), "12월 17일 오전 6:40에 확인했을 때 24권 중 2권을 빌릴 수 있었어요.")
        # Only the clock time stays together; the rest wraps freely (no text cut off at 200%).
        self.assertIn('12월 17일 <span class="guide-nowrap">오전 6:40</span>에 확인했을 때', html)
        self.assertNotIn('guide-checked-end', html)
        self.assertIn("노원구 전자도서관에 있는 인기 전자책", html, "the list title stays")
        links = re.findall(r'href="/books/([^"]+)" data-guide-book="(\d+)" data-tag="([a-z_]+)"', html)
        self.assertEqual([slug for slug, _i, _t in links[:2]], [self.slugs[2], self.slugs[5]], "lendable books first")
        self.assertEqual([tag for _s, _i, tag in links[:3]], ["morning_available", "morning_available", "none"])
        marks = self.marks(html)
        self.assertEqual(len(marks), 24, "every book has its mark line")
        self.assertEqual(marks[:3], [("", "대출 가능"), ("", "대출 가능"), (" is-loaned", "대출 중")])
        self.assertEqual(sum(1 for _c, text in marks if text == "대출 중"), 22, "no empty mark for a recorded book")
        # The mark sits between the cover and the title.
        self.assertRegex(html, r'seo-book-related-cover">.*?</span>\s*<span class="guide-book-mark[^"]*"[^>]*>[^<]*</span>\s*<span class="guide-book-text"><span class="seo-book-related-title"')
        self.assertEqual(html.count("data-status-lib="), 8, "only the first 8 books are asked again")
        self.assertNotIn("private_note", html, "only status fields reach the page")
        self.assertIn("지금 상태는 바뀌었을 수 있어요. 책을 누르면 도서관별 대출 상태가 나와요.", html)
        # The first HTML has only the save button's place, never the button.
        self.assertIn('<div class="guide-save" id="guide-save" data-guide-key="nowon" data-codes="nowon"></div>', html)
        self.assertNotIn("내 도서관으로 저장", html)

    def test_headline_all_and_none(self):
        everything = self.page(self.data(checked_at="2026-12-16T18:37+09:00", available=range(100)))
        self.assertEqual(self.headline(everything), "12월 16일 오후 6:37에 확인했을 때 24권 모두 빌릴 수 있었어요.")
        self.assertEqual({text for _c, text in self.marks(everything)}, {"대출 가능"})
        nothing = self.page(self.data(available=()))
        self.assertEqual(self.headline(nothing), "12월 17일 오전 6:40에 확인했을 때 24권 모두 대출 중이었어요.")
        self.assertEqual({(c, text) for c, text in self.marks(nothing)}, {(" is-loaned", "대출 중")})
        for html in (everything, nothing, self.page(self.data())):
            section = re.search(r'guide-books-title.*?</section>', html, re.S).group(0)
            for word in ("아침", "지금 대출 가능", "확인 당시", "is-live"):
                self.assertNotIn(word, section)

    def test_books_the_record_does_not_have_keep_an_empty_line(self):
        data = self.data()
        data["libraries"]["nowon"]["books"] = data["libraries"]["nowon"]["books"][:20]
        html = self.page(data)
        self.assertEqual(self.headline(html), "12월 17일 오전 6:40에 확인했을 때 20권 중 2권을 빌릴 수 있었어요.")
        marks = self.marks(html)
        self.assertEqual(len(marks), 24)
        self.assertEqual(sum(1 for _c, text in marks if text == ""), 4)

    def test_a_record_that_knows_fewer_than_half_shows_no_marks(self):
        # 12-31: right after the page lists changed, the morning record still holds the
        # old books; marking 2-7 of 24 cards left blank lines and an odd headline.
        before = self.page({})
        data = self.data()
        page_books = data["libraries"]["nowon"]["books"][:24]
        data["libraries"]["nowon"]["books"] = page_books[:11]  # 11 of 24
        html = self.page(data)
        self.assertNotIn("guide-checked", html)
        self.assertNotIn("확인했을 때", html)
        self.assertNotIn("guide-book-mark", html, "no mark line, so no blank line under the cover")
        self.assertNotIn("has-marks", html)
        self.assertNotIn("data-status-lib", html, "the page asks nothing again either")
        self.assertIn("대출 상태는 책 상세에서 확인할 수 있어요.", html)
        self.assertEqual(re.findall(r'href="/books/([^"]+)"', html), re.findall(r'href="/books/([^"]+)"', before))
        data["libraries"]["nowon"]["books"] = page_books[:12]  # half: as before
        html = self.page(data)
        self.assertEqual(self.headline(html), "12월 17일 오전 6:40에 확인했을 때 12권 중 2권을 빌릴 수 있었어요.")
        self.assertEqual(len(self.marks(html)), 24)

    def test_the_page_asks_again_only_for_marked_books(self):
        data = self.data()
        books = data["libraries"]["nowon"]["books"]
        books[3]["status"] = "failed"  # in the record, but no state
        html = self.page(data)
        asked = re.findall(r'<span class="guide-book-mark[^"]*" data-status-lib="[^"]*">([^<]*)</span>', html)
        self.assertEqual(len(asked), 7, "the failed book, among the first 8, is not asked")
        self.assertNotIn("", asked, "a card the record left blank is never marked by the page")

    def test_small_guides_follow_the_same_half_rule(self):
        from app_search import _guide_book_list
        from library_guides import get_library_guide
        for key, shown in (("seongbuk", 5), ("yeongdeungpo", 7)):
            guide = get_library_guide(key)
            plain, _total = _guide_book_list(guide, None)
            slugs = [book["slug"] for book in plain]
            self.assertEqual(len(slugs), shown, key)
            need = (shown + 1) // 2
            for known, marked in ((need - 1, False), (need, True)):
                record = {"label": "x", "status": {slug: "available" for slug in slugs[:known]},
                          "order": slugs[:known], "ids": {slug: {"code": key} for slug in slugs[:known]}}
                books, _total = _guide_book_list(guide, record)
                states = [book["guide_state"] for book in books]
                self.assertEqual(any(states), marked, (key, known))
                if not marked:
                    self.assertEqual([book["slug"] for book in books], slugs)
                    self.assertFalse(any(book["guide_status_lib"] for book in books))

    def test_old_missing_or_broken_records_show_the_page_as_before(self):
        before = self.page({})
        for data in (self.data(checked_at="2026-12-15T11:59+09:00"),  # 48 h and 1 minute
                     self.data(guide="dobong"), self.data(checked_at="not a time"),
                     {"version": 2, "libraries": self.data()["libraries"]}):
            html = self.page(data)
            self.assertNotIn("guide-checked", html)
            self.assertNotIn("guide-book-mark", html)
            self.assertNotIn("data-status-lib", html)
            self.assertIn("대출 상태는 책 상세에서 확인할 수 있어요.", html)
            self.assertEqual(re.findall(r'href="/books/([^"]+)"', html), re.findall(r'href="/books/([^"]+)"', before))
        html = self.page(self.data(checked_at="2026-12-15T12:01+09:00"))  # 47 h 59 min
        self.assertIn("guide-checked", html)

    def test_time_label(self):
        from datetime import datetime
        self.assertEqual(self.ga.time_label(datetime.fromisoformat("2026-12-15T00:05+09:00")), "12월 15일 오전 12:05")
        self.assertEqual(self.ga.time_label(datetime.fromisoformat("2026-12-15T12:30+09:00")), "12월 15일 오후 12:30")


from collections import Counter  # noqa: E402
import tempfile  # noqa: E402
from urllib.parse import unquote  # noqa: E402

from book_stories import get_book_story  # noqa: E402
from seo_books import get_seo_books  # noqa: E402


class GuideBookPickTests(unittest.TestCase):
    """Guide pages' '인기 전자책' lists (12-30): held by the guide, at most two guide pages per
    book, well-known books first, the same on every visit."""

    @staticmethod
    def fake(slug, holders, count):
        libraries = [{"code": code, "service_type": "Subscription" if code.endswith("_subs") else "Owned"}
                     for code in holders]
        return {"slug": slug, "title": slug, "snapshot": {"image_url": "x", "holding_count": count,
                                                         "libraries": libraries}}

    def test_rules_on_a_small_catalog(self):
        import guide_books
        guides = [{"key": key, "codes": [key]} for key in ("a", "b", "c")]
        books = [self.fake(f"top{i}", ["a", "b", "c"], 30 - i) for i in range(3)]
        books += [self.fake(f"mid{i}", ["a", "b", "c"], 20) for i in range(6)]
        books += [self.fake("rare", ["a", "b", "c"], 3), self.fake("only-c", ["c"], 25)]
        with patch.object(guide_books, "PAGE_BOOKS", 4):
            picks = guide_books.pick_books(guides, books, limit=4)
        seen = Counter(book["slug"] for chosen in picks.values() for book in chosen)
        self.assertTrue(all(count <= 2 for count in seen.values()), seen)
        self.assertNotIn("rare", seen)  # held by few libraries: only to fill up
        self.assertIn("only-c", [book["slug"] for book in picks["c"]])
        self.assertNotIn("only-c", [book["slug"] for book in picks["a"] + picks["b"]])
        for chosen in picks.values():  # most-held first on the page
            counts = [book["snapshot"]["holding_count"] for book in chosen]
            self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertEqual(picks, guide_books.pick_books(guides, books, limit=4))

    def test_a_guide_with_few_books_still_fills_its_page(self):
        import guide_books
        guides = [{"key": key, "codes": [key]} for key in ("a", "b", "c")]
        books = [self.fake(f"b{i}", ["a", "b", "c"], 30 - i) for i in range(2)] + [self.fake("low", ["c"], 2)]
        picks = guide_books.pick_books(guides, books, limit=3)
        self.assertEqual({key: len(chosen) for key, chosen in picks.items()}, {"a": 2, "b": 2, "c": 3})

    def test_the_owned_collection_goes_first(self):
        import guide_books
        guide = {"key": "gwangjin", "codes": ["gwangjin", "gwangjin_subs"]}
        books = [self.fake("subs-only", ["gwangjin_subs"], 30), self.fake("owned", ["gwangjin"], 20)]
        with patch.object(guide_books, "PAGE_BOOKS", 1):
            picks = guide_books.pick_books([guide], books, limit=1)
        self.assertEqual([book["slug"] for book in picks["gwangjin"]], ["owned"])

    def test_real_guide_pages(self):
        from app_search import _guide_books, get_library_guides
        guides = get_library_guides()
        shown = {}
        for guide in guides:
            books, total = _guide_books(guide)
            codes = set(guide["codes"])
            self.assertEqual(len(books), min(24, total), guide["key"])
            for book in books:
                self.assertTrue(any(lib.get("code") in codes for lib in book["snapshot"]["libraries"]),
                                (guide["key"], book["slug"]))
            shown[guide["key"]] = [book["slug"] for book in books]
        pages = Counter(slug for slugs in shown.values() for slug in slugs)
        full = [key for key, slugs in shown.items() if len(slugs) == 24]
        self.assertGreater(len(pages), 24 * len(full) // 3)  # was about 2 pages' worth before 12-30
        self.assertEqual(shown, {guide["key"]: [book["slug"] for book in _guide_books(guide)[0]] for guide in guides})

    def test_the_morning_check_asks_for_the_page_books(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_guide_availability as builder
        from app_search import _guide_books
        from library_guides import get_library_guide
        for key, code in (("gwangjin", "gwangjin"), ("mapo", "mapo"), ("sen", "sen_owned")):
            page = [book["slug"] for book in _guide_books(get_library_guide(key))[0]]
            asked = [book["slug"] for book in builder.candidates(code, 40, key)]
            self.assertEqual(asked[:len(page)], page, key)

    def test_an_older_record_adds_no_other_books(self):
        import guide_availability
        from app_search import _guide_book_list, _guide_books
        from library_guides import get_library_guide
        guide = get_library_guide("mapo")
        page = [book["slug"] for book in _guide_books(guide)[0]]
        other = next(book["slug"] for book in get_seo_books()
                     if book["slug"] not in page and any(lib.get("code") == "mapo"
                                                         for lib in (book.get("snapshot") or {}).get("libraries") or []))
        known = [page[5]] + page[12:24]  # half the page, plus a book from before
        status = {slug: "loaned" for slug in known}
        status.update({other: "available", page[5]: "available"})
        record = {"label": "x", "status": status, "order": [other] + known, "ids": {}}
        books, _total = _guide_book_list(guide, record)
        slugs = [book["slug"] for book in books]
        self.assertNotIn(other, slugs)
        self.assertEqual(slugs[0], page[5])
        self.assertEqual(sorted(slugs), sorted(page))

    def test_older_yearly_editions_are_not_picked(self):
        import guide_books
        books = [self.fake(title, ["a"], 30) for title in
                 ("트렌드 코리아 2021", "트렌드 코리아 2022", "트렌드 코리아 2027", "1984", "2000년생이 온다",
                  "AI 2041", "서울, 1964년 겨울", "2026 한국이 열광할 세계 트렌드", "이코노미스트 2027 세계대전망")]
        for book in books:
            book["title"] = book["slug"]
        self.assertEqual(guide_books.past_editions(books, 2026), {"트렌드 코리아 2021", "트렌드 코리아 2022"})
        self.assertEqual(guide_books.past_editions(books, 2027),
                         {"트렌드 코리아 2021", "트렌드 코리아 2022", "2026 한국이 열광할 세계 트렌드"})
        picks = guide_books.pick_books([{"key": "a", "codes": ["a"]}], books, limit=9, year=2027)
        picked = {book["slug"] for book in picks["a"]}
        self.assertIn("1984", picked, "a title that is only a number stays")
        self.assertIn("2000년생이 온다", picked)
        self.assertIn("트렌드 코리아 2027", picked)
        self.assertNotIn("트렌드 코리아 2021", picked)
        # The real catalog: no guide page lists an older 트렌드 코리아.
        from app_search import _guide_books, get_library_guides
        for guide in get_library_guides():
            for book in _guide_books(guide, limit=guide_books.PICK_LIMIT)[0]:
                found = re.fullmatch(r"트렌드 코리아 (20\d\d)", book["title"])
                self.assertTrue(not found or found.group(1) == "2027", (guide["key"], book["title"]))


class BookPageChangeTests(unittest.TestCase):
    """Sitemap lastmod for /books/<slug> (12-30): the day the page's content changed, not the
    day its holdings were re-checked."""

    def book(self, **changes):
        snapshot = {"image_url": "https://a/1.jpg", "holding_count": 2, "library_count": 2, "checked_at": "2026-12-27",
                    "matched_title": "책", "libraries": [{"code": "mapo", "service_type": "Owned", "provider": "교보문고"},
                                                         {"code": "nowon", "service_type": "Owned", "provider": "YES24"}]}
        snapshot.update(changes.pop("snapshot", {}))
        return {"slug": "책", "title": "책", "link_title": "책", "author": "저자", "publisher": "출판사",
                "snapshot": snapshot, **changes}

    def test_only_what_a_reader_sees_counts(self):
        import book_page_changes as changes
        mark = changes.page_mark(self.book())
        self.assertEqual(mark, changes.page_mark(self.book(snapshot={"checked_at": "2026-12-30",
                                                                    "image_url": "https://b/1.jpg"})))
        moved = {"holding_count": 1, "libraries": [{"code": "mapo", "service_type": "Owned", "provider": "교보문고"}]}
        for other in (self.book(snapshot=moved), self.book(author="다른 저자"),
                      self.book(snapshot={"matched_title": "책 (영문판)"})):
            self.assertNotEqual(mark, changes.page_mark(other))

    def test_a_refresh_keeps_the_day_unless_the_page_changed(self):
        import book_page_changes as changes
        first = changes.updated({}, [self.book()], "2026-12-27")
        same = changes.updated(first, [self.book(snapshot={"checked_at": "2026-12-30"})], "2026-12-30")
        self.assertEqual(same["책"]["day"], "2026-12-27")
        moved = changes.updated(first, [self.book(publisher="다른 출판사")], "2026-12-30")
        self.assertEqual(moved["책"]["day"], "2026-12-30")
        self.assertEqual(changes.updated(first, [], "2026-12-30"), {})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "changes.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(changes.dump(moved))
            self.assertEqual(changes.load(path), moved)

    def test_sitemap_dates(self):
        import book_page_changes as changes
        from app_search import app
        books = get_seo_books()
        plain = next(book for book in books if book.get("snapshot") and not get_book_story(book["slug"]))
        story_book = next(book for book in books if book.get("snapshot") and get_book_story(book["slug"]))
        records = {plain["slug"]: {"mark": changes.page_mark(plain), "day": "2026-12-03"},
                   story_book["slug"]: {"mark": changes.page_mark(story_book), "day": "2026-12-01"}}
        with patch.object(changes, "load", return_value=records):
            body = app.test_client().get("/sitemap-ebooks.xml").get_data(as_text=True)
        days = dict(re.findall(r"<loc>[^<]*/books/([^<]+)</loc><lastmod>([^<]+)</lastmod>", body))
        days = {unquote(slug): day for slug, day in days.items()}
        self.assertEqual(days[plain["slug"]], "2026-12-03")
        self.assertEqual(days[story_book["slug"]], max("2026-12-01", get_book_story(story_book["slug"])["updated"][:10]))
        unrecorded = next(book for book in books if book.get("snapshot") and book["slug"] not in records
                          and not get_book_story(book["slug"]))
        self.assertEqual(days[unrecorded["slug"]], unrecorded["snapshot"]["checked_at"][:10])

    def test_the_stored_days_match_the_catalog(self):
        import book_page_changes as changes
        records = changes.load()
        matched = sum(1 for book in get_seo_books() if changes.changed_day(book, "", records))
        self.assertGreater(matched, len(get_seo_books()) * 9 // 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
