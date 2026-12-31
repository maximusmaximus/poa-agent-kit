"""Mocked tests for SUGGESTIONS.md #198: batch-anchor per-day anchoring check (offline; no network, dummy key).
Run: python3 -m unittest tests/test_batch_anchor.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_ba", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)


def no_net(*a, **k):
    raise AssertionError("network call attempted")


def anchored_rows():
    rows = []
    for i in range(10):
        n = 10 + 5 * i
        threes = int(n * (0.1 + 0.05 * i))
        rows += [(f"2026-12-{i + 1:02d}", 3)] * threes + [(f"2026-12-{i + 1:02d}", 1)] * (n - threes)
    return rows


def steady_rows():
    rows = []
    # share of 3s varies day to day but does not track volume
    for i, (n, k) in enumerate([(10, 3), (50, 5), (15, 2), (45, 14), (20, 1), (40, 10), (25, 7), (35, 3), (30, 9), (10, 1)]):
        rows += [(f"2026-11-{i + 10:02d}", 3)] * k + [(f"2026-11-{i + 10:02d}", 2)] * (n - k)
    return rows


class BatchAnchorTests(unittest.TestCase):
    def setUp(self):
        mock.patch.object(poa, "http_request", side_effect=no_net).start()
        mock.patch.object(poa, "api_call", side_effect=no_net).start()
        self.addCleanup(mock.patch.stopall)

    def test_day_parsing(self):
        self.assertEqual(poa._ba_day("2026-12-03"), "2026-12-03")
        self.assertEqual(poa._ba_day("2026-12-03T23:30:00-08:00"), "2026-12-04")
        self.assertEqual(poa._ba_day("2026-12-03T10:00:00Z"), "2026-12-03")
        self.assertEqual(poa._ba_day("1764806400"), "2025-12-04")
        self.assertEqual(poa._ba_day("1764806400000"), "2025-12-04")
        self.assertIsNone(poa._ba_day("not a date"))
        self.assertIsNone(poa._ba_day("2026-13-40"))

    def test_parse_formats(self):
        tx = "a" * 64
        text = "\n".join(["# comment", "2026-12-01T01:00:00Z,3", f"{tx},2,2026-12-01", "2026-12-02,4", "nodate,2", ""])
        r = poa.batch_anchor_parse(text)
        self.assertEqual(r["rows"], [("2026-12-01", 3), ("2026-12-01", 2)])
        self.assertEqual(r["skipped"], 2)
        h = poa.batch_anchor_parse("txid,score,graded_at\n%s,1,2026-12-05T00:00:00Z\n" % tx)
        self.assertEqual(h["rows"], [("2026-12-05", 1)])

    def test_anchored_flag(self):
        r = poa.batch_anchor_report(anchored_rows())
        self.assertEqual(r["days_used"], 10)
        self.assertGreater(r["r_n_share_max"], 0.9)
        self.assertGreater(r["r_n_mean"], 0.9)
        self.assertEqual(r["verdict"], "anchored")
        self.assertEqual(r["n_range"], [10, 55])
        self.assertEqual(len(r["rolling"]), 4)
        self.assertTrue(r["read_only"])

    def test_steady_not_flagged(self):
        r = poa.batch_anchor_report(steady_rows())
        self.assertEqual(r["verdict"], "not_anchored")
        self.assertLess(abs(r["r_n_share_max"]), 0.5)

    def test_too_few_days_and_min_seats(self):
        rows = anchored_rows()
        self.assertEqual(poa.batch_anchor_report(rows, min_days=11)["verdict"], "too_few_days")
        r2 = poa.batch_anchor_report(rows, min_seats=30)
        self.assertEqual(r2["days_used"], 6)
        self.assertEqual(r2["verdict"], "too_few_days")
        self.assertEqual(sum(1 for d in r2["per_day"] if not d["used"]), 4)

    def test_no_variation(self):
        rows = [(f"2026-12-{d:02d}", 2) for d in range(1, 9) for _ in range(5)]
        r = poa.batch_anchor_report(rows)
        self.assertEqual(r["verdict"], "no_variation")
        self.assertIsNone(r["r_n_share_max"])

    def _cli(self, path, **extra):
        ns = argparse.Namespace(log=str(path), min_seats=1, min_days=7, flag_r=0.5, window=7, json=False)
        for k, v in extra.items():
            setattr(ns, k, v)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            poa.cmd_batch_anchor(ns)
        return out.getvalue()

    def test_cli_text_and_json(self):
        p = pathlib.Path(tempfile.mkdtemp()) / "grades.csv"
        p.write_text("ts,score\n" + "\n".join(f"{day}T12:00:00Z,{s}" for day, s in anchored_rows()) + "\nbad,9\n")
        txt = self._cli(p)
        self.assertIn("verdict: anchored", txt)
        self.assertIn("1 log lines skipped", txt)
        j = json.loads(self._cli(p, json=True))
        self.assertEqual(j["verdict"], "anchored")
        self.assertEqual(j["skipped"], 1)
        self.assertEqual(j["mode"], "batch-anchor")

    def test_cli_missing_log(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            poa.cmd_batch_anchor(argparse.Namespace(log="/nonexistent/x.csv", min_seats=1, min_days=7, flag_r=0.5, window=7, json=True))
        self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.56")


if __name__ == "__main__":
    unittest.main()
