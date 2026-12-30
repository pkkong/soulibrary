"""Offline checks for scripts/build_guide_availability.py (no library is contacted)."""

import argparse
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_guide_availability as ga  # noqa: E402


def book(slug):
    return {"slug": slug, "title": f"title {slug}", "author": "a"}


class FakeClock:
    """time.monotonic and time.sleep that move together, with no real waiting."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 3))
        self.now += seconds


class StatusRequestTests(unittest.TestCase):
    def test_status_url_matches_the_page_helper(self):
        self.assertEqual(
            ga._status_url({"code": "mapo", "platform_code": "Kyobo_New", "brcd": "48011", "ctts_dvsn_code": "001", "ctgr_id": "110101"}, "t"),
            "/api/kyobo_status?library_code=mapo&brcd=48011&ctts_dvsn_code=001&ctgr_id=110101&sntn_auth_code=",
        )
        self.assertTrue(ga._status_url({"code": "gwanak", "platform_code": "YES24", "goods_id": "1"}, "불편").startswith("/api/yes24_status?library_code=gwanak&goods_id=1&title="))
        self.assertEqual(ga._status_url({"code": "seongdong", "platform_code": "Bookcube", "content_id": "9"}, "t"),
                         "/api/bookcube_status?library_code=seongdong&content_id=9")
        self.assertEqual(ga._status_url({"code": "eunpyeong", "content_id": "7"}, "t"), "/api/eunpyeong_status?content_id=7")
        self.assertEqual(ga._status_url({"code": "sen_owned", "platform_code": "SeoulEducation", "content_id": "x"}, "t"),
                         "/api/sen_status?library_code=sen_owned&content_id=x")
        self.assertEqual(ga._status_url({"code": "gangbuk_subs", "service_type": "Subscription", "brcd": "1", "platform_code": "Kyobo_New"}, "t"), "")
        self.assertEqual(ga._status_url({"code": "mapo", "platform_code": "Kyobo_New"}, "t"), "", "missing book number")

    def test_result_uses_the_detail_page_rule(self):
        self.assertEqual(ga._result({"total": 2, "loaned": 1, "reserved": 0}), {"status": "available"})
        self.assertEqual(ga._result({"total": 2, "loaned": 2, "reserved": 3}), {"status": "loaned", "reserved": 3})
        self.assertEqual(ga._result({"total": 2, "loaned": 1, "reserved": 1}), {"status": "loaned", "reserved": 1}, "someone waiting")
        self.assertEqual(ga._result({"owned": 1, "loaned": 0}), {"status": "available"})
        self.assertIsNone(ga._result({"total": 0}))
        self.assertIsNone(ga._result(None))


class CheckLibraryTests(unittest.TestCase):
    def run_check(self, books, ids, find, ask, delay=0, budget=1e18):
        self.clock = FakeClock()
        self.printed = []
        with mock.patch.object(ga, "find_book_id", side_effect=find) as finder, \
                mock.patch.object(ga, "ask_status", side_effect=ask) as asker, \
                mock.patch.object(ga.time, "monotonic", self.clock.monotonic), \
                mock.patch.object(ga.time, "sleep", self.clock.sleep), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: self.printed.append(" ".join(map(str, a)))):
            rows, failures, stats = ga.check_library("mapo", books, ids, delay, self.clock.now + budget)
        return rows, failures, stats, finder, asker

    def test_known_book_numbers_are_reused_and_new_books_searched_once(self):
        ids = {"a": {"fields": {"code": "mapo", "brcd": "1"}, "found_at": "2026-12-01"}}
        rows, failures, stats, finder, asker = self.run_check(
            [book("a"), book("b")], ids,
            find=lambda code, b: ({"code": code, "brcd": "2"}, False),
            ask=lambda fields, title: ({"status": "available"}, 0.1),
        )
        self.assertEqual(finder.call_count, 1, "only the new book is searched")
        self.assertEqual(ids["b"]["fields"]["brcd"], "2")
        self.assertEqual([r["slug"] for r in rows], ["a", "b"])
        self.assertEqual((failures, stats["status_requests"]), (0, 2))

    def test_not_found_books_wait_a_week_before_another_search(self):
        today = ga._now().date()
        ids = {"a": {"searched_at": (today - timedelta(days=3)).isoformat()},
               "b": {"searched_at": (today - timedelta(days=8)).isoformat()}}
        rows, _f, stats, finder, asker = self.run_check(
            [book("a"), book("b")], ids, find=lambda code, b: (None, False), ask=lambda f, t: (None, 0))
        self.assertEqual([c.args[1]["slug"] for c in finder.call_args_list], ["b"])
        self.assertEqual(ids["b"], {"searched_at": today.isoformat()})
        self.assertEqual((rows, asker.call_count), ([], 0))

    def test_failed_search_does_not_mark_the_book_missing(self):
        ids = {}
        self.run_check([book("a")], ids, find=lambda code, b: (None, True), ask=lambda f, t: (None, 0))
        self.assertEqual(ids, {})

    def test_five_failures_in_a_row_stop_the_library_for_the_day(self):
        books = [book(str(i)) for i in range(40)]
        ids = {b["slug"]: {"fields": {"code": "mapo", "brcd": b["slug"]}} for b in books}
        # Site goes down after 20 good answers.
        answers = iter([({"status": "available"}, 0.1)] * 20 + [(None, 3.0)] * 20)
        rows, failures, stats, _finder, asker = self.run_check(books, ids, find=None, ask=lambda f, t: next(answers))
        self.assertEqual(asker.call_count, 20 + ga.GIVE_UP_AFTER)
        self.assertEqual(failures, ga.GIVE_UP_AFTER)
        self.assertTrue(stats["gave_up"])

    def test_scattered_failures_do_not_stop_the_library(self):
        books = [book(str(i)) for i in range(12)]
        ids = {b["slug"]: {"fields": {"code": "mapo", "brcd": b["slug"]}} for b in books}
        answers = iter(([(None, 3.0)] * 4 + [({"status": "available"}, 0.1)]) * 3)
        rows, failures, stats, _finder, asker = self.run_check(books, ids, find=None, ask=lambda f, t: next(answers))
        self.assertEqual((asker.call_count, failures, stats["gave_up"]), (12, 10, False))

    def test_five_failed_searches_in_a_row_skip_statuses_too(self):
        books = [book(str(i)) for i in range(10)]
        ids = {"9": {"fields": {"code": "mapo", "brcd": "9"}}}
        searched = []
        found = iter([({"code": "mapo", "brcd": "x"}, False)] + [(None, True)] * 9)
        rows, failures, stats, _finder, asker = self.run_check(
            books, ids, find=lambda code, b: searched.append(b) or next(found), ask=lambda f, t: ({"status": "available"}, 0.1))
        self.assertEqual(len(searched), 1 + ga.GIVE_UP_AFTER)
        self.assertEqual((rows, asker.call_count, stats["gave_up"]), ([], 0, True))

    def test_failures_slow_the_next_request_and_a_success_resets_it(self):
        books = [book(str(i)) for i in range(9)]
        ids = {b["slug"]: {"fields": {"code": "mapo", "brcd": b["slug"]}} for b in books}
        ok, bad = ({"status": "available"}, 0.1), (None, 3.0)
        answers = iter([ok, bad, bad, bad, bad, ok, bad, ok, ok])
        self.run_check(books, ids, find=None, ask=lambda f, t: next(answers), delay=1.0)
        # Gaps before requests 2..9 (the first request does not wait).
        self.assertEqual(self.clock.sleeps, [1.0, 30, 60, 120, 120, 1.0, 30, 1.0])

    def test_each_failure_is_logged_with_time_step_and_stage(self):
        books = [book(str(i)) for i in range(3)]
        ids = {"2": {"fields": {"code": "mapo", "brcd": "2"}}}

        def find(code, b):
            ga._set_failure("connect-timeout", 3.6)
            return None, True

        self.run_check(books, ids, find=find, ask=lambda f, t: (ga._set_failure("tls", 0.4), (None, 0.4))[1])
        lines = [line for line in self.printed if line.startswith("[guide fail]")]
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[0], r"^\[guide fail\] \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+09:00 library=mapo step=search "
                                   r"stage=connect-timeout took=3\.6s in_a_row=1 next_wait=30s$")
        self.assertIn("in_a_row=2 next_wait=60s", lines[1])
        self.assertIn("step=status stage=tls took=0.4s in_a_row=1 next_wait=30s", lines[2])
        self.assertFalse(any("title" in line for line in lines), "book titles are not logged")

    def test_failure_stage_names_where_the_connection_broke(self):
        cases = {
            "HTTPSConnectionPool(host='x', port=443): Max retries exceeded (Caused by ConnectTimeoutError(..., 'Connection to x timed out. (connect timeout=3.5)'))": "connect-timeout",
            "HTTPSConnectionPool(host='x'): Max retries exceeded (Caused by SSLError(SSLEOFError(8, 'EOF occurred in violation of protocol')))": "tls",
            "HTTPSConnectionPool(host='x'): Read timed out. (read timeout=8)": "read-timeout",
            "Max retries exceeded (Caused by NewConnectionError('Failed to establish a new connection: [Errno 111] Connection refused'))": "connect",
            "search_timeout": "search-timeout",
            "502 Server Error: Bad Gateway for url": "http",
            "something else": "other",
        }
        for text, stage in cases.items():
            self.assertEqual(ga.failure_stage(text), stage, text)

    def test_new_book_numbers_are_searched_a_page_at_a_time(self):
        # 12-31: a new page list needs ~30 new numbers per library; one run does at most
        # 24 (in page order) and still asks the statuses, the rest follow next morning.
        known = {f"k{i}": {"fields": {"code": "mapo", "brcd": str(i)}} for i in range(5)}
        books = [book(f"k{i}") for i in range(5)] + [book(f"n{i}") for i in range(35)]
        rows, failures, stats, finder, asker = self.run_check(
            books, known,
            find=lambda code, b: ({"code": code, "brcd": b["slug"]}, False),
            ask=lambda fields, title: ({"status": "available"}, 0.1),
        )
        self.assertEqual(finder.call_count, ga.NEW_SEARCHES_PER_RUN)
        self.assertEqual([c.args[1]["slug"] for c in finder.call_args_list], [f"n{i}" for i in range(24)])
        self.assertEqual(stats["searches_left"], 11)
        self.assertEqual(len(rows), 5 + 24, "statuses for every book with a number")
        rows, failures, stats, finder, asker = self.run_check(books, known, find=lambda code, b: ({"code": code}, False),
                                                              ask=lambda fields, title: ({"status": "available"}, 0.1))
        self.assertEqual([c.args[1]["slug"] for c in finder.call_args_list], [f"n{i}" for i in range(24, 35)],
                         "the next run carries on")

    def test_a_wait_past_the_time_budget_ends_the_library(self):
        books = [book(str(i)) for i in range(5)]
        ids = {b["slug"]: {"fields": {"code": "mapo", "brcd": b["slug"]}} for b in books}
        rows, failures, stats, _finder, asker = self.run_check(books, ids, find=None, ask=lambda f, t: (None, 3.0), budget=50)
        self.assertEqual(asker.call_count, 2, "30s then 60s: the third request would start past the budget")
        self.assertFalse(stats["gave_up"])

    def test_the_live_search_breaker_is_off_for_this_job(self):
        from live_search import service
        self.assertGreaterEqual(service.LIVE_SEARCH_BREAKER_THRESHOLD, 1000)
        service._BREAKER.clear()
        try:
            for _ in range(6):
                service._breaker_record("mapo", False)
            self.assertFalse(service._breaker_skip("mapo"))
        finally:
            service._BREAKER.clear()

    def test_requests_to_one_library_are_spaced(self):
        pacer = ga.Pacer(1.0)
        with mock.patch.object(ga.time, "sleep") as sleep, mock.patch.object(ga.time, "monotonic", side_effect=[100.0, 100.0, 100.2, 101.0]):
            pacer.wait()
            pacer.wait()
        self.assertAlmostEqual(sleep.call_args.args[0], 0.8)


class RecordFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "guide_availability.json"

    def tearDown(self):
        self.dir.cleanup()

    def run_job(self, results, time_budget=1500):
        """results: code -> (rows, failures[, gave_up]) or a list of those, one per try."""
        self.calls = []

        def check(code, books, ids, delay, deadline):
            ids.setdefault("a", {"fields": {"code": code}})
            self.calls.append(code)
            answer = results[code]
            if isinstance(answer, list):
                answer = answer[min(self.calls.count(code), len(answer)) - 1]
            rows, failures, *gave_up = answer
            self.clock.now += 10  # each library takes a little while
            stats = {"searches": 0, "search_failures": 0, "status_requests": len(rows), "gave_up": bool(gave_up and gave_up[0])}
            if stats["gave_up"]:
                stats["stopped_at"] = self.clock.now
            return rows, failures, stats

        args = argparse.Namespace(out=str(self.path), per_library=40, delay=0, workers=2, time_budget=time_budget, only="")
        self.clock = FakeClock()
        self.printed = []
        with mock.patch.object(ga, "guide_libraries", return_value=[("mapo", "mapo"), ("jongno", "jongno")]), \
                mock.patch.object(ga.time, "monotonic", self.clock.monotonic), \
                mock.patch.object(ga.time, "sleep", self.clock.sleep), \
                mock.patch.object(ga, "candidates", return_value=[book("a")]), \
                mock.patch.object(ga, "check_library", side_effect=check), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: self.printed.append(" ".join(map(str, a)))):
            ga.run(args)
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else None

    def test_mostly_failed_library_keeps_its_previous_record(self):
        ok = [{"slug": "a", "status": "available"}]
        first = self.run_job({"mapo": (ok, 0), "jongno": (ok, 0)})
        self.assertEqual(set(first["libraries"]), {"mapo", "jongno"})
        failed = [{"slug": "a", "status": "failed"}, {"slug": "b", "status": "failed"}, {"slug": "c", "status": "available"}]
        with mock.patch.object(ga, "_now", return_value=ga._now() + timedelta(days=1)):
            second = self.run_job({"mapo": (ok, 0), "jongno": (failed, 2)})
        self.assertEqual(second["libraries"]["jongno"], first["libraries"]["jongno"], "no new record for a failing library")
        self.assertNotEqual(second["libraries"]["mapo"]["checked_at"], first["libraries"]["mapo"]["checked_at"])

    def test_a_library_stopped_for_the_day_keeps_its_previous_record(self):
        ok = [{"slug": "a", "status": "available"}]
        first = self.run_job({"mapo": (ok, 0), "jongno": (ok, 0)})
        mostly_ok = [{"slug": str(i), "status": "available"} for i in range(20)] + [{"slug": "x", "status": "failed"}] * 5
        with mock.patch.object(ga, "_now", return_value=ga._now() + timedelta(days=1)):
            second = self.run_job({"mapo": (ok, 0), "jongno": (mostly_ok, 5, True)})
        self.assertEqual(second["libraries"]["jongno"], first["libraries"]["jongno"])

    def test_a_stopped_library_is_retried_once_after_the_others(self):
        ok = [{"slug": "a", "status": "available"}]
        stopped = ([{"slug": "x", "status": "failed"}] * 5, 5, True)
        data = self.run_job({"mapo": (ok, 0), "jongno": [stopped, (ok, 0)]})
        self.assertEqual(self.calls, ["mapo", "jongno", "jongno"] if self.calls[0] == "mapo" else ["jongno", "mapo", "jongno"])
        self.assertEqual(self.calls[-1], "jongno", "the retry comes after every other library")
        self.assertEqual(data["libraries"]["jongno"]["books"], ok, "recorded when the retry works")
        self.run_job({"mapo": (ok, 0), "jongno": [stopped, stopped, (ok, 0)]})
        self.assertEqual(self.calls.count("jongno"), 2, "only one retry")

    def test_the_retry_waits_five_minutes_after_the_stop(self):
        ok = [{"slug": "a", "status": "available"}]
        stopped = ([{"slug": "x", "status": "failed"}] * 5, 5, True)
        self.run_job({"mapo": (ok, 0), "jongno": [stopped, (ok, 0)]})
        self.assertGreaterEqual(sum(self.clock.sleeps), ga.RETRY_AFTER_SEC - 20, "waited out the rest of 5 minutes")
        self.assertLessEqual(sum(self.clock.sleeps), ga.RETRY_AFTER_SEC)

    def test_no_retry_when_too_little_time_would_be_left(self):
        ok = [{"slug": "a", "status": "available"}]
        stopped = ([{"slug": "x", "status": "failed"}] * 5, 5, True)
        # Stops at ~20s; retry could start at ~320s; a 450s budget leaves ~130s < 180s.
        self.run_job({"mapo": (ok, 0), "jongno": [stopped, (ok, 0)]}, time_budget=450)
        self.assertEqual(self.calls.count("jongno"), 1)
        self.assertEqual(self.clock.sleeps, [])
        self.assertTrue(any(line.startswith("No time left to retry jongno") for line in self.printed))

    def test_unchanged_results_are_not_rewritten_within_a_day(self):
        ok = [{"slug": "a", "status": "available"}]
        self.run_job({"mapo": (ok, 0), "jongno": (ok, 0)})
        before = self.path.read_text(encoding="utf-8")
        with mock.patch.object(ga, "_now", return_value=ga._now() + timedelta(hours=3)):
            self.run_job({"mapo": (ok, 0), "jongno": (ok, 0)})
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        with mock.patch.object(ga, "_now", return_value=ga._now() + timedelta(hours=21)):
            self.run_job({"mapo": (ok, 0), "jongno": (ok, 0)})
        self.assertNotEqual(self.path.read_text(encoding="utf-8"), before, "rewritten so the check time does not pass 48 hours")

    def test_each_library_is_saved_as_it_ends(self):
        # A run cut short (budget, the job's time limit) keeps the libraries finished
        # so far and the book numbers found, instead of losing the whole morning.
        ok = [{"slug": "a", "status": "available"}]
        saved = []
        real_write = ga._write

        def write(path, data, when):
            real_write(path, data, when)
            saved.append(sorted(json.loads(Path(path).read_text(encoding="utf-8"))["libraries"]))
            if len(saved) == 1:
                raise KeyboardInterrupt("job stopped")

        with mock.patch.object(ga, "_write", side_effect=write):
            with self.assertRaises(KeyboardInterrupt):
                self.run_job({"mapo": (ok, 0), "jongno": (ok, 0)})
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["libraries"]), 1, "the first library finished is on disk")
        self.assertEqual(len(data["book_ids"]), 1)

    def test_the_job_commits_what_a_cut_short_run_saved(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/guide-availability.yml").read_text(encoding="utf-8")
        record = workflow.split("- name: Record this morning's loan status", 1)[1].split("- name:", 1)[0]
        commit = workflow.split("- name: Commit record and trigger deploy", 1)[1].split("run:", 1)[0]
        self.assertIn("--time-budget 1500", record)
        self.assertIn("timeout-minutes: 28", record)
        self.assertIn("if: ${{ !cancelled() }}", commit)
        self.assertIn("timeout-minutes: 35", workflow.split("record:", 1)[1].split("steps:", 1)[0])

    def test_record_holds_no_personal_or_search_data(self):
        data = self.run_job({"mapo": ([{"slug": "a", "status": "loaned", "reserved": 2}], 0), "jongno": ([], 0)})
        self.assertEqual(set(data), {"version", "libraries", "book_ids", "generated_at"})
        self.assertEqual(set(data["libraries"]["mapo"]), {"guide", "checked_at", "books"})
        self.assertNotIn("jongno", data["libraries"], "nothing checked, nothing recorded")


if __name__ == "__main__":
    unittest.main()
