"""Offline mocked tests for poa close-parity (SUGGESTIONS #257): jury-size parity fail-rate split with the
ceil(n/2) pass bar, pivotal three-grade exactly-two stock and its realization at the next close, and the top
seal_load lane's alignment vs the ex-lane baseline. No network (http_request/api_call patched to fail), dummy key,
never prints an address unless --show-address.
Run: python3 -m unittest tests/test_close_parity.py"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_cp", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

LANE = "poa1LANEDUMMYXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"  # dummy, not a real address


def tx(i):
    return f"{i:04x}" + "c" * 60


def srow(tid, passed, scores, lane_at=None):
    """Settled row whose jury aligned flags follow aligned == ((score >= 2) == passed)."""
    jury = []
    for k, sc in enumerate(scores):
        g = LANE if lane_at == k else f"poa1g{k}"
        jury.append({"grader": g, "aligned": (sc >= 2) == passed})
    return {"answer": tid, "passed": passed, "jury": jury}


def prow(scores, panel=1, since=250):
    return {"kind": "short", "panel": [f"p{j}" for j in range(panel)], "since": since,
            "grades": [{"grader": f"q{j}", "score": s} for j, s in enumerate(scores)]}


def fixture():
    prev = {"epoch": 250, "basis": {"settled": [], "pending": {
        tx(1): prow([2, 2, 1]), tx(2): prow([3, 2, 0]), tx(3): prow([2, 1, 1]), tx(4): prow([2, 2, 1]),
        tx(5): prow([2, 2, 2])}}}
    settled = [
        srow(tx(1), True, [2, 2, 1, 1]),            # pivotal -> jury-4 2-2 tie pass
        srow(tx(2), False, [3, 2, 0, 1, 1]),        # pivotal -> jury-5 odd-panel fail flip
        srow(tx(3), False, [2, 1, 1, 1], lane_at=1),
        srow(tx(9), True, [2, 2, 3, 2], lane_at=0),
        srow(tx(10), True, [2, 2, 2, 1, 1, 2], lane_at=3),
        srow(tx(11), True, [2, 2, 2, 2, 1, 1, 2]),
        {"answer": tx(12), "passed": False, "expired": True, "jury": []},
    ]
    curr = {"epoch": 251, "basis": {"settled": settled, "seal_load": {LANE: 30, "poa1other": 10},
                                    "pending": {tx(4): prow([2, 2, 1]), tx(20): prow([2, 2, 0], panel=0),
                                                tx(21): prow([], panel=0)}}}
    return {"epochs": [prev, curr]}


def no_net(*a, **k):
    raise AssertionError("network call attempted in an offline test")


class CloseParityTests(unittest.TestCase):
    def setUp(self):
        self.p1 = mock.patch.object(poa, "http_request", side_effect=no_net)
        self.p2 = mock.patch.object(poa, "api_call", side_effect=no_net)
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p1.stop(); self.p2.stop()

    def test_pass_bar(self):
        self.assertEqual([poa.parity_pass_bar(n) for n in (4, 5, 6, 7)], [2, 3, 3, 4])

    def test_size_split_and_parity(self):
        r = poa.close_parity_report(fixture())
        self.assertTrue(r["ok"])
        c = r["closes"][0]
        self.assertEqual(c["close"], 251)
        self.assertEqual(c["counts"], {"settled": 7, "passed": 4, "failed": 2, "expired": 1})
        sz = {x["jury"]: x for x in c["by_jury_size"]}
        self.assertEqual((sz["4"]["n"], sz["4"]["failed"], sz["4"]["tie_passes"]), (3, 1, 1))
        self.assertEqual((sz["5"]["n"], sz["5"]["failed"]), (1, 1))
        self.assertEqual(sz["7+"]["pass_bar"], "4/7+")
        self.assertEqual(c["parity"]["even_n"], 4)
        self.assertEqual(c["parity"]["odd_n"], 2)

    def test_pivotal_stock_and_realization(self):
        c = poa.close_parity_report(fixture())["closes"][0]
        self.assertEqual(c["pivotal"], {"pending_rows": 3, "exactly_two_of_three": 2, "empty_panel": 2})
        rz = c["pivotal_realized"]
        self.assertEqual(rz["exposed"], 3)
        self.assertEqual((rz["settled"], rz["carried"], rz["missing"]), (2, 1, 0))
        self.assertEqual((rz["tie_decided_passes"], rz["odd_panel_fail_flips"]), (1, 1))

    def test_top_lane_drag_and_hidden_address(self):
        c = poa.close_parity_report(fixture())["closes"][0]
        ln = c["top_lane"]
        self.assertEqual(ln["lane"], "top_lane")
        self.assertEqual(ln["seal_load"], 30)
        self.assertEqual(ln["jury_seats"], 3)
        self.assertEqual(ln["aligned_share"], 0.6667)
        self.assertNotIn(LANE, json.dumps(c))
        shown = poa.close_parity_report(fixture(), show_address=True)["closes"][0]["top_lane"]
        self.assertEqual(shown["lane"], LANE)

    def test_absent_vs_zero_provenance(self):
        f = fixture()
        del f["epochs"][1]["basis"]["seal_load"]
        c = poa.close_parity_report(f)["closes"][0]
        self.assertIsNone(c["top_lane"])
        self.assertEqual(c["provenance"]["seal_load"], "absent")

    def test_close_not_found(self):
        r = poa.close_parity_report(fixture(), close=240)
        self.assertFalse(r["ok"])

    def test_cli_offline_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(fixture(), fh)
        for mode in ("text", "json", "line"):
            args = argparse.Namespace(file=fh.name, close=None, last=1, closes=0, pass_frac=0.5, show_address=False,
                                      json=mode == "json", line=mode == "line", timeout=5)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                poa.cmd_close_parity(args)
            out = buf.getvalue()
            self.assertIn("251", out)
            self.assertNotIn(LANE, out)

    def test_cli_live_path_is_mocked(self):
        args = argparse.Namespace(file="", close=None, last=1, closes=0, pass_frac=0.5, show_address=False,
                                  json=False, line=True, timeout=5)
        with mock.patch.object(poa, "read_epochs", return_value=fixture()) as re_:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                poa.cmd_close_parity(args)
        re_.assert_called_once()
        self.assertIn("close-parity E251", buf.getvalue())

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.55")
        self.assertEqual(poa.CLOSE_PARITY_VERSION, "cp-1")


if __name__ == "__main__":
    unittest.main()
