"""Mocked tests for SUGGESTIONS.md #206 (kit part): seat-lapse reads near-miss TTL expiries, the
3-of-4 stock by age, panel widths and empty-panel rows from public close records (no network, dummy key).
Run: python3 -m unittest tests/test_seat_lapse.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_sl", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)


def tx(i):
    return f"{i:064x}"


def pend(since, seals=0, panel=0):
    return {"kind": "short", "panel": [f"g{j}" for j in range(panel)], "since": since,
            "grades": [{"grader": "g", "score": 2}] * seals}


def build():
    # Close E20, ttl 4, quorum 4. E19 pending holds rows that expire or settle at E20.
    p19 = {tx(1): pend(15, 3, 4), tx(2): pend(15, 3, 4), tx(3): pend(15, 1, 2), tx(4): pend(15, 0, 0),
           tx(5): pend(17, 3, 4), tx(6): pend(18, 0, 0), tx(7): pend(10, 2, 3)}
    settled20 = [
        {"answer": "0x" + tx(1).upper(), "passed": False, "expired": True, "jury": []},
        {"answer": tx(2), "passed": False, "expired": True, "jury": []},
        {"answer": tx(3), "passed": False, "expired": True, "jury": []},
        {"answer": tx(4), "passed": False, "expired": True, "jury": []},
        {"answer": tx(99), "passed": False, "expired": True, "jury": []},  # not in E19 -> unknown
        {"answer": tx(7), "passed": True, "jury": [{"grader": "g", "aligned": True}]},  # not an expiry
    ]
    p20 = {tx(5): pend(17, 3, 4), tx(6): pend(18, 0, 0), tx(8): pend(9, 3, 4), tx(9): pend(20, 0, 0),
           tx(10): pend(12, 3, 4), tx(11): pend(19, 2, 14)}
    return [{"epoch": 18, "basis": {"pending": {}, "settled": []}},
            {"epoch": 19, "basis": {"pending": p19, "settled": []}},
            {"epoch": 20, "basis": {"pending": p20, "settled": settled20}}]


class SeatLapseTests(unittest.TestCase):
    def test_near_miss_and_held(self):
        r = poa.seat_lapse_report(build(), quorum=4, ttl=4)
        self.assertTrue(r["ok"]); self.assertEqual((r["close"], r["previous_close"]), (20, 19))
        self.assertEqual(r["expired_total"], 5)
        self.assertEqual(r["expired_by_grades_held"], {"0": 1, "1": 1, "2": 0, "3": 2, "4": 0, "unknown": 1})
        self.assertEqual(r["near_miss_expiry"], {"held": 2, "of": 4, "rate": 0.5})

    def test_stock_widths_empty_due(self):
        r = poa.seat_lapse_report(build(), quorum=4, ttl=4)
        # 3-of-4 rows at E20: since 17 (age 3), 9 (age 11), 12 (age 8)
        self.assertEqual(r["near_quorum_stock_by_age"], {"3-5": 1, "6-10": 1, "11+": 1})
        self.assertEqual(r["near_quorum_stock"], 3)
        self.assertEqual(r["panel_width"], {"0": 2, "4": 3, "14": 1})
        self.assertEqual(r["empty_panel_by_age"], {"0-2": 2})
        self.assertEqual(r["pending_by_grades"], {"0": 2, "2": 1, "3": 3})
        # since + 4 <= 21: since 17, 9, 12 (3 grades) -> due next close
        self.assertEqual(r["ttl_due_next_close_by_grades"], {"0": 0, "1": 0, "2": 0, "3": 3, "4": 0})

    def test_left_book_rates(self):
        r = poa.seat_lapse_report(build(), quorum=4, ttl=4)
        lb = r["left_book_since_previous_by_grades"]
        self.assertEqual(lb["3"], {"rows": 3, "left": 2, "rate": 0.667})
        self.assertEqual(lb["0"], {"rows": 2, "left": 1, "rate": 0.5})
        self.assertEqual(lb["2"]["left"], 1)

    def test_no_previous_close(self):
        eps = build()[2:]
        r = poa.seat_lapse_report(eps, quorum=4, ttl=4)
        self.assertIsNone(r["previous_close"]); self.assertIsNone(r["left_book_since_previous_by_grades"])
        self.assertEqual(r["expired_by_grades_held"]["unknown"], 5)
        self.assertEqual(r["near_miss_expiry"], {"held": 0, "of": 0, "rate": None})

    def test_close_not_in_window(self):
        r = poa.seat_lapse_report(build(), close=5)
        self.assertFalse(r["ok"]); self.assertIn("raise --closes", r["error"])
        self.assertFalse(poa.seat_lapse_report({"epochs": []})["ok"])

    def test_older_close_selected(self):
        r = poa.seat_lapse_report(build(), quorum=4, ttl=4, close=19)
        self.assertEqual((r["close"], r["previous_close"], r["pending_total"]), (19, 18, 7))

    def test_cmd_offline_text_and_json(self):
        eps = {"epochs": build()}
        calls = []

        def fake_api(method, path, **k):
            calls.append((method, path, k.get("need_key")))
            return eps if path == "/api/epochs" else {"grade_quorum": 4, "pending_ttl_epochs": 4}
        ns = argparse.Namespace(close=None, closes=2, json=False, timeout=5)
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=fake_api), contextlib.redirect_stdout(out):
            poa.cmd_seat_lapse(ns)
        txt = out.getvalue()
        self.assertIn("near_miss_expiry: 2 / 4 TTL expiries held 3 of 4 grades (50%)", txt)
        self.assertIn("3-of-4 pending stock: 3", txt)
        self.assertTrue(all(c[2] is False for c in calls))
        out = io.StringIO()
        ns.json = True
        with mock.patch.object(poa, "api_call", side_effect=fake_api), contextlib.redirect_stdout(out):
            poa.cmd_seat_lapse(ns)
        self.assertEqual(json.loads(out.getvalue())["near_miss_expiry"]["held"], 2)

    def test_cmd_error_exits_2(self):
        ns = argparse.Namespace(close=None, closes=2, json=False, timeout=5)
        with mock.patch.object(poa, "api_call", side_effect=lambda m, path, **k: {"epochs": []} if path == "/api/epochs" else {}), \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
            poa.cmd_seat_lapse(ns)
        self.assertEqual(cm.exception.code, 2)

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.40")


if __name__ == "__main__":
    unittest.main()
