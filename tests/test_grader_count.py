"""Mocked tests for poa grader-count (SUGGESTIONS #264).
No network, no real key: http_request is replaced by canned responses in every test.
Run: python3 -m unittest tests/test_grader_count.py"""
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
spec = importlib.util.spec_from_file_location("poa_gc", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

def close(n, served=None, sealed=None, juries=None):
    return {"epoch": n, "basis": {
        "graders_served": {"DUMMY-A": 2, "DUMMY-B": 1} if served is None else served,
        "seal_load": {"DUMMY-A": 3, "DUMMY-C": 1} if sealed is None else sealed,
        "settled": [{"answer": f"dummy-{i}", "passed": True,
                     "jury": [{"grader": g, "aligned": True} for g in j]}
                    for i, j in enumerate([["DUMMY-A", "DUMMY-C"], ["DUMMY-C", "DUMMY-D"], []] if juries is None else juries)],
    }}


def fixture():
    return [
        close(99, served={"DUMMY-A": 1}, sealed={}, juries=[]),
        close(100),
        close(101, served={}, sealed={"DUMMY-A": 1}, juries=[["DUMMY-A"]]),
        close(102, served={"DUMMY-A": 4, "DUMMY-B": 4}, sealed={"DUMMY-A": 1, "DUMMY-B": 1},
              juries=[["DUMMY-A", "DUMMY-B"]]),
    ]


def no_net(*a, **kw):
    raise AssertionError("test reached an unmocked network path")


class TestGraderCount(unittest.TestCase):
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
        with mock.patch.object(sys, "argv", ["poa.py", "grader-count", *args]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                poa.main()
            except SystemExit as e:
                got = e.code or 0
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def js(self, *args, code=0):
        out = self.cli(*args, "--json", code=code)
        return json.loads(out)

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.56")
        self.assertEqual(poa.GRADER_COUNT_VERSION, "gc-1")

    def test_distinct_counts_totals_and_differences(self):
        r = self.js("--close", "100")
        c = r["closes"][0]
        self.assertEqual(c["graders_served"], {"distinct": 2, "total": 3, "n_eff": 1.8})
        self.assertEqual(c["seal_load"], {"distinct": 2, "total": 4, "n_eff": 1.6})
        self.assertEqual(c["settled_jury"], {"distinct": 3, "total": 4, "n_eff": 2.7})
        self.assertEqual(c["jury_to_served"], 1.5)
        self.assertEqual(c["differences"], {
            "jury_not_served": 2, "served_not_jury": 1,
            "jury_not_seal_load": 1, "seal_load_not_jury": 0})
        self.assertEqual([p for p, _ in self.calls], ["/api/epochs", "/api/epochs/100"])
        self.assertFalse(self.calls[-1][1])

    def test_default_is_newest_and_keyless(self):
        r = self.js()
        self.assertEqual([c["close"] for c in r["closes"]], [102])
        self.assertIsNone(r["trend"])
        self.assertEqual(set(r["labels"]), {"graders_served", "seal_load", "settled_jury", "jury_to_served"})

    def test_range_and_trend(self):
        r = self.js("--range", "E99..E102")
        self.assertEqual([c["close"] for c in r["closes"]], [99, 100, 101, 102])
        self.assertEqual(r["closes"][0]["settled_jury"]["distinct"], 0)
        self.assertEqual(r["closes"][0]["jury_to_served"], 0)
        self.assertIsNone(r["closes"][2]["jury_to_served"])
        self.assertEqual(r["closes"][1]["change_from_previous"],
                         {"graders_served": 1, "seal_load": 2, "settled_jury": 3})
        self.assertEqual(r["trend"], {"from_close": 99, "to_close": 102, "graders_served": 1,
                                      "seal_load": 2, "settled_jury": 2, "jury_to_served": 1.0})
        last = self.js("--last", "2")
        self.assertEqual([c["close"] for c in last["closes"]], [101, 102])

    def test_missing_data_is_unknown_not_zero(self):
        rec = close(100)
        del rec["basis"]["graders_served"]
        rec["basis"]["seal_load"] = "unknown"
        del rec["basis"]["settled"]
        f = self.save("missing.json", rec)
        c = self.js("--file", f)["closes"][0]
        for k in ("graders_served", "seal_load", "settled_jury"):
            self.assertIsNone(c[k]["distinct"])
        self.assertIsNone(c["jury_to_served"])
        self.assertTrue(all(v is None for v in c["differences"].values()))
        self.assertEqual(len(c["warnings"]), 3)
        self.assertIn("warning:", self.cli("--file", f))
        self.assertEqual(self.calls, [])

    def test_malformed_counts_and_jury(self):
        rec = close(100, served={"DUMMY-A": True}, sealed={"DUMMY-A": -1})
        rec["basis"]["settled"].append({"jury": [{"grader": None}]})
        c = poa.grader_count_close(rec)
        self.assertEqual(c["graders_served"], {"distinct": 1, "total": None, "n_eff": None})
        self.assertIsNone(c["seal_load"]["distinct"])
        self.assertIsNone(c["settled_jury"]["distinct"])
        zero = poa.grader_count_close(close(100, sealed={"DUMMY-A": 0, "DUMMY-B": 2}))
        self.assertEqual(zero["seal_load"]["distinct"], 1)
        self.assertIsNone(poa.grader_count_close({"epoch": 1})["settled_jury"]["distinct"])

    def test_text_output_is_labeled_and_has_no_addresses(self):
        single = self.cli("--close", "100")
        multi = self.cli("--last", "3")
        lines = self.cli("--last", "3", "--line").splitlines()
        data = self.cli("--last", "4", "--json")
        for label in poa.GRADER_COUNT_LABELS.values():
            self.assertIn(label, single)
            self.assertIn(label, multi)
        self.assertIn("change E100 -> E102", multi)
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "grader-count E100: graders_served=2 sealing_graders=2 "
                                   "settled_jury_graders=3 jury_to_served=1.50")
        for out in (single, multi, data, *lines):
            self.assertNotIn("DUMMY-", out)

    def test_offline_files_and_legacy(self):
        f1 = self.save("a.json", self.data[:2])
        f2 = self.save("b.json", {"epochs": self.data[2:]})
        r = self.js("--file", f1, f2, "--range", "99..102")
        self.assertEqual(len(r["closes"]), 4)
        self.assertEqual(self.calls, [])
        dup = self.js("--file", f1, f1, code=2)
        self.assertIn("duplicate", dup["error"])
        self.legacy = True
        legacy = self.js("--range", "99..102")
        self.assertEqual(legacy, r)

    def test_invalid_selections(self):
        for args in (("--last", "0"), ("--last", "31"), ("--range", "102..100"),
                     ("--range", "bad"), ("--close", "-1"), ("--range", "1..100")):
            self.assertFalse(self.js(*args, code=2)["ok"], args)
        self.assertEqual(self.calls, [])
        self.cli("--close", "100", "--last", "2", code=2)
        self.assertIn("missing closes: E103", self.js("--close", "103", code=2)["error"])
        self.drop = 101
        self.calls.clear()
        self.assertIn("missing closes: E101", self.js("--range", "100..102", code=2)["error"])
        self.assertEqual([p for p, _ in self.calls], ["/api/epochs"])

    def test_hash_mismatch_and_http_errors(self):
        self.tamper = 100
        self.assertIn("does not match", self.js("--close", "100", code=2)["error"])
        self.tamper = None
        self.http_error = 404
        self.assertFalse(self.js("--close", "100", code=2)["ok"])

    def test_empty_index(self):
        self.data = []
        self.assertFalse(self.js(code=2)["ok"])


if __name__ == "__main__":
    unittest.main()
