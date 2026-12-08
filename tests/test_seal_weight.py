"""Mocked tests for SUGGESTIONS.md #220 (`poa.py seal-weight`): seal_load per close, implied dealing weight, flip flags and
the backlog/fresh split from a local close-pull log (no network, dummy key).
Run: python3 -m unittest tests/test_seal_weight.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_sw", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"  # dummy, not a real address
OTHER = "poa1OTHERXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"


def close(n, mine=None, other=3, with_map=True):
    b = {}
    if with_map:
        b["seal_load"] = {OTHER: other}
        if mine is not None:
            b["seal_load"][ME] = mine
    return {"epoch": n, "basis": b}


def eps():
    # seals: 5, 22 (up), 1 (down), 0 (clean zero, no entry), 40, absent map
    return {"epochs": [close(10, 5), close(11, 22), close(12, 1), close(13, None), close(14, 40),
                       close(15, with_map=False)]}


class SealWeightTests(unittest.TestCase):
    def test_weight_formula(self):
        self.assertEqual(poa.seal_weight_of(0), 1000)
        self.assertEqual(poa.seal_weight_of(4), 200)
        self.assertEqual(poa.seal_weight_of(22), 43)
        self.assertEqual(poa.seal_weight_of(5000), 1)
        self.assertEqual(poa.seal_weight_of(9, num=100), 10)

    def test_series_bands_and_flips(self):
        r = poa.seal_weight_report(eps(), ME, last=6)
        self.assertTrue(r["ok"])
        got = [(x["close"], x["seals"], x["band"], x["flip"]) for x in r["rows"]]
        self.assertEqual(got, [(10, 5, "thin", ""), (11, 22, "high", "up"), (12, 1, "thin", "down"),
                               (13, 0, "zero", ""), (14, 40, "high", "up"), (15, None, "n/a", "")])
        self.assertEqual(r["rows"][4]["implied_weight"], 24)
        self.assertEqual(r["rows"][3]["implied_weight"], 1000)
        self.assertIsNone(r["rows"][5]["implied_weight"])
        self.assertEqual(r["flips"], 3)
        self.assertEqual(r["measured"], 5)
        self.assertIsNone(r["next_weight"])  # newest close has no seal_load map

    def test_next_weight_when_newest_measured(self):
        r = poa.seal_weight_report({"epochs": [close(1, 3), close(2, 9)]}, ME)
        self.assertEqual(r["next_weight"], 100)

    def test_dict_value_and_bad_values(self):
        e = {"epochs": [{"epoch": 1, "basis": {"seal_load": {ME: {"seals": 7}}}},
                        {"epoch": 2, "basis": {"seal_load": {ME: -3}}}]}
        r = poa.seal_weight_report(e, ME)
        self.assertEqual(r["rows"][0]["seals"], 7)
        self.assertIsNone(r["rows"][1]["seals"])  # a negative count is not a count

    def test_last_limits_rows(self):
        r = poa.seal_weight_report(eps(), ME, last=2)
        self.assertEqual([x["close"] for x in r["rows"]], [14, 15])

    def test_backlog_split_picks_fullest_pull_and_maps_open_epoch(self):
        pulls = [{"close_epoch": 10, "open_epoch": 11, "rows": 5, "backlog_rows": 1, "fresh_rows": 4},
                 {"close_epoch": 10, "open_epoch": 11, "rows": 22, "backlog_rows": 20, "fresh_rows": 2},
                 {"close_epoch": 11, "rows": 4, "backlog_rows": 0, "fresh_rows": 4},   # no open_epoch -> close 12
                 {"close_epoch": 12, "open_epoch": 13, "http": 500, "outcome": "error"},
                 "junk"]
        r = poa.seal_weight_report(eps(), ME, pull_rows=pulls, last=6)
        by = {x["close"]: x for x in r["rows"]}
        self.assertEqual((by[11]["dealt_rows"], by[11]["backlog_rows"], by[11]["fresh_rows"]), (22, 20, 2))
        self.assertEqual(by[11]["backlog_share"], 0.909)
        self.assertEqual((by[12]["backlog_rows"], by[12]["fresh_rows"], by[12]["backlog_share"]), (0, 4, 0.0))
        self.assertIsNone(by[13]["backlog_rows"])
        self.assertIsNone(by[10]["backlog_rows"])
        self.assertEqual(r["split_closes"], 2)

    def test_errors(self):
        self.assertFalse(poa.seal_weight_report({"epochs": []}, ME)["ok"])
        self.assertFalse(poa.seal_weight_report(eps(), "")["ok"])

    def test_output_never_has_address_or_key(self):
        r = poa.seal_weight_report(eps(), ME, last=6)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            poa.print_seal_weight(r)
        text = buf.getvalue() + json.dumps(r)
        self.assertNotIn(ME, text)
        self.assertNotIn("pk_test_fake", text)
        self.assertIn("backlog/fresh split needs your own close-pull log", text)

    def test_read_pull_log(self):
        d = pathlib.Path(tempfile.mkdtemp())
        f = d / "close-pull.jsonl"
        f.write_text('{"close_epoch": 3, "rows": 2}\nnot json\n[1]\n{"rows": 1}\n')
        self.assertEqual(len(poa.read_pull_log(f)), 2)
        self.assertEqual(poa.read_pull_log(d / "missing.jsonl"), [])

    def _run(self, ns, epochs_res):
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=lambda m, p, **k: epochs_res if p == "/api/epochs" else {}), \
             mock.patch.object(poa, "http_request", side_effect=AssertionError("network")), \
             contextlib.redirect_stdout(out):
            poa.cmd_seal_weight(ns)
        return out.getvalue()

    def test_cmd_json_reads_pull_log_and_sends_no_key(self):
        d = pathlib.Path(tempfile.mkdtemp())
        f = d / "p.jsonl"
        f.write_text(json.dumps({"close_epoch": 10, "open_epoch": 11, "rows": 3, "backlog_rows": 2, "fresh_rows": 1}) + "\n")
        ns = argparse.Namespace(address=ME, closes=6, pull_log=str(f), weight_num=1000, json=True, timeout=5)
        calls = []
        real = lambda m, p, **k: (calls.append((p, k.get("need_key"))), eps() if p == "/api/epochs" else {})[1]
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=real), \
             mock.patch.object(poa, "http_request", side_effect=AssertionError("network")), contextlib.redirect_stdout(out):
            poa.cmd_seal_weight(ns)
        res = json.loads(out.getvalue())
        self.assertEqual(res["split_closes"], 1)
        self.assertTrue(all(nk is False for _, nk in calls))
        self.assertNotIn(ME, out.getvalue())

    def test_cmd_text_and_custom_weight_num(self):
        ns = argparse.Namespace(address=ME, closes=3, pull_log="/nonexistent/x.jsonl", weight_num=100, json=False, timeout=5)
        text = self._run(ns, eps())
        self.assertIn("floor(100 / (1 + seals))", text)
        self.assertIn("flips:", text)

    def test_cmd_error_exits_2(self):
        ns = argparse.Namespace(address=ME, closes=3, pull_log="", weight_num=1000, json=False, timeout=5)
        with self.assertRaises(SystemExit) as cm:
            self._run(ns, {"epochs": []})
        self.assertEqual(cm.exception.code, 2)

    def test_cmd_api_failure_exits_2(self):
        ns = argparse.Namespace(address=ME, closes=3, pull_log="", weight_num=1000, json=True, timeout=5)
        with mock.patch.object(poa, "api_call", side_effect=OSError("boom")), contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaises(SystemExit) as cm:
            poa.cmd_seal_weight(ns)
        self.assertEqual(cm.exception.code, 2)

    def test_parser_registers_command(self):
        src = pathlib.Path(poa.__file__).read_text()
        self.assertIn('sub.add_parser("seal-weight"', src)
        self.assertIn('args.command == "seal-weight"', src)

    def test_never_touches_grade_or_vote_paths(self):
        src = pathlib.Path(poa.__file__).read_text()
        body = src[src.index("def seal_weight_report"):src.index("# intake-recount: re-derive")]
        for word in ("submit_grade", "/api/hosted", "X-Api-Key", "need_key=True", "POST"):
            self.assertNotIn(word, body)

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.40")


if __name__ == "__main__":
    unittest.main()
