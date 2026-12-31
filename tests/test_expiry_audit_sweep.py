"""Mocked tests for poa expiry-audit multi-close sweep (SUGGESTIONS #254).
No network, no real key: http_request is replaced by canned responses in every test.
Run: python3 -m unittest tests/test_expiry_audit_sweep.py"""
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import socket
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

_HOME = tempfile.mkdtemp()
os.environ.setdefault("POA_HOME", _HOME)
spec = importlib.util.spec_from_file_location("poa_eas", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

GRADER = "poa1DUMMYGRADERXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"


def tx(i):
    return f"{i:04x}" + "c" * 60


def pend(since, grades=0, panel=0):
    return {"kind": "short", "since": since, "panel": [GRADER] * panel,
            "grades": [{"grader": GRADER, "score": 2} for _ in range(grades)]}


def exp(i):
    return {"answer": tx(i), "expired": True, "passed": False, "jury": []}


def fixture():
    return [
        {"epoch": 99, "basis": {"settled": [], "pending": {
            tx(1): pend(84, 3),
            tx(2): pend(95, 2, 1),
            tx(3): pend(96, 0),
            tx(4): pend(99, 0),
            tx(5): pend(90, 1, 2),
        }}},
        {"epoch": 100, "basis": {"settled": [exp(1)], "pending": {
            tx(2): pend(95, 1, 1),   # decrease on a row that had a panel
            tx(3): pend(96, 0),
            tx(4): pend(99, 0),
            tx(5): pend(90, 2, 0),
        }}},
        {"epoch": 101, "basis": {"settled": [exp(5), exp(3), exp(77)], "pending": {
            tx(2): pend(95, 2, 0),
            tx(4): pend(99, 0),
        }}},
        {"epoch": 102, "basis": {"settled": [], "pending": {
            tx(2): pend(95, 2, 0),
            tx(4): pend(99, 0),
        }}},
    ]


def no_net(*a, **kw):
    raise AssertionError("test reached an unmocked network path")


class TestExpirySweep(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.data = fixture()
        self.calls = []
        self.bodies = {}
        self.tamper = None
        self.drop = None
        self.legacy = False
        self.http_error = None
        for target in (
            mock.patch.object(poa, "http_request", side_effect=self.fake_http),
            mock.patch.object(poa, "load_key", side_effect=AssertionError("must not load a key")),
            mock.patch.object(socket, "create_connection", side_effect=no_net),
            mock.patch.object(socket.socket, "connect", side_effect=no_net),
            mock.patch.object(poa.urllib.request, "urlopen", side_effect=no_net),
        ):
            target.start()
            self.addCleanup(target.stop)

    def fake_http(self, method, url, data=None, headers=None, timeout=30, follow_redirects=True):
        self.assertEqual(method, "GET")
        self.assertIsNone(data)
        self.assertNotIn("X-Api-Key", headers or {})
        self.assertTrue(url.startswith(poa.BASE_URL + "/"))
        path = url[len(poa.BASE_URL):]
        self.calls.append((path, follow_redirects))
        if path == "/api/params":
            return json.dumps({"grade_quorum": 4, "pending_ttl_epochs": 16}).encode()
        raw = {e["epoch"]: json.dumps(e).encode() for e in self.data}
        if path == "/api/epochs":
            if self.legacy:
                return json.dumps({"epochs": self.data}).encode()
            return json.dumps({"closed_through": 102, "epochs": [
                {"n": n, "sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
                for n, b in raw.items() if n != self.drop]}).encode()
        if path.startswith("/api/epochs/"):
            n = int(path.rsplit("/", 1)[1])
            if self.http_error:
                raise urllib.error.HTTPError(url, self.http_error, "err", {}, io.BytesIO(b"{}"))
            if n == self.tamper:
                return raw[n] + b" "
            return raw[n]
        raise AssertionError("unexpected path " + path)

    def save(self, name, obj):
        p = pathlib.Path(self.td.name) / name
        p.write_text(json.dumps(obj), encoding="utf-8")
        return str(p)

    def cli(self, *args, code=0):
        out = io.StringIO()
        got = 0
        with mock.patch.object(sys, "argv", ["poa.py", "expiry-audit", *args]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                poa.main()
            except SystemExit as e:
                got = e.code or 0
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def sweep(self, data=None, **kw):
        kw.setdefault("last", 3)
        return poa.expiry_sweep_report(self.data if data is None else data, **kw)

    def test_versions(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.56")
        self.assertEqual(poa.EXPIRY_SWEEP_VERSION, "ea-2")
        self.assertEqual(poa.EXPIRY_AUDIT_VERSION, "ea-1")

    def test_ttl_concentration_and_rescue_trend(self):
        r = self.sweep()
        self.assertTrue(r["ok"], r)
        a, b, c = r["closes"]
        self.assertEqual([x["close"] for x in r["closes"]], [100, 101, 102])
        t = a["ttl_cohorts"]
        self.assertEqual(t["by_since"], {"84": 1})
        self.assertEqual(t["dominant_share"], 1.0)
        self.assertTrue(t["single_cohort"])
        self.assertEqual(a["nominal_due"]["due"], 1)
        self.assertEqual(a["nominal_due"]["expired"], 1)
        t = b["ttl_cohorts"]
        self.assertEqual(t["by_since"], {"90": 1, "96": 1})
        self.assertEqual(t["unknown_cohort"], 1)
        self.assertFalse(t["single_cohort"])
        self.assertAlmostEqual(t["dominant_share"], round(1 / 3, 4))
        self.assertIsNone(c["ttl_cohorts"]["single_cohort"])
        self.assertIsNone(c["ttl_cohorts"]["dominant_share"])
        tr = r["summary"]["rescue_cost"]["all_expired_seals"]
        self.assertEqual(tr["series"], [1, 6, 0])
        self.assertEqual(tr["total"], 7)
        self.assertEqual(tr["change_first_to_last"], -1)
        self.assertEqual(b["rescue_cost_delta"]["all_expired_seals"], 5)
        self.assertIsNone(a["rescue_cost_delta"])
        self.assertFalse(r["summary"]["all_at_ttl"])

    def test_monotonicity_covers_rows_with_and_without_panels(self):
        d = self.data
        d[2]["basis"]["pending"][tx(2)]["grades"] = []
        r = self.sweep(d)
        m = r["closes"][0]["monotonicity"]
        self.assertEqual(m["carried_rows"], 4)
        self.assertEqual(m["decreases"], [{"answer": tx(2), "before": 2, "after": 1, "lost": 1}])
        self.assertEqual(m["increased"], 1)
        self.assertEqual(r["summary"]["row_decreases"], 2)
        self.assertEqual(r["summary"]["monotonicity"], "decreased")

    def test_unknown_grades_are_not_zero(self):
        d = self.data
        del d[1]["basis"]["pending"][tx(3)]["grades"]
        d[2]["basis"]["pending"][tx(4)] = {"kind": "appeal", "since": 99, "panel": 0}
        r = self.sweep(d)
        m = r["closes"][0]["monotonicity"]
        self.assertEqual(m["unknown"], 1)
        z = r["closes"][1]["zero_seal"]
        self.assertEqual(z["zero_grade_empty_panel"], 0)
        self.assertEqual(z["unknown_grades"], 1)
        # settled rows may omit fields; use explicit grades_banked when present
        row = {"panel": [], "since": 100, "grades_banked": 0}
        self.assertEqual(poa._ea_banked(row), 0)

    def test_aggregate_regression_separate_from_rows(self):
        d = [
            {"epoch": 10, "basis": {"settled": [], "pending": {tx(1): pend(5, 3), tx(2): pend(9, 1)}}},
            {"epoch": 11, "basis": {"settled": [{"answer": tx(1), "passed": True, "jury": [1, 2, 3, 4]}],
                                    "pending": {tx(2): pend(9, 1)}}},
        ]
        f = self.save("all.json", d)
        cf = self.save("c.json", [{"epoch": 10, "grades_banked": 4}, {"epoch": 11, "grades_banked": 1}])
        r = json.loads(self.cli("--last", "1", "--file", f, "--counter-file", cf, "--json"))
        m = r["closes"][0]["monotonicity"]
        self.assertEqual(m["status"], "ok")
        self.assertTrue(m["aggregate"]["regressed"])
        self.assertEqual(r["hosted_counter_check"][0]["classification"], "aggregate_only_no_row_decrease")

        cf2 = self.save("c2.json", {"epochs": [{"epoch": 99, "grades_banked": 6},
                                              {"epoch": 100, "grades_banked": 5},
                                              {"epoch": 101, "grades_banked": 7}]})
        f2 = self.save("f2.json", self.data)
        r = json.loads(self.cli("--range", "100..101", "--file", f2, "--counter-file", cf2, "--json"))
        self.assertEqual([h["classification"] for h in r["hosted_counter_check"]],
                         ["aggregate_and_rows_decreased", "no_decrease"])
        self.assertEqual(self.calls, [])

    def test_zero_seal_cohorts_by_age(self):
        r = self.sweep()
        z = r["closes"][0]["zero_seal"]
        self.assertEqual(z["pending_total"], 4)
        self.assertEqual(z["panel_empty"], 3)
        self.assertEqual(z["zero_grade_empty_panel"], 2)
        self.assertEqual(z["banked_empty_panel"], 1)
        self.assertEqual(z["cohorts"], [
            {"since": 99, "age": 1, "ttl_close": 115, "epochs_to_ttl": 15, "count": 1},
            {"since": 96, "age": 4, "ttl_close": 112, "epochs_to_ttl": 12, "count": 1},
        ])
        self.assertEqual(z["stalled_total"], 1)
        self.assertEqual(self.sweep(stalled_age=1)["closes"][0]["zero_seal"]["stalled_total"], 2)
        self.data[1]["basis"]["pending"][tx(8)] = pend(85, 0)
        self.data[1]["basis"]["pending"][tx(9)] = {"panel": [], "grades": []}
        z = self.sweep()["closes"][0]["zero_seal"]
        self.assertEqual(z["due_next_close"], 1)
        self.assertEqual(z["unknown_age"], 1)

    def test_missing_or_duplicate_closes_fail(self):
        d = [self.data[0], self.data[2], self.data[3]]
        r = self.sweep(d)
        self.assertFalse(r["ok"])
        self.assertIn("E100", r["error"])
        self.assertFalse(self.sweep(self.data + [copy.deepcopy(self.data[0])])["ok"])
        d = copy.deepcopy(self.data)
        del d[2]["basis"]["pending"]
        self.assertFalse(self.sweep(d)["ok"])

    def test_online_last_is_keyless_and_fetches_each_close_once(self):
        r = json.loads(self.cli("--last", "2", "--json"))
        self.assertEqual((r["start"], r["end"]), (101, 102))
        self.assertEqual([p for p, _ in self.calls],
                         ["/api/params", "/api/epochs", "/api/epochs/100", "/api/epochs/101", "/api/epochs/102"])
        for p, follow in self.calls:
            if p.startswith("/api/epochs/"):
                self.assertFalse(follow)

    def test_online_range_and_close(self):
        out = self.cli("--range", "E100..E101", "--line")
        self.assertEqual(len(out.strip().splitlines()), 2)
        self.assertIn("E100", out.splitlines()[0])
        r = json.loads(self.cli("--last", "1", "--close", "100", "--quorum", "4", "--ttl", "16", "--json"))
        self.assertEqual((r["start"], r["end"]), (100, 100))
        self.legacy = True
        r = json.loads(self.cli("--last", "3", "--json"))
        self.assertEqual(len(r["closes"]), 3)

    def test_online_errors_fail_closed(self):
        self.tamper = 101
        self.assertIn("sha256", self.cli("--last", "2", code=2))
        self.tamper = None
        self.drop = 101
        self.calls = []
        self.assertIn("E101", self.cli("--last", "2", code=2))
        self.assertFalse(any(p.startswith("/api/epochs/") for p, _ in self.calls))
        self.drop = None
        self.http_error = 302
        self.assertIn("HTTP Error 302", self.cli("--last", "1", code=2))

    def test_offline_files_text_default_and_privacy(self):
        paths = [self.save(f"e{e['epoch']}.json", e) for e in self.data]
        out = self.cli("--last", "3", "--stalled-age", "3", "--files", *paths)
        self.assertIn("expiry-audit sweep E100..E102", out)
        self.assertIn("DECREASED answer " + tx(2), out)
        self.assertIn("STALLED", out)
        self.assertNotIn(GRADER, out)
        j = self.cli("--range", "102..102", "--prev-file", paths[2], "--curr-file", paths[3], "--json")
        self.assertNotIn(GRADER, j)
        one = json.loads(self.cli("--prev-file", paths[0], "--curr-file", paths[1], "--json"))
        self.assertEqual(one["version"], "ea-1")
        self.assertEqual(one["close"], 100)
        self.assertEqual(self.calls, [])

    def test_invalid_arguments_make_no_requests(self):
        for args in (("--last", "0"), ("--last", "65"), ("--range", "5"), ("--range", "9..8"),
                     ("--range", "0..1"), ("--range", "100..101", "--close", "101"),
                     ("--last", "1", "--range", "100..101"), ("--stalled-age", "3"),
                     ("--last", "1", "--prev-file", "x"), ("--last", "1", "--ttl", "0")):
            with self.subTest(args=args):
                self.cli(*args, code=2)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
