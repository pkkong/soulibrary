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
    def run_check(self, books, ids, find, ask):
        with mock.patch.object(ga, "find_book_id", side_effect=find) as finder, \
                mock.patch.object(ga, "ask_status", side_effect=ask) as asker:
            rows, failures, stats = ga.check_library("mapo", books, ids, 0, 1e18)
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

    def run_job(self, results):
        """results: code -> (rows, failures)."""
        def check(code, books, ids, delay, deadline):
            ids.setdefault("a", {"fields": {"code": code}})
            rows, failures, *gave_up = results[code]
            return rows, failures, {"searches": 0, "search_failures": 0, "status_requests": len(rows), "gave_up": bool(gave_up and gave_up[0])}

        args = argparse.Namespace(out=str(self.path), per_library=40, delay=0, workers=2, time_budget=60, only="")
        with mock.patch.object(ga, "guide_libraries", return_value=[("mapo", "mapo"), ("jongno", "jongno")]), \
                mock.patch.object(ga, "candidates", return_value=[book("a")]), \
                mock.patch.object(ga, "check_library", side_effect=check), \
                mock.patch("builtins.print"):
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

    def test_record_holds_no_personal_or_search_data(self):
        data = self.run_job({"mapo": ([{"slug": "a", "status": "loaned", "reserved": 2}], 0), "jongno": ([], 0)})
        self.assertEqual(set(data), {"version", "libraries", "book_ids", "generated_at"})
        self.assertEqual(set(data["libraries"]["mapo"]), {"guide", "checked_at", "books"})
        self.assertNotIn("jongno", data["libraries"], "nothing checked, nothing recorded")


if __name__ == "__main__":
    unittest.main()
