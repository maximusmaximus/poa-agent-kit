"""Mocked tests for SUGGESTIONS.md #227: seat-check --log / --summary seat pull log (no network, dummy key).
Run: python3 -m unittest tests/test_seat_log.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_slog", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ADDR = "poa1testaddressxyz"
CLOSE_TS = 1_800_000_000


def no_net(*a, **k):
    raise AssertionError("network call attempted")


def epochs():
    return {"epochs": [{"epoch": 193, "ts": CLOSE_TS - 21600}, {"epoch": 194, "ts": CLOSE_TS}]}


def seats_body(eps, backlog=False):
    return {"has_seat": True, "epoch": 195, "already_graded": 24,
            "assignments": [{"txid": f"{i:064x}", "epoch": e, "seals_seen": 1, "backlog": backlog} for i, e in enumerate(eps)]}


class SeatLogRow(unittest.TestCase):
    def test_failed_is_never_empty(self):
        r = poa.seat_log_row(None, None, 194, CLOSE_TS, CLOSE_TS + 13 * 60)
        self.assertEqual(r["outcome"], "failed")
        self.assertIsNone(r["total"])
        self.assertEqual(r["minutes_since_close"], 13.0)

    def test_empty_and_seats(self):
        e = poa.seat_log_row(200, {"has_seat": False, "assignments": [], "already_graded": 26}, 194, CLOSE_TS, CLOSE_TS + 3600)
        self.assertEqual((e["outcome"], e["total"], e["already_graded"]), ("empty", 0, 26))
        s = poa.seat_log_row(200, seats_body([195]), 194, CLOSE_TS, CLOSE_TS + 600)
        self.assertEqual((s["outcome"], s["total"]), ("seats", 1))
        self.assertEqual(s["seats"], [{"answer_epoch": 195, "seals_seen": 1}])
        self.assertEqual(s["tags"], [])

    def test_recovery_backlog_tags(self):
        prev = {"outcome": "failed"}
        r = poa.seat_log_row(200, seats_body([188, 191, 192, 193]), 194, CLOSE_TS, CLOSE_TS + 720, prev)
        self.assertEqual(r["tags"], ["recovery", "backlog"])

    def test_unknown_close(self):
        r = poa.seat_log_row(200, seats_body([195]), None, None, CLOSE_TS)
        self.assertIsNone(r["minutes_since_close"])


class SeatLogSummary(unittest.TestCase):
    def test_buckets_and_bounds(self):
        rows = [
            {"outcome": "failed", "minutes_since_close": 5},
            {"outcome": "failed", "minutes_since_close": 30},
            {"outcome": "seats", "minutes_since_close": 45, "tags": ["recovery", "backlog"]},
            {"outcome": "empty", "minutes_since_close": 90},
            {"outcome": "empty", "minutes_since_close": 200},
            {"outcome": "failed", "minutes_since_close": 300},
            {"outcome": "empty", "minutes_since_close": 400},
            {"outcome": "empty", "minutes_since_close": None},
            "junk",
        ]
        s = poa.seat_log_summary(rows)
        self.assertEqual((s["reads"], s["seats"], s["empty"], s["failed"]), (8, 1, 4, 3))
        self.assertEqual(s["seat_pulls_bound"], {"lower": 1, "upper": 4})
        b = {x["bucket"]: x for x in s["by_minutes_since_close"]}
        self.assertEqual(b["0-59"]["failed"], 2)
        self.assertAlmostEqual(b["0-59"]["failed_rate"], 0.667, places=3)
        self.assertIn("360+", b)
        self.assertIn("unknown", b)
        self.assertEqual(s["recovery_backlog_pulls"], 1)

    def test_empty_log(self):
        self.assertFalse(poa.seat_log_summary([])["ok"])


class SeatCheckCommand(unittest.TestCase):
    def run_cmd(self, **kw):
        ns = argparse.Namespace(address=ADDR, keyed=False, quiet=False, log="", summary="")
        ns.__dict__.update(kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                poa.cmd_seat_check(ns)
            except SystemExit as e:
                return buf.getvalue(), e.code
        return buf.getvalue(), 0

    def test_log_then_summary(self):
        d = pathlib.Path(tempfile.mkdtemp())
        log = d / "pulls.jsonl"
        responses = [(None, None), (200, seats_body([188, 193])), (200, {"has_seat": False, "assignments": []})]
        times = iter([CLOSE_TS + 13 * 60, CLOSE_TS + 25 * 60, CLOSE_TS + 130 * 60])
        state = d / "seat-check.json"
        with mock.patch.object(poa, "http_request", side_effect=no_net), \
             mock.patch.object(poa, "SEAT_CHECK_STATE", state), \
             mock.patch.object(poa, "read_epochs", side_effect=lambda **k: epochs()), \
             mock.patch.object(poa, "_keyless_assignments", side_effect=lambda *a, **k: responses.pop(0)), \
             mock.patch.object(poa.time, "time", side_effect=lambda: next(times)):
            out1, c1 = self.run_cmd(log=str(log))
            out2, c2 = self.run_cmd(log=str(log))
            out3, c3 = self.run_cmd(log=str(log))
        self.assertEqual(c1, 2)  # failed pull still exits 2 but is logged
        rows = [json.loads(x) for x in log.read_text().splitlines()]
        self.assertEqual([r["outcome"] for r in rows], ["failed", "seats", "empty"])
        self.assertEqual(rows[1]["tags"], ["recovery", "backlog"])
        self.assertEqual(rows[0]["minutes_since_close"], 13.0)
        for o in (out1, out2, out3, log.read_text()):
            self.assertNotIn(ADDR, o)
            self.assertNotIn("pk_test_fake", o)
        with mock.patch.object(poa, "http_request", side_effect=no_net), \
             mock.patch.object(poa, "_keyless_assignments", side_effect=no_net), \
             mock.patch.object(poa, "read_epochs", side_effect=no_net):
            out, code = self.run_cmd(summary=str(log), address="")
        s = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(s["seat_pulls_bound"], {"lower": 1, "upper": 2})
        self.assertEqual(s["recovery_pulls"], 1)

    def test_epochs_failure_keeps_none(self):
        d = pathlib.Path(tempfile.mkdtemp())
        log = d / "p.jsonl"
        with mock.patch.object(poa, "http_request", side_effect=no_net), \
             mock.patch.object(poa, "SEAT_CHECK_STATE", d / "s.json"), \
             mock.patch.object(poa, "read_epochs", side_effect=RuntimeError("timeout")), \
             mock.patch.object(poa, "_keyless_assignments", return_value=(200, seats_body([195]))):
            self.run_cmd(log=str(log))
        row = json.loads(log.read_text().strip())
        self.assertIsNone(row["minutes_since_close"])
        self.assertEqual(row["outcome"], "seats")

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.43")


if __name__ == "__main__":
    unittest.main()
