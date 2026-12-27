"""Offline transport/auth/deadline/zero-result regressions for the library relay."""

import ast
import base64
import contextlib
import io
import json
import os
import re
from pathlib import Path
from urllib.parse import quote
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))

import requests
from flask import Flask
import library_relay_app
from config import LIBRARIES, library_notice_name
from live_search import relay
from live_search.connectors.kyobo import KyoboNewConnector
from live_search.connectors.yes24 import Yes24Connector
import status_api_routes

# Compact fixtures preserve the actual successful/zero document structures
# observed at the two official sites. No production user data is copied here.
KYOBO_RESULT = '''<html><body><div class="book_resultTxt">검색결과 총 1개</div>
<ul class="book_resultList"><li><ul><li class="tit"><a onclick="fnContentClick(this, '001', '12345', '1101', '')">검증 도서</a></li>
<li class="writer">검증 저자<span>검증 출판사</span></li></ul></li></ul></body></html>'''
KYOBO_ZERO = '''<html><body><div class="book_resultTxt"><p><strong>검증</strong> 에 대한 검색 결과가 없습니다.</p></div></body></html>'''
YES24_RESULT = '''<html><body><div class="total">전체 <em>1</em>건</div><div class="ebook-list"><div class="bx clearfix">
<p class="tit"><a href="/ebook/detail?goods_id=12345">검증 도서</a></p><p class="writer">검증 저자</p>
<p class="detail"><span>검증 출판사</span><span>2026</span><span>예스24</span></p></div></div></body></html>'''
YES24_ZERO = '<html><body><div class="total">전체 <em>0</em>건 (0 / 0)</div><div class="ebook-list"></div></body></html>'
KYOBO_STATUS = '<html><body><p class="use">대출 : 1 / 3 예약 : 2</p></body></html>'
YES24_STAT = '<div class="stat"><li>보유<strong>3</strong></li><li>대출<strong>1</strong></li><li>예약<strong>2</strong></li></div>'
YES24_STATUS = '<html><body><div class="ebook-view">' + YES24_STAT + '</div><input name="return_url" value="/ebook/detail/?goods_id=12345"></body></html>'
YES24_STATUS_LIST = '<html><body><div class="ebook-list"><div class="bx"><a href="/ebook/detail?goods_id=12345">검증</a>' + YES24_STAT + '</div></div></body></html>'
SECRET = "offline-test-secret-which-is-at-least-32-bytes"
ENV = {"LIBRARY_RELAY_ENABLED": "1", "LIBRARY_RELAY_MODE": "0",
       "LIBRARY_RELAY_CODES": "seongbuk,yeongdeungpo", "LIBRARY_RELAY_SECRET": SECRET,
       "LIBRARY_RELAY_URL": "https://offline-relay.vercel.app", "VERCEL_REGION": "icn1"}


def response(html, status=200):
    value = requests.Response()
    value.status_code = status
    value._content = html.encode("utf-8")
    value.encoding = "utf-8"
    value.headers["Content-Type"] = "text/html; charset=utf-8"
    return value


class StreamResponse:
    def __init__(self, body, status=200, headers=None, chunks=None):
        self.body = body
        self.status_code = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def iter_content(self, chunk_size):
        if self.chunks is not None:
            yield from self.chunks
        else:
            for index in range(0, len(self.body), chunk_size):
                yield self.body[index:index + chunk_size]


def session_with(method, result):
    session = MagicMock()
    session.__enter__.return_value = session
    getattr(session, method).return_value = result
    return session


def payload(code="seongbuk", operation="kyobo_search", params=None):
    return {"version": 1, "library_code": code, "operation": operation,
            "params": params if params is not None else {"query": "검증", "field": "ctts", "limit": 10},
            "budget_ms": 4000}


def envelope(html):
    return {"version": 1, "ok": True, "upstream_status": 200,
            "content_type": "text/html; charset=utf-8",
            "body_base64": base64.b64encode(html.encode("utf-8")).decode("ascii"), "region": "icn1"}


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, ENV)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.client = library_relay_app.app.test_client()

    def signed_post(self, value=None, body=None, timestamp=None, signature=None, **kwargs):
        body = body if body is not None else json.dumps(value or payload(), ensure_ascii=False).encode()
        stamp = timestamp or str(int(time.time()))
        headers = {relay.TIMESTAMP_HEADER: stamp,
                   relay.SIGNATURE_HEADER: signature or relay.signature(stamp, body)}
        headers.update(kwargs.pop("headers", {}))
        return self.client.post(relay.RELAY_PATH, data=body, content_type="application/json", headers=headers, **kwargs)

    def test_health_and_isolated_route_map(self):
        self.assertEqual(self.client.get("/health").json, {"ok": True, "mode": "library-relay", "region": "icn1"})
        for url in ("/", "/api/live_search", "/api/shared_shelves", "/api/kyobo_status", "/static/js/search.js"):
            self.assertEqual(self.client.get(url).status_code, 404)
        check = subprocess.run([sys.executable, "-c", "import index,sys; assert 'app_search' not in sys.modules; assert 'db' not in sys.modules; assert len(list(index.app.url_map.iter_rules())) == 2"],
                               cwd=ROOT, env={**os.environ, "LIBRARY_RELAY_MODE": "1"}, capture_output=True)
        self.assertEqual(check.returncode, 0, check.stderr.decode())

    def test_entrypoint_has_unconditional_export_and_preserves_normal_app(self):
        tree = ast.parse((ROOT / "index.py").read_text(encoding="utf-8"))
        exports = [node for node in tree.body if isinstance(node, ast.ImportFrom)
                   and node.module == "app_entrypoint"
                   and any((alias.asname or alias.name) == "app" for alias in node.names)]
        self.assertEqual(len(exports), 1)
        check = subprocess.run([sys.executable, "-c", "import index,sys; assert 'app_search' in sys.modules; assert 'library_relay_app' not in sys.modules; routes = {r.rule for r in index.app.url_map.iter_rules()}; assert '/api/live_search' in routes; assert '/internal/library-page' not in routes"],
                               cwd=ROOT, env={**os.environ, "LIBRARY_RELAY_MODE": "0"}, capture_output=True)
        self.assertEqual(check.returncode, 0, check.stderr.decode())

    def test_auth_and_invalid_payload_never_fetch(self):
        with patch.object(library_relay_app, "fetch_upstream") as fetch:
            self.assertEqual(self.client.post(relay.RELAY_PATH, json=payload()).status_code, 401)
            self.assertEqual(self.signed_post(signature="0" * 64).status_code, 401)
            for delta in (-61, 61):
                self.assertEqual(self.signed_post(timestamp=str(int(time.time()) + delta)).status_code, 401)
            wrong = []
            for key, val in (("url", "http://127.0.0.1/"), ("headers", {}), ("cookie", "secret")):
                wrong.append({**payload(), key: val})
            for key, val in (("library_code", "gwanak"), ("library_code", {}), ("operation", "yes24_search"),
                             ("budget_ms", True), ("budget_ms", 4501), ("budget_ms", 0), ("version", True)):
                wrong.append({**payload(), key: val})
            wrong.extend([payload(params={"query": "x", "field": "ctts", "limit": True}),
                          payload(params={"query": "x\n", "field": "ctts", "limit": 1}),
                          payload(params={"query": "x" * 501, "field": "ctts", "limit": 1}),
                          payload(params={"query": "x", "field": "ctts", "limit": 1, "url": "x"}),
                          payload("yeongdeungpo", "yes24_detail", {"goods_id": "//localhost"})])
            for value in wrong:
                self.assertEqual(self.signed_post(value).status_code, 400)
            for raw in (b"{", b'{"version":1,"version":1}', b'[]'):
                self.assertEqual(self.signed_post(body=raw).status_code, 400)
            self.assertEqual(self.signed_post(body=b"x" * (relay.MAX_REQUEST_BYTES + 1)).status_code, 413)
            self.assertEqual(self.signed_post(query_string={"url": "x"}).status_code, 400)
            fetch.assert_not_called()

    def test_fixed_recipes(self):
        cases = [payload(), payload("seongbuk", "kyobo_detail", {"brcd": "123", "ctts_dvsn_code": "001", "ctgr_id": "", "sntn_auth_code": ""})]
        for code in ("yeongdeungpo", "songpa_owned", "gangseo"):
            cases.extend([payload(code, "yes24_search", {"query": "https://127.0.0.1/?next=x", "field": "total"}),
                          payload(code, "yes24_detail", {"goods_id": "123"}), payload(code, "yes24_list", {})])
        for case in cases:
            url, headers = relay.page_recipe(case)
            self.assertTrue(url.startswith(relay.ORIGINS[case["library_code"]] + "/"))
            self.assertEqual(headers["Referer"], relay.ORIGINS[case["library_code"]])
            self.assertNotIn("Cookie", headers)
        for op in ("kyobo_search", "kyobo_detail"):
            with self.assertRaises(relay.RelayError):
                relay.page_recipe(payload("yeongdeungpo", op))

    def test_upstream_bounded_and_no_header_forwarding(self):
        upstream = session_with("get", StreamResponse(KYOBO_RESULT.encode()))
        with patch.object(relay, "make_session", return_value=upstream):
            result = self.signed_post(headers={"Authorization": "CANARY", "Cookie": "CANARY"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(base64.b64decode(result.json["body_base64"]).decode(), KYOBO_RESULT)
        options = upstream.get.call_args.kwargs
        self.assertFalse(options["allow_redirects"])
        self.assertFalse(options["verify"])
        self.assertNotIn("Authorization", options["headers"])
        self.assertNotIn("Cookie", options["headers"])
        self.assertLessEqual(options["timeout"].total, 4)

    def test_songpa_relay_uses_strict_tls_only_and_sanitizes_errors(self):
        modern = session_with("get", StreamResponse(YES24_RESULT.encode()))
        with patch.object(relay.requests, "Session", return_value=modern) as factory, patch.object(relay, "make_session") as legacy:
            value = relay.fetch_upstream(payload("songpa_owned", "yes24_search", {"query": "검증", "field": "total"}))
        self.assertTrue(value["ok"])
        factory.assert_called_once_with()
        legacy.assert_not_called()
        modern.mount.assert_not_called()
        self.assertFalse(modern.trust_env)
        self.assertTrue(modern.get.call_args.kwargs["verify"])
        self.assertFalse(modern.get.call_args.kwargs["allow_redirects"])
        self.assertLessEqual(modern.get.call_args.kwargs["timeout"].total, 4)
        for code in ("seongbuk", "yeongdeungpo", "gangseo"):
            upstream = session_with("get", StreamResponse(KYOBO_RESULT.encode()))
            sample = payload() if code == "seongbuk" else payload(code, "yes24_search", {"query": "검증", "field": "total"})
            with patch.object(relay, "make_session", return_value=upstream) as legacy, patch.object(relay.requests, "Session") as factory:
                self.assertTrue(relay.fetch_upstream(sample)["ok"])
            legacy.assert_called_once_with()
            factory.assert_not_called()
            self.assertFalse(upstream.get.call_args.kwargs["verify"])
        modern.get.side_effect = requests.exceptions.SSLError("SONGPA-URL-SECRET-CANARY")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), patch.object(relay.requests, "Session", return_value=modern):
            result = self.signed_post(payload("songpa_owned", "yes24_search", {"query": "검증", "field": "total"}))
        self.assertEqual(result.status_code, 502)
        self.assertEqual(result.json["error"], "transport_error")
        self.assertNotIn("CANARY", result.get_data(as_text=True) + out.getvalue())
        self.assertFalse(relay.relay_enabled("songpa_owned"))

    def test_upstream_errors_size_and_timeout(self):
        cases = [(StreamResponse(b"", 302), "redirect"), (StreamResponse(b"", 429), "upstream_http"),
                 (StreamResponse(b"{}", headers={"Content-Type": "application/json"}), "invalid_document"),
                 (StreamResponse(b"<html>truncated"), "invalid_document"),
                 (StreamResponse(b"", headers={"Content-Type": "text/html", "Content-Length": str(relay.MAX_PAGE_BYTES + 1)}), "body_too_large"),
                 (StreamResponse(b"", chunks=[b"x" * relay.MAX_PAGE_BYTES, b"x"]), "body_too_large")]
        for upstream_response, expected in cases:
            with patch.object(relay, "make_session", return_value=session_with("get", upstream_response)):
                value = self.signed_post()
            self.assertEqual(value.status_code, 502)
            self.assertEqual(value.json["error"], expected)
        failing = session_with("get", None)
        failing.get.side_effect = requests.Timeout("SECRET-CANARY")
        with patch.object(relay, "make_session", return_value=failing):
            value = self.signed_post()
        self.assertEqual(value.status_code, 504)
        self.assertNotIn("SECRET-CANARY", value.get_data(as_text=True))
        with patch.object(relay.time, "monotonic", side_effect=[0, 0, 5]):
            with patch.object(relay, "make_session", return_value=session_with("get", StreamResponse(KYOBO_RESULT.encode()))):
                with self.assertRaises(relay.RelayError):
                    relay.fetch_upstream(payload())

    def test_client_preserves_bytes_and_uses_verified_tls(self):
        remote = session_with("post", StreamResponse(json.dumps(envelope(YES24_RESULT)).encode()))
        with patch.object(relay.requests, "Session", return_value=remote):
            value = relay.fetch_page("yeongdeungpo", "yes24_search", {"query": "검증", "field": "total"}, relay.operation_deadline(4.5))
        self.assertEqual(value.content, YES24_RESULT.encode())
        self.assertEqual(value.text, YES24_RESULT)
        options = remote.post.call_args.kwargs
        self.assertTrue(options["verify"])
        self.assertFalse(options["allow_redirects"])
        self.assertFalse(remote.trust_env)
        self.assertLessEqual(options["timeout"].total, 4.5)
        self.assertTrue(relay.authenticated(options["headers"][relay.TIMESTAMP_HEADER], options["headers"][relay.SIGNATURE_HEADER], options["data"]))
        self.assertLess(json.loads(options["data"])["budget_ms"], 4500)

    def test_client_url_errors_and_deadlines_fail_closed(self):
        for url in ("http://x.vercel.app", "https://localhost", "https://x.vercel.app.evil", "https://u@x.vercel.app", "https://x.vercel.app:443", "https://x.vercel.app/path", "https://x.vercel.app?q=x"):
            with patch.dict(os.environ, {"LIBRARY_RELAY_URL": url}), patch.object(relay.requests, "Session") as session:
                with self.assertRaises(relay.RelayError):
                    relay.fetch_page("seongbuk", "kyobo_search", payload()["params"], relay.operation_deadline(4.5))
                session.assert_not_called()
        with patch.object(relay.requests, "Session") as session:
            with self.assertRaises(relay.RelayError):
                relay.fetch_page("seongbuk", "kyobo_search", payload()["params"], time.monotonic() - 1)
            session.assert_not_called()
        for data in (b"not json CANARY", json.dumps({**envelope(KYOBO_RESULT), "body_base64": "CANARY!!!"}).encode(), json.dumps({**envelope(KYOBO_RESULT), "url": "CANARY"}).encode()):
            with patch.object(relay.requests, "Session", return_value=session_with("post", StreamResponse(data))):
                with self.assertRaises(relay.RelayError) as error:
                    relay.fetch_page("seongbuk", "kyobo_search", payload()["params"], relay.operation_deadline(4.5))
                self.assertNotIn("CANARY", str(error.exception))

    def test_flag_disabled_and_other_libraries_preserve_direct_path(self):
        for code in LIBRARIES:
            if code not in ("seongbuk", "yeongdeungpo"):
                self.assertFalse(relay.relay_enabled(code))
        with patch.dict(os.environ, {"LIBRARY_RELAY_MODE": "1"}):
            self.assertFalse(relay.relay_enabled("seongbuk"))
        for code, connector, fixture, enabled in (("seongbuk", KyoboNewConnector(), KYOBO_RESULT, "0"), ("yeongdeungpo", Yes24Connector(), YES24_RESULT, "0"), ("yongsan", KyoboNewConnector(), KYOBO_RESULT, "1"), ("songpa_owned", Yes24Connector(), YES24_RESULT, "1")):
            target = "live_search.connectors.kyobo" if isinstance(connector, KyoboNewConnector) else "live_search.connectors.yes24"
            direct = MagicMock()
            direct.get.return_value = response(fixture)
            session_target = patch.object(connector, "_session", return_value=direct) if isinstance(connector, KyoboNewConnector) else patch(target + ".make_session", return_value=direct)
            with patch.dict(os.environ, {"LIBRARY_RELAY_ENABLED": enabled}), session_target, patch(target + ".fetch_page") as remote:
                results = connector.search_library(code, LIBRARIES[code], "검증", "title", 10, 2.5)
                self.assertEqual(len(results), 1)
                self.assertEqual(direct.get.call_args.kwargs["timeout"], 2.5)
                self.assertFalse(direct.get.call_args.kwargs["verify"])
                remote.assert_not_called()

    def test_yes24_direct_zero_result_and_error_documents(self):
        maintenance = "<html><body><h1>서비스 점검 중입니다</h1></body></html>"
        failures = (maintenance, "<html><body>로그인이 필요합니다.</body></html>",
                    "<html><body>Access denied</body></html>",
                    YES24_ZERO.replace("0</em>", "5</em>"),  # count says books but none readable
                    YES24_RESULT.replace('class="tit"', 'class="x"'))
        for code in ("yeongdeungpo", "songpa_owned"):
            for fixture, expected in ((YES24_RESULT, 1), (YES24_ZERO, 0)) + tuple((item, None) for item in failures):
                direct = MagicMock()
                direct.get.return_value = response(fixture)
                with patch.dict(os.environ, {"LIBRARY_RELAY_ENABLED": "0"}), \
                        patch("live_search.connectors.yes24.make_session", return_value=direct), \
                        patch("live_search.connectors.yes24.fetch_page") as remote:
                    if expected is None:
                        with self.assertRaises(requests.RequestException):
                            Yes24Connector().search_library(code, LIBRARIES[code], "검증", "title_author", 10, 2.5)
                    else:
                        results = Yes24Connector().search_library(code, LIBRARIES[code], "검증", "title_author", 10, 2.5)
                        self.assertEqual(len(results), expected)
                        if expected:
                            self.assertEqual((results[0].title, results[0].identifiers["goods_id"]), ("검증 도서", "12345"))
                    remote.assert_not_called()

    def test_kyobo_direct_zero_result_and_error_documents(self):
        # The 광진 구독형 site answered every search with this error page (HTTP 200).
        library_error = ("<html><head><script>var library = '광진구립도서관(구독)';</script></head>"
                         "<body><p>도서관 정보 조회에 실패했습니다. 관리자에게 문의바랍니다.</p></body></html>")
        failures = (library_error, "<html><body><h1>서비스 점검 중입니다</h1></body></html>",
                    "<html><body>Access denied</body></html>",
                    KYOBO_RESULT.replace('class="tit"', 'class="x"'))  # list exists but no book readable
        for code in ("gangdong_subs", "seodaemun_subs", "gwangjin", "mapo"):
            for fixture, expected in ((KYOBO_RESULT, 1), (KYOBO_ZERO, 0)) + tuple((item, None) for item in failures):
                for field in ("title_author", "author", "publisher"):
                    direct = MagicMock()
                    direct.get.return_value = response(fixture)
                    connector = KyoboNewConnector()
                    with patch.dict(os.environ, {"LIBRARY_RELAY_ENABLED": "0"}), \
                            patch.object(connector, "_session", return_value=direct), \
                            patch("live_search.connectors.kyobo.fetch_page") as remote:
                        if expected is None:
                            with self.assertRaises(requests.RequestException):
                                connector.search_library(code, LIBRARIES[code], "검증", field, 10, 2.5)
                        else:
                            results = connector.search_library(code, LIBRARIES[code], "검증", field, 10, 2.5)
                            self.assertEqual(len(results), expected)
                            if expected:
                                self.assertEqual((results[0].title, results[0].identifiers["brcd"]), ("검증 도서", "12345"))
                        remote.assert_not_called()

    def test_remote_search_success_zero_and_failure_documents(self):
        for code, connector, good, zero in (("seongbuk", KyoboNewConnector(), KYOBO_RESULT, KYOBO_ZERO), ("yeongdeungpo", Yes24Connector(), YES24_RESULT, YES24_ZERO)):
            target = "live_search.connectors.kyobo" if code == "seongbuk" else "live_search.connectors.yes24"
            for fixture, length in ((good, 1), (zero, 0)):
                with patch(target + ".fetch_page", return_value=response(fixture)):
                    self.assertEqual(len(connector.search_library(code, LIBRARIES[code], "검증", "title", 10, 4.5)), length)
            for fixture in ("<html><body>로그인이 필요합니다.</body></html>", "<html><body>Access denied</body></html>", good.replace("</html>", ""), zero.replace("0</em>", "5</em>") if code != "seongbuk" else "<html><body>no results</body></html>"):
                with patch(target + ".fetch_page", return_value=response(fixture)):
                    with self.assertRaises(relay.RelayError):
                        connector.search_library(code, LIBRARIES[code], "검증", "title", 10, 4.5)
        with patch("live_search.connectors.kyobo.fetch_page", return_value=response(KYOBO_ZERO)) as fetch:
            KyoboNewConnector().search_library("seongbuk", LIBRARIES["seongbuk"], "검증", "title_author", 10, 4.5)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(fetch.call_args_list[0].args[-1], fetch.call_args_list[1].args[-1])

    def test_yes24_status_matches_requested_book_and_explicit_counts(self):
        from adapters.status_parsers import parse_yes24_status
        wrong = '<div class="bx"><a href="/ebook/detail?goods_id=99999">다른 책</a>' + YES24_STAT.replace('3</strong>', '9</strong>') + '</div>'
        multiple = YES24_STATUS_LIST.replace('<div class="ebook-list">', '<div class="ebook-list">' + wrong)
        html = relay.yes24_status_html(response(multiple), "yes24_list", "12345")
        self.assertEqual(parse_yes24_status(html, "12345"), {"owned": 3, "loaned": 1, "reserved": 2})
        for fixture, operation, goods_id in (
            (multiple, "yes24_list", "1234"),  # substring is not an ID match
            (multiple, "yes24_list", "88888"),  # missing real book
            (YES24_STATUS.replace("12345", "99999"), "yes24_detail", "12345"),
            (YES24_STATUS.replace(YES24_STAT, '<div class="stat"></div>'), "yes24_detail", "12345"),
            (YES24_STATUS.replace('예약<strong>2</strong>', '예약 대기 2'), "yes24_detail", "12345"),
            (YES24_STATUS.replace('보유<strong>3</strong>', '보유<strong> 3 </strong>'), "yes24_detail", "12345"),
            (YES24_STATUS.replace('보유<strong>3</strong>', '누적대출<strong>3</strong>'), "yes24_detail", "12345"),
            ('<html><body>로그인' + YES24_STAT + '</body></html>', "yes24_detail", "12345"),
        ):
            with self.assertRaises(relay.RelayError):
                relay.yes24_status_html(response(fixture), operation, goods_id)
        zero = YES24_STATUS.replace('3</strong>', '0</strong>').replace('1</strong>', '0</strong>').replace('2</strong>', '0</strong>')
        self.assertEqual(parse_yes24_status(relay.yes24_status_html(response(zero), "yes24_detail", "12345"), "12345"),
                         {"owned": 0, "loaned": 0, "reserved": 0})
        status_api_routes.STATUS_CACHE.clear()
        app = Flask("missing-status-regression")
        app.register_blueprint(status_api_routes.status_api_bp)
        with patch.object(status_api_routes, "fetch_page", return_value=response(multiple)):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(app.test_client().get("/api/yes24_status?library_code=yeongdeungpo&goods_id=88888").status_code, 502)
        status_api_routes.STATUS_CACHE.clear()


    def test_status_cache_and_shared_fallback_deadline(self):
        app = Flask("relay-status-tests")
        app.register_blueprint(status_api_routes.status_api_bp)
        client = app.test_client()
        status_api_routes.STATUS_CACHE.clear()
        with patch.object(status_api_routes, "fetch_page", return_value=response(KYOBO_STATUS)) as fetch:
            url = "/api/kyobo_status?library_code=seongbuk&brcd=12345&ctts_dvsn_code=001&ctgr_id=1101"
            self.assertEqual(client.get(url).json["status"], {"loaned": 1, "total": 3, "reserved": 2})
            self.assertEqual(client.get(url).status_code, 200)
            self.assertEqual(fetch.call_count, 1)
        status_api_routes.STATUS_CACHE.clear()
        # Title search first; the relayed detail page only when the search cannot name the book.
        with patch.object(status_api_routes, "fetch_page", side_effect=[response("<html></html>"), response(YES24_STATUS)]) as fetch, contextlib.redirect_stdout(io.StringIO()):
            value = client.get("/api/yes24_status?library_code=yeongdeungpo&goods_id=12345&title=" + quote("검증 도서 - 부제"))
            self.assertEqual(value.status_code, 200)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual([call.args[1:3] for call in fetch.call_args_list],
                             [("yes24_search", {"query": "검증 도서", "field": "title"}), ("yes24_detail", {"goods_id": "12345"})])
            self.assertLessEqual(fetch.call_args_list[0].args[-1], fetch.call_args_list[1].args[-1])
        status_api_routes.STATUS_CACHE.clear()
        for code in ("yeongdeungpo", "gangseo", "songpa_owned"):
            status_api_routes.STATUS_CACHE.clear()
            with patch.dict(os.environ, {"LIBRARY_RELAY_CODES": f"seongbuk,{code}"}), \
                    patch.object(status_api_routes, "fetch_page", return_value=response(YES24_STATUS_LIST)) as fetch, contextlib.redirect_stdout(io.StringIO()):
                value = client.get(f"/api/yes24_status?library_code={code}&goods_id=12345&title=" + quote("검증 도서"))
                self.assertEqual(value.json["status"], {"owned": 3, "loaned": 1, "reserved": 2})
                self.assertEqual(fetch.call_count, 1)
            url, _ = relay.page_recipe(payload(code, "yes24_search", {"query": "검증 도서", "field": "title"}))
            self.assertIn("/search/?srch_order=title&src_key=", url)
        status_api_routes.STATUS_CACHE.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), patch.object(status_api_routes, "fetch_page", side_effect=requests.RequestException("CANARY-QUERY-SECRET")):
            for _ in range(2):
                value = client.get("/api/yes24_status?library_code=yeongdeungpo&goods_id=12345")
                self.assertEqual(value.status_code, 502)
        self.assertNotIn("CANARY", out.getvalue())
        status_api_routes.STATUS_CACHE.clear()

    def test_seongdong_kyobo_and_yes24_later_pages(self):
        url, _ = relay.page_recipe(payload("seongdong", "kyobo_search"))
        self.assertTrue(url.startswith("https://ebook.sdlib.or.kr:444/elibrary-front/search/searchList.ink?"))
        with self.assertRaises(relay.RelayError):
            relay.page_recipe(payload("seongdong", "yes24_search", {"query": "검증", "field": "title"}))
        url, _ = relay.page_recipe(payload("gangseo", "yes24_search", {"query": "검증", "field": "total", "page": 2}))
        self.assertIn("&page_num=2", url)
        for page in (1, 4, "2", True):
            with self.assertRaises(relay.RelayError):
                relay.page_recipe(payload("gangseo", "yes24_search", {"query": "검증", "field": "total", "page": page}))
        from live_search.connectors import yes24
        self.assertEqual(yes24.extra_pages(17, 10), [2])
        self.assertEqual(yes24.extra_pages(95, 10), [2, 3])
        self.assertEqual(yes24.extra_pages(10, 10), [])
        self.assertEqual(yes24.extra_pages(None, 10), [])
        # Live search asks each library for 10: a full first page must still read page 2.
        def page_html(page, titles, total=17):
            books = "".join(f'<div class="bx"><p class="tit"><a href="/ebook/detail/?goods_id={page}{i}">{t}</a></p></div>'
                            for i, t in enumerate(titles))
            return f'<html><body><div class="total"><em>{total}</em></div><div class="ebook-list">{books}</div></body></html>'
        pages = {"1": page_html(1, [f"책{i}" for i in range(10)]), "2": page_html(2, ["아몬드"] + [f"다른{i}" for i in range(6)])}
        requested = []
        class FakeSession:
            def get(self, url, **_):
                page = (re.search(r"page_num=([0-9]+)", url) or [None, "1"])[1]
                requested.append(page)
                result = MagicMock(text=pages[page], status_code=200)
                result.raise_for_status = lambda: None
                return result
        with patch.object(yes24, "make_session", FakeSession), patch.dict(os.environ, {"LIBRARY_RELAY_ENABLED": "0"}):
            found = yes24.Yes24Connector().search_library("gangseo", {"homepage_url": "https://ebook.gangseo.seoul.kr/"},
                                                          "아몬드", "title_author", 10, 4.5)
        self.assertEqual(sorted(requested), ["1", "2"])
        self.assertIn("아몬드", [book.title for book in found])
        self.assertEqual(len(found), 17)
        from config import live_config
        self.assertEqual(live_config("seongdong")["platform"], "Kyobo_New")
        self.assertEqual(status_api_routes.build_kyobo_detail_url("seongdong", {"brcd": "1"}),
                         "https://ebook.sdlib.or.kr:444/elibrary-front/content/contentView.ink?brcd=1")


class Yes24TimeAndSlotTests(unittest.TestCase):
    """종로: page 1 is kept when later pages run out of time, and at most 2 requests go at once."""

    @staticmethod
    def page_html(page, count, total):
        books = "".join(f'<div class="bx"><p class="tit"><a href="/ebook/detail/?goods_id={page}{i:02d}">책{page}-{i}</a></p></div>'
                        for i in range(count))
        return f'<html><body><div class="total"><em>{total}</em></div><div class="ebook-list">{books}</div></body></html>'

    def fake_session(self, delays, fail=(), log=None):
        test = self

        class FakeSession:
            def get(self, url, timeout=None, **_):
                page = (re.search(r"page_num=([0-9]+)", url) or [None, "1"])[1]
                if log is not None:
                    log.append((page, timeout))
                time.sleep(min(delays.get(page, 0), 3))
                if page in fail:
                    raise requests.ConnectionError("page failed")
                result = MagicMock(text=test.page_html(page, 10 if page != "3" else 5, 25), status_code=200)
                result.raise_for_status = lambda: None
                return result
        return FakeSession

    def search(self, session, timeout=1.5):
        from live_search.connectors import yes24
        from config import live_config
        with patch.object(yes24, "make_session", session), patch.dict(os.environ, {"LIBRARY_RELAY_ENABLED": "0"}):
            started = time.monotonic()
            found = yes24.Yes24Connector().search_library("jongno", live_config("jongno"), "역사", "title_author", 10,
                                                          timeout)
            return found, time.monotonic() - started

    def test_late_pages_keep_page_one_and_say_the_list_is_incomplete(self):
        found, took = self.search(self.fake_session({"2": 3, "3": 3}))
        self.assertLess(took, 1.7, "never waits for a page past the library's time")
        self.assertEqual(len(found), 10)
        self.assertTrue(getattr(found, "incomplete", False))

    def test_failed_page_and_no_time_left_are_incomplete_too(self):
        found, _ = self.search(self.fake_session({}, fail={"3"}))
        self.assertEqual(len(found), 20)
        self.assertTrue(getattr(found, "incomplete", False))
        found, _ = self.search(self.fake_session({"1": 0.7}), timeout=1.5)  # 0.8s left < 1s for more pages
        self.assertEqual(len(found), 10)
        self.assertTrue(getattr(found, "incomplete", False))

    def test_all_pages_in_time_is_a_complete_list(self):
        found, _ = self.search(self.fake_session({}))
        self.assertEqual(len(found), 25)
        self.assertFalse(getattr(found, "incomplete", False))

    def test_search_answer_marks_incomplete_library_without_calling_it_failed(self):
        from live_search import service
        from live_search.models import IncompleteResults, LiveSearchResult
        book = LiveSearchResult(title="역사", library_code="jongno", library_name="종로", platform="YES24")
        with patch.object(service.Yes24Connector, "search_library", return_value=IncompleteResults([book])), \
                patch.object(service, "_CACHE", service.TTLMemoryCache(600)):
            payload = service.live_search("역사", "title_author", libraries_raw="jongno")
        meta = payload["meta"]
        self.assertTrue(meta["partial"])
        self.assertEqual(meta["incomplete_libraries"], ["jongno"])
        self.assertEqual(meta["failed_libraries"], [])
        self.assertEqual(meta["successful_libraries"], 1)
        item = payload["items"][0]
        self.assertTrue(item["counts_partial"])
        self.assertIn("deadline", item["counts_partial_reasons"])
        self.assertNotIn("upstream_failure", item["counts_partial_reasons"])
        # Never kept as a complete answer: at most the short partial-answer time.
        for expiry, _ in service._CACHE._items.values():
            self.assertLessEqual(expiry - time.time(), service.LIVE_SEARCH_PARTIAL_TTL_SEC + 1)

    def test_partial_list_with_a_known_gap_is_kept_15_seconds_and_retry_gets_the_full_list(self):
        """QA 12-23: 종로 late pages + 송파 known gap was stored up to the breaker cooldown (about 5 min)."""
        from live_search import service
        from live_search.models import IncompleteResults, LiveSearchResult

        def book(code, title):
            return LiveSearchResult(title=title, library_code=code, library_name=code, platform="YES24")
        jongno_slow = [True]

        def search_library(self_, code, cfg, query, field, limit, timeout):
            if code == "songpa_owned":
                raise AssertionError("a skipped library is never asked")
            if code == "jongno" and jongno_slow[0]:
                return IncompleteResults([book("jongno", "역사 1")])
            return [book(code, "역사 1"), book(code, "역사 2")]

        clock = [1000.0]
        now = time.time
        for stream in (False, True):
            jongno_slow[0] = True
            service._BREAKER.clear()
            for _ in range(service.LIVE_SEARCH_BREAKER_THRESHOLD):
                service._breaker_record("songpa_owned", False, time.monotonic())
            cache = service.TTLMemoryCache(600)
            stored = []
            real_set = cache.set
            cache.set = lambda k, v, ttl_seconds=None: (stored.append(ttl_seconds), real_set(k, v, ttl_seconds=ttl_seconds))
            early = []
            kwargs = {"on_early": early.append} if stream else {}
            with patch.object(service.Yes24Connector, "search_library", search_library), \
                    patch.object(service, "_CACHE", cache), \
                    patch.object(service, "_result_matches_query", return_value=True), \
                    patch.object(service, "_breaker_warming_up", return_value=False), \
                    patch.object(service.time, "time", lambda: now() + clock[0] - 1000.0):
                first = service.live_search("역사", "title_author", libraries_raw="jongno,songpa_owned", **kwargs)
                meta = first["meta"]
                self.assertEqual(meta["incomplete_libraries"], ["jongno"])
                self.assertEqual(meta["unavailable_libraries"], ["songpa_owned"])
                self.assertEqual(stored, [service.LIVE_SEARCH_PARTIAL_TTL_SEC], f"stream={stream}: 15 seconds only")
                # 20 seconds later 종로 answers in full: the next search (or 다시 검색) asks again.
                jongno_slow[0] = False
                clock[0] += 20
                again = service.live_search("역사", "title_author", libraries_raw="jongno,songpa_owned", **kwargs)
                self.assertFalse(again["meta"]["cache_hit"], f"stream={stream}")
                self.assertEqual(again["meta"]["incomplete_libraries"], [])
                self.assertEqual(again["total"], 2)
                # The complete answer with only the known gap keeps its longer time, as before.
                self.assertGreater(stored[-1], service.LIVE_SEARCH_PARTIAL_TTL_SEC)
        service._BREAKER.clear()

    def test_at_most_two_requests_at_once_and_waiting_stays_inside_the_time(self):
        from live_search import host_gate, service
        from config import live_config
        cfg = live_config("jongno")
        self.assertEqual(cfg["live_max_concurrent"], 2)
        running, peak, lock = [0], [0], threading.Lock()

        def work(deadline_in, hold):
            try:
                with host_gate.slot("jongno", cfg, time.monotonic() + deadline_in) as left:
                    with lock:
                        running[0] += 1
                        peak[0] = max(peak[0], running[0])
                    time.sleep(hold)
                    with lock:
                        running[0] -= 1
                    return round(left, 2)
            except host_gate.SlotWaitTimeout:
                return "gave up"

        with ThreadPoolExecutor(6) as pool:
            done = list(pool.map(lambda _: work(2.0, 0.3), range(6)))
        self.assertEqual(peak[0], 2)
        self.assertNotIn("gave up", done)
        self.assertLess(min(done), 1.5, "time spent waiting is taken from the request's own time")

        with ThreadPoolExecutor(3) as pool:
            holders = [pool.submit(work, 2.0, 0.8) for _ in range(2)]
            time.sleep(0.05)
            started = time.monotonic()
            late = pool.submit(work, 0.3, 0.1).result()
            self.assertEqual(late, "gave up")
            self.assertLess(time.monotonic() - started, 0.5, "a full queue never holds the search past its time")
            [holder.result() for holder in holders]
        exc = host_gate.SlotWaitTimeout("x")
        self.assertEqual(service._public_error(exc), "timeout")
        self.assertFalse(service._library_wide_failure(exc), "our own queue must not mark the library as down")
        # Libraries without a limit are untouched and keep their own timeout.
        with host_gate.slot("gangseo", live_config("gangseo"), time.monotonic() + 1) as left:
            self.assertIsNone(left)

    def test_one_search_with_three_pages_stays_within_two_requests(self):
        log = []
        from live_search import host_gate
        real_slot, active, peak, lock = host_gate.slot, [0], [0], threading.Lock()
        from contextlib import contextmanager

        @contextmanager
        def counting(code, cfg, deadline):
            with real_slot(code, cfg, deadline) as left:
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                try:
                    yield left
                finally:
                    with lock:
                        active[0] -= 1
        from live_search.connectors import yes24
        with patch.object(yes24, "slot", counting):
            found, _ = self.search(self.fake_session({"1": 0.1, "2": 0.2, "3": 0.2}, log=log), timeout=4.5)
        self.assertEqual(len(found), 25)
        self.assertLessEqual(peak[0], 2)
        self.assertTrue(all(timeout <= 4.5 for _page, timeout in log))


SEOUL_FIXTURE = json.loads((ROOT / "scripts" / "fixtures" / "seoul_little_prince.json").read_text(encoding="utf-8"))
SEOUL_RANKING = json.loads((ROOT / "scripts" / "fixtures" / "seoul_ranking_cases.json").read_text(encoding="utf-8"))


class SeoulPartialTests(unittest.TestCase):
    """서울도서관 asks 22 categories. One late or failed category is left out, not the library
    (QA 12-23: one failed category of 22 used to drop every book Seoul had sent)."""

    def setUp(self):
        from live_search import host_gate, service
        from live_search.connectors import public_api
        self.service, self.public_api, self.host_gate = service, public_api, host_gate
        public_api.SeoulLibraryConnector._categories = None
        public_api.SeoulLibraryConnector._start_with = None
        service._BREAKER.clear()
        self.failing, self.delay, self.slow, self.no_connection = set(), 0.0, {}, {}
        self.list_not_opened = 0
        self.running, self.peak, self.sent, self.lock = 0, 0, [], threading.Lock()
        # Every Seoul request goes to the fake; a request that slipped past it would reach a
        # closed local port, never the real site.
        self.patches = [patch.object(public_api, "get_with_connect_retry", self.fake),
                        patch.object(public_api, "get_once", self.fake),
                        patch.object(public_api, "SEOUL_ORIGIN", "https://127.0.0.1:9")]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.public_api.SeoulLibraryConnector._categories = None
        self.public_api.SeoulLibraryConnector._start_with = None
        self.service._BREAKER.clear()

    def fake(self, session, url, params=None, read_timeout=None, **kwargs):
        if "category/main" in url:
            if self.list_not_opened > 0:
                from live_search.connectors import common
                self.list_not_opened -= 1
                common._sending.opening = True  # the TLS set-up hung: nothing was sent
                raise requests.ReadTimeout("set-up hung")
            body = {"ContentDataList": [{"categoryNo": c} for c in SEOUL_FIXTURE["categories"]]}
            return MagicMock(json=lambda: body, raise_for_status=lambda: None, status_code=200)
        category = params["majorCategory"]
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.sent.append(category)
        try:
            if self.no_connection.get(category, 0) > 0:
                self.no_connection[category] -= 1
                raise requests.ConnectTimeout("new connection not answered")
            delay = self.slow.get(category, self.delay)
            if delay > read_timeout:
                time.sleep(read_timeout)
                raise requests.ReadTimeout("late")
            time.sleep(delay)
            if category in self.failing:
                raise requests.ConnectionError("dropped")
            body = {"ContentDataList": SEOUL_FIXTURE["items"].get(category, [])}
            return MagicMock(json=lambda: body, raise_for_status=lambda: None, status_code=200)
        finally:
            with self.lock:
                self.running -= 1

    def search(self, query="어린 왕자", timeout=6.5):
        return self.public_api.SeoulLibraryConnector().search_library(
            "seoul", LIBRARIES["seoul"], query, "title_author", 10, timeout)

    def answer(self, query="어린 왕자"):
        cache = self.service.TTLMemoryCache(600)
        stored = []
        real_set = cache.set
        cache.set = lambda k, v, ttl_seconds=None: (stored.append(ttl_seconds), real_set(k, v, ttl_seconds=ttl_seconds))
        with patch.object(self.service, "_CACHE", cache), contextlib.redirect_stdout(io.StringIO()):
            payload = self.service.live_search(query, "title_author", libraries_raw="seoul")
        return payload, stored

    def test_one_or_five_or_twenty_one_failed_categories_keep_the_other_books(self):
        categories = SEOUL_FIXTURE["categories"]
        for failed in (["016"], categories[:4] + ["016"], [c for c in categories if c != "013"]):
            self.failing = set(failed)
            self.service._BREAKER.clear()
            payload, stored = self.answer()
            meta = payload["meta"]
            self.assertEqual(meta["failed_libraries"], [], failed)
            self.assertEqual(meta["incomplete_libraries"], ["seoul"])
            self.assertEqual(meta["incomplete_library_names"], ["서울도서관"])
            self.assertTrue(payload["items"], "books from the categories that answered are shown")
            self.assertEqual(stored, [self.service.LIVE_SEARCH_PARTIAL_TTL_SEC], "kept 15 seconds only")
            # A few failed categories never count toward the 5-minute block.
            self.assertFalse(self.service._breaker_skip("seoul"))
            self.assertEqual(self.service._BREAKER.get("seoul", {}).get("failures", 0), 0)

    def test_a_connection_that_cannot_open_hands_its_category_to_the_others(self):
        self.no_connection = {"016": 1, "013": 2}  # 016 fails once, 013 twice, then both get through
        found = self.search()
        self.assertFalse(getattr(found, "incomplete", False))
        self.assertEqual(self.sent.count("016"), 2)
        self.assertEqual(self.sent.count("013"), 3)
        self.assertTrue(any(result.title == "어린 왕자" for result in found))

    def test_no_more_new_connections_after_one_fails(self):
        self.delay = 0.05
        self.no_connection = {SEOUL_FIXTURE["categories"][0]: 1}
        self.search()
        self.assertLessEqual(self.peak, self.public_api.SEOUL_FIRST_CONNECTIONS)

    def test_a_category_that_never_gets_through_is_left_out_with_its_reason(self):
        from live_search import service
        self.no_connection = {"016": 99}
        found = self.search()
        self.assertTrue(getattr(found, "incomplete", False))
        self.assertEqual(found.missing, {"connect_timeout": 1})
        self.assertEqual(self.sent.count("016"), self.public_api.SEOUL_TRIES_PER_CATEGORY)
        logged = io.StringIO()
        with patch.object(service, "_CACHE", service.TTLMemoryCache(600)), contextlib.redirect_stdout(logged):
            service.live_search("어린 왕자", "title_author", libraries_raw="seoul")
        lines = [line for line in logged.getvalue().splitlines() if "[live_search partial]" in line]
        # 12-27: the line also says whether the search began on new connections and how many failed to open.
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^\[live_search partial\] library=seoul missing=1 reasons=connect_timeout:1 "
                                   r"after_rest=[01] first=\d+ most=\d+ failed_opens=[1-9]\d*$")
        self.assertNotIn("어린", logged.getvalue())
        self.assertNotIn("seoul.go.kr", logged.getvalue())

    def test_category_list_is_asked_again_when_its_connection_was_never_set_up(self):
        self.list_not_opened = 2
        found = self.search()
        self.assertFalse(getattr(found, "incomplete", False))
        self.list_not_opened = 3
        self.public_api.SeoulLibraryConnector._categories = None
        with self.assertRaises(requests.Timeout):
            self.search()

    def test_after_a_rest_the_first_search_starts_with_four_again(self):
        from live_search.connectors import common
        connector = self.public_api.SeoulLibraryConnector
        self.search()
        self.assertEqual(connector._start_with, 8)
        for seconds, first in ((59, 8), (61, 4)):
            self.search()  # the time of this search is the one the rest is counted from
            seen = []
            real = self.public_api._send_categories
            def spy(*args, **kwargs):
                seen.append(kwargs.get("first"))
                return real(*args, **kwargs)
            shifted = [lambda c=clock: c() + seconds for clock in common._REST_CLOCKS]
            with patch.object(common, "_REST_CLOCKS", shifted), patch.object(self.public_api, "_send_categories", spy):
                self.public_api.SeoulLibraryConnector._categories = None
                self.search()
            self.assertEqual(seen[0] or self.public_api.SEOUL_FIRST_CONNECTIONS, first, seconds)

    def test_the_next_search_starts_with_the_connections_that_worked(self):
        self.delay = 0.05
        self.search()
        self.assertEqual(self.public_api.SeoulLibraryConnector._start_with, 8)
        self.peak, self.sent = 0, []
        self.search()
        self.assertEqual(self.peak, 8)
        # A connection that could not be opened: the next search starts with fewer.
        self.public_api.SeoulLibraryConnector._start_with = None
        self.no_connection = {SEOUL_FIXTURE["categories"][0]: 1}
        self.search()
        self.assertEqual(self.public_api.SeoulLibraryConnector._start_with, self.public_api.SEOUL_FIRST_CONNECTIONS)

    def test_all_late_is_slow_not_failed(self):
        self.slow = {c: 30 for c in SEOUL_FIXTURE["categories"]}
        with self.assertRaises(requests.Timeout):
            self.search(timeout=0.5)

    def test_all_twenty_two_failed_is_a_failure(self):
        self.failing = set(SEOUL_FIXTURE["categories"])
        with self.assertRaises(requests.ConnectionError):
            self.search()
        payload, _ = self.answer()
        self.assertEqual(payload["meta"]["failed_libraries"], ["seoul"])

    def test_a_late_category_does_not_hold_the_rest_past_the_time(self):
        self.slow = {"001": 30}
        started = time.monotonic()
        found = self.search(timeout=1.5)
        took = time.monotonic() - started
        self.assertLess(took, 2.0)
        self.assertTrue(getattr(found, "incomplete", False))
        self.assertTrue(any(result.title == "어린 왕자" for result in found))

    def test_slow_answers_in_three_rounds_still_complete(self):
        # 2s each: 22 categories at 8 at a time finish in about 6s, inside Seoul's 6.5s.
        # Eight from the start once a search has seen eight work (they are kept open).
        self.public_api.SeoulLibraryConnector._start_with = 8
        self.delay = 0.6
        found = self.search(timeout=2.0)
        self.assertFalse(getattr(found, "incomplete", False))
        self.assertEqual(len(set(self.sent)), 22)
        self.assertLessEqual(self.peak, 8)

    def test_first_search_starts_with_four_and_still_completes_when_slow(self):
        # 2s each from a cold start: 4, then 8, 8, 2 at once is four rounds (about 8s) in Seoul's
        # 6.5s, so a cold, slow search can come back partial; at 0.6s each it is about 2.4s.
        self.assertEqual(self.public_api.SEOUL_FIRST_CONNECTIONS, 4)
        self.delay = 0.6
        found = self.search(timeout=6.5)
        self.assertFalse(getattr(found, "incomplete", False))
        self.assertLessEqual(self.peak, 8)

    def test_nothing_is_sent_after_the_time_is_up(self):
        self.public_api.SeoulLibraryConnector._start_with = 8
        self.delay = 0.4
        self.search(timeout=0.6)  # two rounds of eight start; the third would have no time left
        sent = len(self.sent)
        time.sleep(0.8)
        self.assertEqual(sent, 16)
        self.assertEqual(len(self.sent), 16, "nothing goes out after the search gave up")

    def test_whole_server_cap_across_searches(self):
        self.delay = 0.2
        cfg = dict(LIBRARIES["seoul"], live_max_concurrent=10)
        with ThreadPoolExecutor(3) as pool:
            found = list(pool.map(lambda q: self.public_api.SeoulLibraryConnector().search_library(
                "seoul", cfg, q, "title_author", 10, 6.5), ["어린 왕자", "어린왕자", "왕자"]))
        self.assertLessEqual(self.peak, 10)
        self.assertEqual(len(self.sent), 66)
        self.assertTrue(all(not getattr(f, "incomplete", False) for f in found))
        self.assertEqual(LIBRARIES["seoul"]["live_max_concurrent"], 24)

    def test_title_matches_first_and_the_same_order_every_time(self):
        orders = []
        for _ in range(3):
            self.delay = 0.0
            found = self.search()
            orders.append([result.title for result in found])
        self.assertEqual(orders[0], orders[1])
        self.assertEqual(orders[0], orders[2])
        # Every book received is kept (18 here, at most twenty), so each card counts 서울도서관.
        received = {item["contentsKey"] for items in SEOUL_FIXTURE["items"].values() for item in items}
        titles = orders[0]
        self.assertEqual(len(titles), len(received))
        # The same title first (a series label in brackets aside), in category order.
        self.assertEqual(titles[:4], ["어린 왕자", "(명작 도서관 32) 어린 왕자", "어린 왕자", "어린왕자"])
        # Cut by category order, the ten held two of these and lost the literature ones (QA 12-23).
        literature = {item["title"] for item in SEOUL_FIXTURE["items"]["016"]}
        self.assertGreaterEqual(sum(title in literature for title in titles[:10]), 5)
        self.assertNotIn("처음 양모인형 : 니들 펠트로 ‘빨강 머리 앤’, ‘어린 왕자’ 등 동화 속 주인공 만들기", titles[:10])
        self.assertTrue(all("왕자" in title for title in titles))


    def ranked(self, query, field="title_author", answers=None):
        answers = answers or SEOUL_RANKING["cases"][query]
        with patch.dict(SEOUL_FIXTURE["items"], answers, clear=True):
            found = self.public_api.SeoulLibraryConnector().search_library(
                "seoul", LIBRARIES["seoul"], query, field, 10, 6.5)
        return [(book.title, book.author) for book in found]

    def shown(self, query, field):
        from live_search import service
        return [title for title, author in self.ranked(query, field)
                if service._result_matches_query(query, field, self.public_api.LiveSearchResult(
                    title=title, author=author, library_code="seoul", library_name="x", platform="x"))]

    def test_author_search_keeps_the_authors_books(self):
        own = ["소년이 온다", "채식주의자", "작별하지 않는다"]
        # Ten titles holding '한강' by other writers used to take every place.
        self.assertEqual([t for t, _a in self.ranked("한강")][:3], own)
        self.assertEqual(self.shown("한강", "author"), own)
        # Title only: books by 한강 are not what was asked; titles holding the word stay.
        titles = self.shown("한강", "title")
        self.assertGreaterEqual(len(titles), 10)
        self.assertTrue(all("한강" in t for t in titles))

    def test_history_same_title_first(self):
        titles = [t for t, _a in self.ranked("역사")]
        self.assertEqual(titles[:2], ["역사", "(만화) 역사"])
        self.assertIn("역사란 무엇인가", titles)
        self.assertEqual(self.ranked("역사"), self.ranked("역사"))
        self.assertEqual([t for t, _a in self.ranked("역사", "title")][:2], ["역사", "(만화) 역사"])

    def test_harry_potter_single_books_before_sets(self):
        titles = [t for t, _a in self.ranked("해리 포터")]
        self.assertEqual(len(titles), 13)  # all received: sets are kept, after the single books
        for left_out in ("[세트] 해리 포터 1-7", "해리 포터 (전7권)", "해리 포터 마법 백과"):
            self.assertNotIn(left_out, titles[:10])
            self.assertIn(left_out, titles)
        for volume in ("해리 포터와 아즈카반의 죄수 1", "해리 포터와 불사조 기사단 1", "해리 포터와 저주받은 아이"):
            self.assertIn(volume, titles)
        self.assertEqual([t for t, _a in self.ranked("해리 포터", "title")], titles)

    def test_author_field_for_a_title_word_finds_no_wrong_books(self):
        # '어린 왕자' as an author: nobody is called that, and no title-only match goes first.
        ranked = self.ranked("어린 왕자", "author", SEOUL_FIXTURE["items"])
        self.assertEqual(len(ranked), 18)
        self.assertEqual(self.shown_from(ranked, "어린 왕자", "author"), [])

    def shown_from(self, ranked, query, field):
        from live_search import service
        return [title for title, author in ranked if service._result_matches_query(query, field, self.public_api.LiveSearchResult(
            title=title, author=author, library_code="seoul", library_name="x", platform="x"))]


class TitleAndAuthorTogetherTests(unittest.TestCase):
    """12-23: the title and author answers are both kept; the closest matches come first."""

    def run_both(self, query, title_books, author_books, wait=None):
        from live_search.connectors import common
        from live_search.models import LiveSearchResult

        def book(pair):
            return LiveSearchResult(title=pair[0], author=pair[1], library_code="mapo", library_name="마포", platform="x")
        answers = {"title": [book(b) for b in title_books], "author": [book(b) for b in author_books]}

        def fetch(ask):
            if ask == "author" and wait:
                time.sleep(wait)
            return answers[ask]
        found = common.title_and_author(["title", "author"], fetch, key=lambda b: f"{b.title}|{b.author}", limit=10,
                                        query=query, finish_by=time.monotonic() + 4.5)
        return [f"{b.title}/{b.author}" for b in found], getattr(found, "incomplete", False)

    def test_a_late_request_is_named_by_where_it_stopped(self):
        """12-27: 동작 answers late now and then on the server; the log says whether the late
        request was still opening a new connection or waiting on an open one."""
        from live_search.connectors import common
        from live_search.models import LiveSearchResult
        book = LiveSearchResult(title="소년이 온다", author="한강", library_code="mapo", library_name="마포", platform="x")

        def run(stage, title_too=False):
            def fetch(ask):
                if ask == "author" or title_too:
                    common._note_stage(**stage)
                    time.sleep(0.4)
                return [book]
            with patch.object(common, "AUTHOR_WAIT_SEC", 0.05):
                try:
                    return common.title_and_author(["title", "author"], fetch, key=lambda b: b.title, limit=10,
                                                   query="한강", finish_by=time.monotonic() + (0.1 if title_too else 2))
                except requests.Timeout as exc:
                    return exc
        self.assertEqual(run({"at": "opening"}).log_note, "stalled=author:opening")
        self.assertEqual(run({"at": "sent", "reused": True}).log_note, "stalled=author:sent_reused")
        self.assertEqual(run({"at": "sent", "reused": False}).log_note, "stalled=author:sent_new")
        failed = run({"at": "opening"}, title_too=True)
        self.assertIsInstance(failed, requests.Timeout)
        self.assertEqual(failed.log_note, "stalled=title:opening,author:opening")

    def test_the_author_comes_before_titles_holding_the_name(self):
        found, partial = self.run_both("한강", [("한강의 기적", "다른 저자"), ("소년이 온다", "한강")],
                                       [("채식주의자", "한강"), ("소년이 온다", "한강")])
        self.assertEqual(found, ["소년이 온다/한강", "채식주의자/한강", "한강의 기적/다른 저자"])
        self.assertFalse(partial)

    def test_an_exact_title_stays_first_and_an_author_sharing_the_word_comes_after(self):
        found, _ = self.run_both("데미안", [("데미안 읽기 가이드", "이해설"), ("데미안", "헤르만 헤세")],
                                 [("현대 미술 이야기", "데미안 허스트")])
        self.assertEqual(found[0], "데미안/헤르만 헤세")
        self.assertEqual(found[-1], "현대 미술 이야기/데미안 허스트")

    def test_the_same_order_every_time(self):
        runs = {tuple(self.run_both("역사", [("역사 탐험 2권", "시리즈"), ("역사의 쓸모", "최태성"), ("역사 탐험 1권", "시리즈")],
                                    [("세계사 개론", "역사학회")])[0]) for _ in range(5)}
        self.assertEqual(len(runs), 1)

    def test_a_book_holding_the_search_only_inside_an_author_name_goes_last(self):
        found, _ = self.run_both("토지", [("토지 1", "박경리"), ("토지 이용 계획", "국토연구원")],
                                 [("2024 주택시장 동향", "한국토지주택공사"), ("토지 2", "박경리")])
        self.assertEqual(found[-1], "2024 주택시장 동향/한국토지주택공사")  # kept, but last
        found, _ = self.run_both("하루키", [("하루키 잡문집 해설", "이평론")],
                                 [("해변의 카프카", "무라카미 하루키 지음"), ("노르웨이의 숲", "무라카미 하루키 (지은이)")])
        self.assertEqual(found[1:], ["해변의 카프카/무라카미 하루키 지음", "노르웨이의 숲/무라카미 하루키 (지은이)"])
        # With no title books the author answer is kept whole, as before.
        found, _ = self.run_both("토지", [], [("2024 주택시장 동향", "한국토지주택공사")])
        self.assertEqual(found, ["2024 주택시장 동향/한국토지주택공사"])
        from live_search import service
        items = [{"title": "2024 주택시장 동향", "author": "한국토지주택공사", "counts": {"total": 18}},
                 {"title": "토지 이용 계획", "author": "국토연구원", "counts": {"total": 12}},
                 {"title": "총 균 쇠", "author": "렛베일북스 편집부", "counts": {"total": 3}},
                 {"title": "총 균 쇠: 무기·병균·금속은 인류의 운명을 어떻게 바꿨는가", "author": "재레드 다이아몬드",
                  "counts": {"total": 23}}]
        self.assertEqual([i["title"] for i in service._closest_first(items[:2], "토지", "title_author")],
                         ["토지 이용 계획", "2024 주택시장 동향"])
        # The little-held book named exactly '총 균 쇠' (3 of 23) does not go ahead of the well-held one.
        by_holdings = sorted(items[2:], key=lambda i: -i["counts"]["total"])  # as merge_live_results gives them
        self.assertEqual([i["title"] for i in service._closest_first(by_holdings, "총 균 쇠", "title_author")][0],
                         "총 균 쇠: 무기·병균·금속은 인류의 운명을 어떻게 바꿨는가")

    def test_an_exact_title_goes_first_only_when_held_by_at_least_half_as_many(self):
        from live_search import service

        def order(query, books):
            items = [{"title": t, "author": a, "counts": {"total": n}} for t, a, n in books]
            items.sort(key=lambda i: -i["counts"]["total"])  # as merge_live_results gives them
            return [i["title"] for i in service._closest_first(items, query, "title_author")]
        books = [("삼국지 2", "나관중", 32), ("삼국지 1", "나관중", 31), ("삼국지", "만화가", 13), ("삼국지", "요약", 6)]
        self.assertEqual(order("삼국지", books)[:2], ["삼국지 2", "삼국지 1"])  # 13 < 32 / 2: no head start
        books = [("역사 저널리즘", "김민", 27), ("역사", "김역사", 24), ("역사란 무엇인가", "카", 25)]
        self.assertEqual(order("역사", books)[0], "역사")  # 24 >= 27 / 2
        self.assertEqual(order("50", [("500", "b", 32), ("50", "a", 16)])[0], "50")  # exactly half goes first
        # The exact author goes first when their most held book is held by at least half as many.
        self.assertEqual(order("한강", [("한강 2", "조정래", 30), ("소년이 온다", "한강", 31), ("흰", "한강", 3)])[:2],
                         ["소년이 온다", "흰"])
        # A pen name that is the word ('사랑', 3 libraries) gets no head start over 32.
        books = [("사랑의 기술", "에리히 프롬", 32), ("사랑의 생애", "이승우", 28), ("봄날의 시", "사랑", 3)]
        self.assertEqual(order("사랑", books), ["사랑의 기술", "사랑의 생애", "봄날의 시"])
        # With no book whose title matches, the author's books go first.
        self.assertEqual(order("베르베르", [("개미 1", "베르나르 베르베르", 2), ("기타", "x", 9)])[0], "개미 1")

    def test_with_the_same_count_a_title_without_a_bracketed_lead_goes_first(self):
        from live_search import service
        items = [{"title": "(만화) 역사", "author": "만화가", "counts": {"total": 24}},
                 {"title": "역사", "author": "헤로도토스", "counts": {"total": 24}},
                 {"title": "역사 저널리즘", "author": "김민", "counts": {"total": 27}}]
        items.sort(key=lambda i: (-i["counts"]["total"], i["title"]))  # as merge_live_results gives them
        self.assertEqual([i["title"] for i in service._closest_first(items, "역사", "title_author")],
                         ["역사", "(만화) 역사", "역사 저널리즘"])

    def test_the_first_screen_has_the_title_books_of_a_library_still_waiting_for_its_author_answer(self):
        from live_search import service
        from live_search.connectors import common
        from live_search.models import LiveSearchResult

        def book(title, author, code):
            return LiveSearchResult(title=title, author=author, library_code=code, library_name=code, platform="x",
                                    identifiers={"content_id": title})

        class Waiting:  # title books at once, the author answer after 0.6s
            platform = "x"

            def search_library(self, code, cfg, query, field, limit, timeout):
                def fetch(ask):
                    if ask == "author":
                        time.sleep(0.6)
                        return [book("소년이 온다", "한강", code), book("흰", "한강", code)]
                    return [book("소년이 온다", "한강", code), book("한강의 기적", "다른 저자", code)]
                return common.title_and_author(["title", "author"], fetch, key=lambda b: b.title, limit=limit,
                                               query=query, finish_by=time.monotonic() + timeout)

        class Slow:  # another library that answers last, so the early page goes out
            platform = "x"

            def search_library(self, code, *args):
                time.sleep(0.9)
                return [book("소년이 온다", "한강", code)]
        connectors = {"mapo": Waiting(), "gangnam": Waiting(), "yongsan": Slow()}
        pages = []
        with patch.object(service, "LIVE_SEARCH_EARLY_AFTER_SEC", 0.2), \
                patch.object(service, "_connector_for_library", lambda code, cfg: connectors.get(code)), \
                patch.object(service, "_breaker_skip", lambda code: False):
            results, _ = service._search_libraries("한강", "title_author", list(connectors), [],
                                                   on_early=lambda books, pending: pages.append(
                                                       ([(b.library_code, b.title) for b in books], list(pending))))
        first_books, first_pending = pages[0]
        self.assertEqual(sorted(first_pending), ["gangnam", "mapo", "yongsan"])
        # The waiting libraries' title books are on the first screen, each once.
        self.assertEqual(sorted(first_books), sorted([("gangnam", "소년이 온다"), ("gangnam", "한강의 기적"),
                                                      ("mapo", "소년이 온다"), ("mapo", "한강의 기적")]))
        for books, _pending in pages:
            self.assertEqual(len(books), len(set(books)), "a library's book counted twice")
        final = sorted((b.library_code, b.title) for b in results)
        self.assertEqual(final.count(("mapo", "소년이 온다")), 1)
        self.assertIn(("mapo", "흰"), final)

    def test_every_book_received_is_kept_up_to_twenty(self):
        # Cut to ten, books the library holds fell off and their cards counted fewer libraries.
        found, _ = self.run_both("한강", [(f"한강 이야기 {i}", "다른 저자") for i in range(10)],
                                 [(f"작품 {i}", "한강") for i in range(10)])
        self.assertEqual(len(found), 20)
        self.assertEqual(found[:10], [f"작품 {i}/한강" for i in range(10)])
        found, _ = self.run_both("한강", [(f"한강 이야기 {i}", "다른 저자") for i in range(15)],
                                 [(f"작품 {i}", "한강") for i in range(15)])
        self.assertEqual(len(found), 20)

    def test_a_late_author_answer_is_named_in_the_server_log(self):
        from live_search.connectors import common
        from live_search.models import LiveSearchResult
        with patch.object(common, "AUTHOR_WAIT_SEC", 0.05):
            def fetch(ask):
                if ask == "author":
                    time.sleep(0.3)
                    return []
                return [LiveSearchResult(title="한강의 기적", author="x", library_code="mapo", library_name="마포", platform="x")]
            found = common.title_and_author(["title", "author"], fetch, key=lambda b: b.title, limit=10,
                                            query="한강", finish_by=time.monotonic() + 4.5)
        self.assertTrue(found.incomplete)
        self.assertEqual(found.missing, {"author_late": 1})

        def failing(ask):
            if ask == "author":
                raise requests.ConnectTimeout("x")
            return fetch("title")
        found = common.title_and_author(["title", "author"], failing, key=lambda b: b.title, limit=10,
                                        query="한강", finish_by=time.monotonic() + 4.5)
        self.assertEqual(found.missing, {"author_connect_timeout": 1})

    def test_on_the_screen_the_exact_author_and_title_come_before_more_held_books(self):
        from live_search import service
        items = [{"title": "한강 다리 이야기", "author": "다른 저자", "counts": {"total": 18}},
                 {"title": "소년이 온다", "author": "한강", "counts": {"total": 16}},
                 {"title": "한강의 기적", "author": "다른 저자", "counts": {"total": 17}},
                 {"title": "흰", "author": "한강", "counts": {"total": 12}}]
        ordered = [item["title"] for item in service._closest_first(items, "한강", "title_author")]
        self.assertEqual(ordered, ["소년이 온다", "흰", "한강 다리 이야기", "한강의 기적"])
        # Title-only and author-only searches keep the order by holdings.
        self.assertEqual(service._closest_first(items, "한강", "title"), items)

    def test_the_author_answer_is_waited_for_only_a_little(self):
        from live_search.connectors import common
        with patch.object(common, "AUTHOR_WAIT_SEC", 0.1):
            started = time.monotonic()
            found, partial = self.run_both("한강", [("한강의 기적", "다른 저자")], [("흰", "한강")], wait=0.6)
        self.assertLess(time.monotonic() - started, 0.4)
        self.assertEqual(found, ["한강의 기적/다른 저자"])
        self.assertTrue(partial)
        with patch.object(common, "AUTHOR_WAIT_SEC", 1.0):
            found, partial = self.run_both("한강", [("한강의 기적", "다른 저자")], [("흰", "한강")], wait=0.3)
        self.assertEqual(found, ["흰/한강", "한강의 기적/다른 저자"])
        self.assertFalse(partial)


class TitleAuthorPartialTests(unittest.TestCase):
    """Title and author are searched together. One failing keeps the other's books as a
    partial list; only both failing fails the library (12-23, 강남·교보·북큐브·서울교육청)."""

    def setUp(self):
        from live_search.connectors import bookcube, kyobo, legacy
        from live_search.models import LiveSearchResult
        self.Book = LiveSearchResult
        self.failing, self.books, self.delay, self.lock = set(), {"title": 1, "author": 1}, {}, threading.Lock()
        self.cases = [
            ("gangnam", legacy, legacy.GangnamConnector, {"homepage_url": "https://ebook.gangnam.go.kr/"}),
            ("mapo", kyobo, kyobo.KyoboNewConnector, LIBRARIES["mapo"]),
            ("seongdong", bookcube, bookcube.BookcubeConnector, LIBRARIES["seongdong"]),
        ]
        self.patches = [patch.object(module, "make_session", self.session) for _c, module, _k, _cfg in self.cases]
        self.patches += [patch.object(kyobo, "validate_search_document", lambda *a, **k: None),
                         patch.object(bookcube, "_validate_search_document", lambda *a, **k: None)]
        for _code, _module, connector, _cfg in self.cases:
            self.patches.append(patch.object(connector, "_parse_results", self.parse))
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()

    @staticmethod
    def field_of(url, params):
        sent = f"{url} {params}"
        return "author" if ("autr" in sent or "keyoption2=2" in sent or "search=author" in sent) else "title"

    def session(self):
        test = self

        class Session:
            def get(self, url, params=None, **kwargs):
                field = test.field_of(url, params)
                time.sleep(test.delay.get(field, 0))
                if field in test.failing:
                    raise requests.ConnectionError(f"{field} dropped")
                response = MagicMock(status_code=200, headers={"Content-Type": "text/html"})
                response.text = field
                response.content = field.encode()
                response.raise_for_status = lambda: None
                return response
        return Session()

    def parse(self, html, *args, **kwargs):
        field = html if isinstance(html, str) else html.decode()
        # The author answer holds books by the searched name, as a library's author search does.
        return [self.Book(title=f"{field} {n}", author="검증 지음" if field == "author" else "저자",
                          library_code="x", library_name="x", platform="x",
                          identifiers={"content_id": f"{field}{n}", "brcd": f"{field}{n}"})
                for n in range(self.books[field])]

    def run_all(self, field="title_author"):
        return {code: connector().search_library(code, cfg, "검증", field, 10, 3.0)
                for code, _module, connector, cfg in self.cases}

    def test_title_fails_author_books_are_kept_as_partial(self):
        self.failing = {"title"}
        for code, found in self.run_all().items():
            self.assertTrue(getattr(found, "incomplete", False), code)
            self.assertEqual([book.title for book in found], ["author 0"], code)

    def test_author_answer_later_than_the_short_wait_is_partial(self):
        # After title books, the author answer gets AUTHOR_WAIT_SEC more, then the list is partial.
        from live_search.connectors import common
        self.delay = {"author": 1.0}
        with patch.object(common, "AUTHOR_WAIT_SEC", 0.2):
            for code, _module, connector, cfg in self.cases:
                started = time.monotonic()
                found = connector().search_library(code, cfg, "검증", "title_author", 10, 3.0)
                self.assertLess(time.monotonic() - started, 0.5, code)
                self.assertTrue(getattr(found, "incomplete", False), code)
                self.assertEqual([book.title for book in found], ["title 0"], code)

    def test_both_answers_are_kept(self):
        for code, found in self.run_all().items():
            self.assertFalse(getattr(found, "incomplete", False), code)
            self.assertEqual(sorted(book.title for book in found), ["author 0", "title 0"], code)

    def test_author_already_failed_when_title_found_books_is_partial(self):
        # QA 12-23: searching '한강', the author request had failed but the list looked complete.
        self.failing, self.delay = {"author"}, {"title": 0.1}
        for code, _module, connector, cfg in self.cases:
            started = time.monotonic()
            found = connector().search_library(code, cfg, "검증", "title_author", 10, 3.0)
            self.assertLess(time.monotonic() - started, 0.3, code)
            self.assertTrue(getattr(found, "incomplete", False), code)
            self.assertEqual([book.title for book in found], ["title 0"], code)

    def test_title_finds_nothing_and_author_fails_is_partial_not_zero(self):
        self.failing, self.books = {"author"}, {"title": 0, "author": 1}
        for code, found in self.run_all().items():
            self.assertTrue(getattr(found, "incomplete", False), code)
            self.assertEqual(list(found), [], code)

    def test_both_fail_is_a_failure(self):
        self.failing = {"title", "author"}
        for code, _module, connector, cfg in self.cases:
            with self.assertRaises(requests.ConnectionError, msg=code):
                connector().search_library(code, cfg, "검증", "title_author", 10, 3.0)

    def test_title_only_search_that_fails_stays_a_failure(self):
        self.failing = {"title"}
        for code, _module, connector, cfg in self.cases:
            with self.assertRaises(requests.ConnectionError, msg=code):
                connector().search_library(code, cfg, "검증", "title", 10, 3.0)
        self.failing = {"author"}
        for code, _module, connector, cfg in self.cases:
            with self.assertRaises(requests.ConnectionError, msg=code):
                connector().search_library(code, cfg, "검증", "author", 10, 3.0)

    def test_no_extra_waiting(self):
        # Both go out at once: a fast title failure waits only for the author answer.
        self.failing, self.delay = {"title"}, {"title": 0.05, "author": 0.3}
        for code, _module, connector, cfg in self.cases:
            started = time.monotonic()
            connector().search_library(code, cfg, "검증", "title_author", 10, 3.0)
            self.assertLess(time.monotonic() - started, 0.45, code)

    def test_search_answer_marks_partial_keeps_15_seconds_and_no_block(self):
        from live_search import service
        self.failing = {"title"}
        service._BREAKER.clear()
        cache = service.TTLMemoryCache(600)
        stored = []
        real_set = cache.set
        cache.set = lambda k, v, ttl_seconds=None: (stored.append(ttl_seconds), real_set(k, v, ttl_seconds=ttl_seconds))
        with patch.object(service, "_CACHE", cache), patch.object(service, "_result_matches_query", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            payload = service.live_search("검증", "title_author", libraries_raw="gangnam,mapo,seongdong")
        meta = payload["meta"]
        self.assertEqual(sorted(meta["incomplete_libraries"]), ["gangnam", "mapo", "seongdong"])
        self.assertEqual(meta["failed_libraries"], [])
        self.assertEqual(stored, [service.LIVE_SEARCH_PARTIAL_TTL_SEC])
        self.assertEqual(service._BREAKER, {})

    def test_seoul_education_keeps_the_shorter_search_when_the_phrase_fails(self):
        from live_search.connectors import public_api
        book = self.Book(title="채식주의자", library_code="sen_owned", library_name="x", platform="x")

        def owned(self_, code, cfg, words, limit, timeout):
            if words == "채식주의자 한강":
                raise requests.ConnectionError("dropped")
            return [book]
        with patch.object(public_api.SenConnector, "_search_owned", owned):
            found = public_api.SenConnector().search_library("sen_owned", {}, "채식주의자 한강", "title_author", 10, 3.0)
        self.assertTrue(getattr(found, "incomplete", False))
        self.assertEqual(list(found), [book])

        def both_fail(self_, *args):
            raise requests.ConnectionError("dropped")
        with patch.object(public_api.SenConnector, "_search_owned", both_fail), self.assertRaises(requests.ConnectionError):
            public_api.SenConnector().search_library("sen_owned", {}, "채식주의자 한강", "title_author", 10, 3.0)

        def zero_then_shorter_fails(self_, code, cfg, words, limit, timeout):
            if words == "채식주의자 한강":
                return []
            raise requests.ConnectionError("dropped")
        with patch.object(public_api.SenConnector, "_search_owned", zero_then_shorter_fails):
            found = public_api.SenConnector().search_library("sen_owned", {}, "채식주의자 한강", "title_author", 10, 3.0)
        self.assertTrue(getattr(found, "incomplete", False), "zero for the phrase is not sure when the shorter one failed")
        self.assertEqual(list(found), [])

    def test_notice_names_in_settings_order_every_time(self):
        from live_search import service
        from live_search.models import IncompleteResults
        codes = ["gangnam", "mapo", "seongdong", "jongno"]
        expected = [code for code in LIBRARIES if code in codes]
        for slow in codes:  # a different library answers last each time
            def search_library(self_, code, cfg, query, field, limit, timeout):
                time.sleep(0.2 if code == slow else 0)
                return IncompleteResults([])
            with patch.object(service, "_CACHE", service.TTLMemoryCache(600)), \
                    patch.object(service, "_connector_for_library", return_value=type("C", (), {"search_library": search_library})()), \
                    contextlib.redirect_stdout(io.StringIO()):
                meta = service.live_search("검증", "title_author", libraries_raw=",".join(reversed(codes)))["meta"]
            self.assertEqual(meta["incomplete_libraries"], expected, slow)
            self.assertEqual(meta["incomplete_library_names"], [library_notice_name(c) for c in expected])


class SharedConnectionTests(unittest.TestCase):
    """Connections are kept between searches; cookies, certificate settings and errors are not shared."""

    @staticmethod
    def site(behaviour, tls_cert=None):
        """A local site. behaviour(conn_no, req_no_on_conn) -> 'ok' | 'drop' | 'slow'. Returns (url, log)."""
        import socket as _socket
        import ssl as _ssl
        log = {"connections": 0, "requests": 0, "cookies": []}
        listener = _socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        port = listener.getsockname()[1]
        context = None
        if tls_cert:
            context = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls_cert)

        def handle(conn, number):
            try:
                if context:
                    conn = context.wrap_socket(conn, server_side=True)
                handled = 0
                buffer = b""
                while True:
                    while b"\r\n\r\n" not in buffer:
                        chunk = conn.recv(65536)
                        if not chunk:
                            return
                        buffer += chunk
                    head, buffer = buffer.split(b"\r\n\r\n", 1)
                    handled += 1
                    action = behaviour(number, handled)
                    if action == "drop":
                        conn.close()
                        return
                    if action == "hang":  # dropped without a word: never answers, never closes
                        time.sleep(30)
                        return
                    log["requests"] += 1
                    log["cookies"].append([line for line in head.decode().split("\r\n") if line.lower().startswith("cookie:")])
                    if action == "slow":
                        time.sleep(1.0)
                    body = b"ok"
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nSet-Cookie: searchstate=abc\r\n\r\n" + body)
            except OSError:
                pass

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                log["connections"] += 1
                threading.Thread(target=handle, args=(conn, log["connections"]), daemon=True).start()
        threading.Thread(target=serve, daemon=True).start()
        scheme = "https" if tls_cert else "http"
        return f"{scheme}://127.0.0.1:{port}/", log, listener

    def get(self, url, **kwargs):
        from live_search.connectors.common import make_session
        return make_session().get(url, timeout=kwargs.pop("timeout", 3), **kwargs)

    def rest(self, seconds, wall_back=0.0, monotonic_stopped=False):
        """Pretend the connections rested: shift the clocks the rest is measured with."""
        from live_search.connectors import common
        real = list(common._REST_CLOCKS)
        shifted = []
        for number, clock in enumerate(real):
            if number == 0:
                shifted.append(lambda c=clock: c() + seconds - wall_back)
            elif monotonic_stopped:
                shifted.append(clock)  # stood still while the process was stopped
            else:
                shifted.append(lambda c=clock: c() + seconds)
        return patch.object(common, "_REST_CLOCKS", shifted)

    def test_a_connection_dropped_without_a_word_is_not_used_after_61_seconds(self):
        url, log, listener = self.site(lambda conn, req: "ok" if req == 1 else "hang")
        try:
            self.assertEqual(self.get(url).text, "ok")
            with self.rest(61):
                started = time.monotonic()
                self.assertEqual(self.get(url, timeout=(1, 2)).text, "ok")
                self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual(log["connections"], 2)
        finally:
            listener.close()

    def test_a_connection_that_rested_59_seconds_is_used_again(self):
        url, log, listener = self.site(lambda conn, req: "ok")
        try:
            self.get(url)
            with self.rest(59):
                self.get(url)
            self.assertEqual(log["connections"], 1)
        finally:
            listener.close()

    def test_rest_counts_while_the_process_was_stopped_and_when_the_wall_clock_goes_back(self):
        from live_search.connectors import common
        url, log, listener = self.site(lambda conn, req: "ok" if req == 1 else "hang")
        try:
            self.get(url)
            # Stopped process: a clock that does not run while stopped stands still; the wall clock ran.
            with self.rest(120, monotonic_stopped=True):
                self.assertEqual(self.get(url, timeout=(1, 2)).text, "ok")
            self.assertEqual(log["connections"], 2)
            # Wall clock set back an hour during a 61s rest: the steady clock still sees 61s.
            with self.rest(61, wall_back=3600):
                self.assertEqual(self.get(url, timeout=(1, 2)).text, "ok")
            self.assertEqual(log["connections"], 3)
            # Wall clock set back with no rest: kept connections are not closed for it, and nothing breaks.
            stamp = common.rest_stamp()
            with self.rest(0, wall_back=3600):
                self.assertLess(common.rested_seconds(stamp), 1)
        finally:
            listener.close()

    def test_closing_a_rested_connection_does_not_wait(self):
        from live_search.connectors import common
        url, log, listener = self.site(lambda conn, req: "ok")
        try:
            for _ in range(4):
                self.get(url)
            closes = []
            real_close = common._HTTPConnection.close
            def timed_close(conn):
                started = time.monotonic()
                real_close(conn)
                closes.append(time.monotonic() - started)
            with self.rest(61), patch.object(common._HTTPConnection, "close", timed_close):
                self.get(url, timeout=(1, 2))
            self.assertTrue(closes)
            self.assertLess(max(closes), 0.05)
        finally:
            listener.close()

    def test_new_connections_still_go_through_the_address_check(self):
        """9188cdb: every new library connection passes the name-lookup fallback; kept ones do not reconnect."""
        import urllib3.util.connection as u3conn
        from utils import dns_fallback
        self.assertIs(u3conn.create_connection, dns_fallback.create_connection)
        url, log, listener = self.site(lambda conn, req: "ok")
        opened = []
        real = dns_fallback._original_create_connection
        try:
            with patch.object(dns_fallback, "_original_create_connection",
                              lambda *a, **k: (opened.append(1), real(*a, **k))[1]):
                for _ in range(3):
                    self.assertEqual(self.get(url).text, "ok")
            self.assertEqual(len(opened), 1)
            self.assertEqual(log["connections"], 1)
        finally:
            listener.close()

    def test_seoul_keeps_eight(self):
        from live_search.connectors import common
        self.assertEqual(common.KEPT_CONNECTIONS_BY_HOST["elib.seoul.go.kr"], 8)
        self.assertEqual(common.KEPT_CONNECTIONS_PER_SITE, 4)

    def test_kept_between_searches_without_their_cookies(self):
        url, log, listener = self.site(lambda c, r: "ok")
        try:
            for _ in range(3):
                self.assertEqual(self.get(url).text, "ok")
            self.assertEqual(log["connections"], 1, "three searches, one connection")
            self.assertEqual(log["cookies"], [[], [], []], "a cookie from one search never goes with the next")
        finally:
            listener.close()

    def test_a_stale_kept_connection_is_sent_again_once(self):
        # The site closes the kept connection when the second request arrives on it.
        url, log, listener = self.site(lambda c, r: "drop" if r == 2 else "ok")
        try:
            self.assertEqual(self.get(url).text, "ok")
            self.assertEqual(self.get(url).text, "ok")
            self.assertEqual(log["connections"], 2)
            self.assertEqual(log["requests"], 2)
        finally:
            listener.close()

    def test_new_connection_failures_and_slow_answers_are_not_repeated(self):
        url, log, listener = self.site(lambda c, r: "drop")
        try:
            with self.assertRaises(requests.ConnectionError):
                self.get(url)
            self.assertEqual(log["connections"], 1, "a new connection that fails is not tried again")
        finally:
            listener.close()
        url, log, listener = self.site(lambda c, r: "slow")
        try:
            with self.assertRaises(requests.ReadTimeout):
                self.get(url, timeout=0.3)
            time.sleep(1.1)
            self.assertEqual(log["requests"], 1, "a slow answer is not asked again")
        finally:
            listener.close()

    def test_a_set_up_that_hangs_is_told_apart_from_a_slow_answer(self):
        """A new connection whose TLS set-up never finishes ends as a read time-out in requests;
        서울도서관 must know the request never went out, so the category is sent again elsewhere."""
        import socket as _socket
        from tempfile import TemporaryDirectory
        from live_search.connectors import common
        held = []
        silent = _socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        threading.Thread(target=lambda: held.append(silent.accept()), daemon=True).start()
        try:
            common.start_tracking_open()
            with self.assertRaises(requests.Timeout):
                self.get(f"https://127.0.0.1:{silent.getsockname()[1]}/", timeout=(0.3, 0.3), verify=False)
            self.assertTrue(common.failed_while_opening())
        finally:
            silent.close()
        with TemporaryDirectory() as tmp:
            key, cert = f"{tmp}/k.pem", f"{tmp}/c.pem"
            made = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                                   "-out", cert, "-days", "1", "-subj", "/CN=127.0.0.1"], capture_output=True)
            if made.returncode:
                self.skipTest("openssl not available")
            url, log, listener = self.site(lambda c, r: "slow", tls_cert=(cert, key))
            try:
                common.start_tracking_open()
                with self.assertRaises(requests.ReadTimeout):
                    self.get(url, timeout=(0.5, 0.3), verify=False)
                self.assertFalse(common.failed_while_opening(), "the request went out; the answer was slow")
            finally:
                listener.close()

    def test_certificate_setting_stays_per_request_under_concurrency(self):
        from tempfile import TemporaryDirectory
        from live_search.connectors import common
        with TemporaryDirectory() as tmp:
            key, cert = f"{tmp}/k.pem", f"{tmp}/c.pem"
            made = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                                   "-out", cert, "-days", "1", "-subj", "/CN=elsewhere.test"], capture_output=True)
            if made.returncode:
                self.skipTest("openssl not available")
            url, log, listener = self.site(lambda c, r: "ok", tls_cert=(cert, key))
            outcomes = []

            def call(verify):
                try:
                    self.get(url, verify=verify)
                    outcomes.append((verify, "ok"))
                except requests.exceptions.SSLError:
                    outcomes.append((verify, "refused"))
            try:
                with ThreadPoolExecutor(8) as pool:
                    list(pool.map(call, [False, True] * 10))
            finally:
                listener.close()
        self.assertEqual(sorted(set(outcomes)), [(False, "ok"), (True, "refused")],
                         "a checked request never rides on an unchecked one, nor the reverse")
        contexts = list(common._SHARED_HTTPS._contexts.values())
        self.assertEqual(len({id(context) for context in contexts}), len(contexts))

    def test_kept_connections_per_site_are_capped(self):
        from live_search.connectors import common
        url, log, listener = self.site(lambda c, r: "slow" if r == 1 else "ok")
        try:
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda _: self.get(url), range(8)))
            self.assertEqual(log["connections"], 8, "a busy moment may open more")
            pool_ = common._SHARED_HTTP.poolmanager.connection_from_url(url)
            self.assertLessEqual(pool_.pool.qsize(), common.KEPT_CONNECTIONS_PER_SITE)
            kept = sum(1 for conn in list(pool_.pool.queue) if conn and conn.sock)
            self.assertLessEqual(kept, common.KEPT_CONNECTIONS_PER_SITE)
        finally:
            listener.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
