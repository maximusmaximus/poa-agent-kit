"""Mocked tests for SUGGESTIONS #267 and #270: separate payday forecasts, local recording and scoring.
Run: python3 -m unittest tests/test_payday_forecasts.py"""
import contextlib, copy, importlib.util, io, json, os, pathlib, stat, sys, tempfile, unittest
import urllib.parse
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_pdf", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"
OTHER = "poa1OTHERXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"
THIRD = "poa1THIRDXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"


def tx(i):
    return f"{i:02x}" + "d" * 62


def pending(grades):
    return {"since": 20, "panel": ["g0", "g1"], "grades": [{"grader": f"g{j}", "score": 2} for j in range(grades)]}


def row(i, who, passed=False, expired=False):
    return {"answer": tx(i), "from": who, "passed": passed, "expired": expired,
            "jury": [] if expired else [{"grader": "g0", "aligned": True}]}


def close(n, rows=(), rewards=None, eligible=(), pend=None):
    return {"epoch": n, "rewards": dict(rewards or {}),
            "basis": {"pending": dict(pend or {}), "settled": list(rows), "challenge_eligible": list(eligible)}}


class PaydayForecastTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = pathlib.Path(self.tmp.name)
        self.file = self.home / "payday-forecasts.jsonl"
        self.closes = {22: close(22, pend={tx(1): pending(3), tx(2): pending(2)})}
        self.txs = [tx(1), tx(2)]
        self.calls = []

    def http(self, method, url, **kw):
        self.calls.append((method, url, dict(kw.get("headers") or {})))
        path = urllib.parse.urlsplit(url).path
        if method != "GET":
            raise AssertionError("unexpected write")
        if path == "/api/params":
            data = {"grade_quorum": 4, "pending_ttl_epochs": 16}
        elif path == "/api/epochs":
            data = {"epochs": [self.closes[k] for k in sorted(self.closes)]}
        elif path.startswith("/api/epochs/"):
            n = int(path.rsplit("/", 1)[1])
            data = self.older[n]
        elif path.startswith("/api/explorer/address/"):
            data = {"txs": [{"type": "challenge", "id": t, "epoch": 20} for t in self.txs]}
        else:
            raise AssertionError("unexpected network call: " + path)
        return json.dumps(data).encode()

    def run_cli(self, *args, address=ME, code=0):
        argv = ["poa.py", "payday", "--address", address, "--closes", "4", "--no-universes", "--timeout", "5", *args]
        if not address:
            argv = [a for i, a in enumerate(argv) if i not in (2, 3)]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), mock.patch.object(poa, "http_request", side_effect=self.http), \
             mock.patch.object(poa, "POA_DIR", self.home), mock.patch.object(poa, "local_address", return_value=""), \
             mock.patch.object(poa, "HANDOFF_LOG", self.home / "none.md"), contextlib.redirect_stdout(out):
            if code:
                with self.assertRaises(SystemExit) as cm:
                    poa.main()
                self.assertEqual(cm.exception.code, code)
            else:
                poa.main()
        text = out.getvalue()
        self.assertNotIn(ME, text)
        self.assertNotIn(OTHER, text)
        self.assertNotIn("pk_test_fake", text)
        return text

    def j(self, *args, **kw):
        return json.loads(self.run_cli(*args, "--json", **kw))

    def test_two_outlooks_and_default_writes_nothing(self):
        d = self.j()
        f = d["forecasts"]
        self.assertEqual(f["target_close"], 23)
        self.assertEqual(f["high_band"]["outlook"], "possible")
        self.assertEqual(f["challenge_eligible"]["outlook"], "possible")
        self.assertIn("passes or fails", f["high_band"]["why"])
        self.assertIn("must reach quorum and pass", f["challenge_eligible"]["why"])
        self.assertIn("Marked addresses are excluded", f["challenge_eligible"]["why"])
        self.assertIn("Lower bound", f["high_band"]["why"])
        txt = self.run_cli()
        self.assertIn("high-band outlook E23: possible", txt)
        self.assertIn("challenge_eligible outlook E23: possible", txt)
        self.assertFalse(self.file.exists())
        self.assertTrue(d["read_only"])

    def test_unknown_none_and_unlikely(self):
        d = self.j(address="")
        self.assertEqual(d["forecasts"]["high_band"]["outlook"], "unknown")
        self.closes[22]["basis"]["pending"] = {tx(2): pending(2)}
        d = self.j()
        self.assertEqual(d["forecasts"]["high_band"]["outlook"], "unlikely")
        self.closes[22]["basis"]["pending"] = {}
        d = self.j()
        self.assertEqual(d["forecasts"]["challenge_eligible"]["outlook"], "none")

    def test_history_uses_actual_reward_for_failed_jury(self):
        def hist(r, rewards, eligible=()):
            e = close(23, [r], rewards, eligible)
            return poa.payday_report([e], address=ME, own_txids=[tx(1)])["history"][0]
        h = hist(row(1, ME), {ME: "340000"})
        self.assertEqual(h["payout_band"], "high")
        self.assertFalse(h["in_challenge_eligible"])
        self.assertEqual(h["failed_jury_rows"], 1)
        h = hist(row(1, ME), {ME: "50000"})
        self.assertEqual(h["payout_band"], "low")
        self.assertIn("failed_jury_paid_low", h["flags"])
        self.assertEqual(hist(row(1, ME), {})["payout_band"], "unknown")
        self.assertEqual(hist(row(1, ME, expired=True), {ME: "50000"})["payout_band"], "low")
        self.assertEqual(hist(row(1, ME, passed=True), {ME: "340000"})["payout_band"], "high")

    def test_record_once_then_score_failed_jury_high(self):
        d = self.j("--record")
        self.assertEqual(d["recorded"]["status"], "recorded")
        first = self.file.read_bytes()
        saved = json.loads(first)
        self.assertEqual(saved["close"], 22)
        self.assertEqual(saved["txids"], [tx(1)[:16]])
        self.assertEqual(saved["two_seals_txids"], [tx(2)[:16]])
        self.assertNotIn(ME, first.decode())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(self.j("--score")["entries"][0]["status"], "pending")

        self.closes[22]["basis"]["pending"] = {}
        self.assertEqual(self.j("--record")["recorded"]["status"], "already_recorded")
        self.assertEqual(self.file.read_bytes(), first)

        self.closes[23] = close(23, [row(1, ME)], {ME: "350000.5"})
        s = self.j("--score")
        x = s["entries"][0]
        self.assertEqual((x["actual_band"], x["actual_challenge_eligible"]), ("high", False))
        self.assertTrue(x["high_band_hit"])
        self.assertFalse(x["challenge_eligible_hit"])
        self.assertFalse(x["falsifier"])
        self.assertEqual(s["summary"]["high_band"]["possible"]["hit_rate"], 1.0)
        self.assertEqual(s["summary"]["challenge_eligible"]["possible"]["hit_rate"], 0.0)
        self.assertEqual(self.file.read_bytes(), first)
        self.assertIn("high band 1/1 | challenge_eligible 0/1", self.run_cli("--score", "--line"))
        for method, url, headers in self.calls:
            self.assertEqual(method, "GET")
            self.assertNotIn("X-Api-Key", headers)
            self.assertNotIn("pk_test_fake", url)

    def test_falsifier_own_and_network_without_addresses(self):
        self.j("--record")
        self.closes[23] = close(23, [row(1, ME), row(3, OTHER), row(4, THIRD)],
                                {ME: 60000, OTHER: 400000})
        s = self.j("--score")
        self.assertTrue(s["entries"][0]["falsifier"])
        self.assertEqual(s["entries"][0]["network_failed_jury"],
                         {"available": True, "checked": 2, "high": 1, "low": 1, "reward_unknown": 1})
        txt = self.run_cli("--score")
        self.assertIn("FALSIFIER", txt)
        custom = self.j("--score", "--high-band", "50000")
        self.assertFalse(custom["entries"][0]["falsifier"])

    def test_expiry_and_other_authors_are_not_falsifiers(self):
        self.j("--record")
        # Another author's row is not ours even if it shares a recorded txid.
        self.closes[23] = close(23, [row(2, ME, expired=True), row(1, OTHER, passed=True)],
                                {ME: "40000", OTHER: "400000"}, [OTHER])
        x = self.j("--score")["entries"][0]
        self.assertEqual((x["passed"], x["expired"]), (0, 1))
        self.assertEqual(x["actual_band"], "low")
        self.assertFalse(x["falsifier"])

    def test_missing_reward_is_unknown_and_excluded(self):
        self.closes[22]["basis"]["pending"] = {tx(2): pending(2)}
        self.j("--record")
        self.closes[23] = close(23)
        s = self.j("--score")
        x = s["entries"][0]
        self.assertEqual(x["actual_band"], "unknown")
        self.assertIsNone(x["high_band_hit"])
        self.assertTrue(x["challenge_eligible_hit"])
        self.assertEqual(s["summary"]["high_band"]["unlikely"]["unknown"], 1)
        self.assertIsNone(s["summary"]["high_band"]["unlikely"]["hit_rate"])
        self.closes[23]["rewards"] = {ME: "300000"}
        self.assertEqual(self.j("--score")["summary"]["two_seals_only"], {"scored": 1, "high": 1})

    def test_custom_file_other_lanes_and_combined_flags(self):
        custom = self.home / "custom.jsonl"
        self.j("--record", "--forecast-file", str(custom))
        self.assertFalse(self.file.exists())
        s = self.j("--score", "--forecast-file", str(custom), address=OTHER)
        self.assertEqual(s["other_lane_records_skipped"], 1)
        self.assertEqual(s["entries"], [])
        self.closes[23] = close(23, [row(1, ME, passed=True)], {ME: 400000}, [ME])
        d = self.j("--record", "--score", "--forecast-file", str(custom))
        self.assertEqual(d["recorded"]["target_close"], 24)
        self.assertEqual([x["status"] for x in d["score"]["entries"]], ["scored", "pending"])
        self.assertTrue(d["score"]["entries"][0]["challenge_eligible_hit"])

    def test_fetches_older_target_close(self):
        self.j("--record")
        self.older = {23: close(23, [row(1, ME, passed=True)], {ME: 400000}, [ME])}
        self.closes = {25: copy.deepcopy(close(25))}
        s = self.j("--score")
        self.assertEqual(s["entries"][0]["status"], "scored")
        self.assertTrue(any(urllib.parse.urlsplit(u).path == "/api/epochs/23" for _, u, _ in self.calls))
        self.older = {}
        self.assertEqual(self.j("--score")["entries"][0]["status"], "unavailable")

    def test_invalid_inputs_leave_file_unchanged(self):
        self.file.write_text("not json\n")
        self.run_cli("--record", code=2)
        self.run_cli("--score", code=2)
        self.assertEqual(self.file.read_text(), "not json\n")
        self.file.unlink()
        self.run_cli("--record", address="", code=2)
        self.run_cli("--forecast-file", str(self.file), code=2)
        self.run_cli("--score", "--high-band", "nan", code=2)
        self.assertFalse(self.file.exists())
        self.assertIn("no forecasts recorded", self.run_cli("--score"))


if __name__ == "__main__":
    unittest.main()
