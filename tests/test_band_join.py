"""Mocked tests for SUGGESTIONS.md #230: band-join score-band self-join (no network, dummy key).
Run: python3 -m unittest tests/test_band_join.py"""
import argparse, contextlib, hashlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_bj", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ADDR = "poa1TestAddressXyz98765432Zabc"
TX = lambda i: f"{i:064x}"


def no_net(*a, **k):
    raise AssertionError("network call attempted")


def jury(n_pass_votes, n_fail_votes, outcome):
    # aligned = vote matches the outcome
    return ([{"grader": f"g{i}", "aligned": outcome == "passed"} for i in range(n_pass_votes)]
            + [{"grader": f"f{i}", "aligned": outcome == "failed"} for i in range(n_fail_votes)])


def closes():
    e195 = {"epoch": 195, "basis": {
        "pending": {TX(9): {"since": 190, "grades": [{"grader": ADDR, "score": 1, "ts": 1}, {"grader": "x", "score": 2, "ts": 2}]}},
        "settled": [
            {"answer": TX(1), "passed": True, "jury": jury(4, 0, "passed")},
            {"answer": TX(2), "passed": False, "jury": jury(1, 3, "failed")},
            {"answer": TX(50), "passed": True, "jury": jury(3, 1, "passed")},
        ]}}
    e196 = {"epoch": 196, "basis": {
        "pending": {},
        "settled": [
            {"answer": TX(3), "passed": True, "jury": jury(3, 1, "passed")},     # our solo 1 -> passed
            {"answer": TX(4), "passed": False, "jury": jury(2, 2, "failed")},    # our co-flagged 0 -> failed
            {"answer": TX(5), "passed": False, "expired": True, "jury": []},     # expired, never a fail
            {"answer": TX(9), "passed": False, "jury": jury(2, 2, "failed")},
            {"answer": TX(51), "passed": False, "jury": jury(0, 4, "failed")},
        ]}}
    return [e195, e196]


LOG = """txid,score,reason
{t1},3,good
{t2},0,template
{t3},1,template
0x{t4},0,template
{t5},2,
{t6},2,
not-a-txid,2
{t7},7
""".format(t1=TX(1), t2=TX(2), t3=TX(3), t4=TX(4), t5=TX(5), t6=TX(6), t7=TX(7))


class Parse(unittest.TestCase):
    def test_header_bad_lines_and_0x(self):
        p = poa.band_log_parse(LOG)
        self.assertEqual(len(p["rows"]), 6)
        self.assertEqual(p["skipped"], 2)   # bad txid, score 7; header not counted
        self.assertEqual(p["rows"][TX(4)], {"score": 0, "reason": "template"})
        self.assertIsNone(p["rows"][TX(5)]["reason"])

    def test_regrade_keeps_last(self):
        p = poa.band_log_parse(f"{TX(1)},1\n{TX(1)},3\n")
        self.assertEqual((p["rows"][TX(1)]["score"], p["duplicates"]), (3, 1))


class Join(unittest.TestCase):
    def setUp(self):
        self.r = poa.band_join(poa.band_log_parse(LOG)["rows"], closes(), by_reason=True)

    def test_bands(self):
        b = self.r["bands"]
        self.assertEqual((b["0"]["rows"], b["0"]["failed"], b["0"]["fail_rate"]), (2, 2, 1.0))
        self.assertEqual((b["1"]["passed"], b["1"]["fail_rate"]), (1, 0.0))
        self.assertEqual((b["2"]["expired"], b["2"]["not_settled"], b["2"]["fail_rate"]), (1, 1, None))
        self.assertEqual(b["3"]["passed"], 1)
        self.assertEqual(self.r["joined"], 5)

    def test_network_and_gap(self):
        n = self.r["network"]
        self.assertEqual((n["rows"], n["passed"], n["failed"], n["expired"]), (8, 3, 4, 1))
        self.assertAlmostEqual(n["fail_rate"], round(4 / 7, 4))
        self.assertEqual(self.r["bands"]["0"]["vs_network_pts"], round((1.0 - round(4 / 7, 4)) * 100, 1))

    def test_coflag(self):
        c = self.r["reject_bands_coflag"]
        self.assertEqual((c["0"]["co_flagged"], c["0"]["co_flagged_failed"]), (2, 2))
        self.assertEqual((c["1"]["solo"], c["1"]["solo_failed"], c["1"]["solo_fail_rate"]), (1, 0, 0.0))

    def test_by_reason_and_no_ids(self):
        self.assertEqual(self.r["by_reason"]["template"]["0"]["failed"], 2)
        blob = json.dumps(self.r)
        self.assertNotIn(TX(1), blob)
        self.assertNotIn(ADDR, blob)

    def test_pending_fallback(self):
        s = poa.band_pending_scores(closes(), ADDR)
        self.assertEqual(s, {TX(9): {"score": 1, "reason": None}})
        r = poa.band_join(s, closes(), source="pending")
        self.assertIn("bias", r)
        self.assertEqual(r["bands"]["1"]["failed"], 1)

    def test_no_basis(self):
        self.assertFalse(poa.band_join({}, [{"epoch": 1}])["ok"])


def args(**kw):
    base = dict(log=None, start=None, end=None, range="", closes=6, from_pending=False, address="",
                by_reason=False, no_cache=False, json=True, timeout=5)
    base.update(kw)
    return argparse.Namespace(**base)


class Command(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.cache = mock.patch.object(poa, "CLOSE_BODY_CACHE_DIR", self.home / "close-cache")
        self.cache.start()
        self.raws = {c["epoch"]: json.dumps(c).encode() for c in closes()}
        self.index = {"v": 1, "closed_through": 196, "count": 2,
                      "epochs": [{"n": n, "sha256": hashlib.sha256(r).hexdigest()} for n, r in self.raws.items()]}
        self.calls = []

    def tearDown(self):
        self.cache.stop()

    def fake_http(self, method, url, data=None, headers=None, timeout=30, follow_redirects=True):
        self.assertEqual(method, "GET")
        self.assertFalse(follow_redirects)
        self.assertNotIn("X-Api-Key", headers or {})
        self.calls.append(url)
        n = int(url.rstrip("/").rsplit("/", 1)[1])
        return self.raws[n]

    def run_cmd(self, a):
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", return_value=self.index) as ac, \
             mock.patch.object(poa, "http_request", side_effect=self.fake_http), \
             contextlib.redirect_stdout(out):
            poa.cmd_band_join(a)
        for c in ac.call_args_list:
            self.assertFalse(c.kwargs.get("need_key", True))
        return out.getvalue()

    def test_log_range_and_cache(self):
        log = self.home / "grades.csv"
        log.write_text(LOG)
        r = json.loads(self.run_cmd(args(log=str(log), start="195", end="196")))
        self.assertEqual(r["closes"], [195, 196])
        self.assertEqual(r["bands"]["0"]["failed"], 2)
        self.assertEqual(r["log_skipped_lines"], 2)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue((self.home / "close-cache" / "close-196.json").is_file())
        self.run_cmd(args(log=str(log), range="195-196"))
        self.assertEqual(len(self.calls), 2)  # second run served from cache

    def test_default_newest_closes_text(self):
        log = self.home / "g.csv"
        log.write_text(LOG)
        out = self.run_cmd(args(log=str(log), closes=1, json=False))
        self.assertIn("E196-E196", out)
        self.assertNotIn(ADDR, out)
        self.assertNotIn("pk_test_fake", out)

    def test_from_pending_never_prints_address(self):
        out = self.run_cmd(args(from_pending=True, address=ADDR, range="195-196", json=False))
        self.assertIn("NOTE:", out)
        self.assertNotIn(ADDR, out)

    def test_bad_sha_is_unreadable(self):
        self.index["epochs"][1]["sha256"] = "0" * 64
        log = self.home / "g.csv"
        log.write_text(LOG)
        r = json.loads(self.run_cmd(args(log=str(log), range="195-196")))
        self.assertEqual(r["closes_unreadable"], [196])
        self.assertEqual(r["closes"], [195])

    def test_needs_log_or_pending(self):
        with mock.patch.object(poa, "api_call", side_effect=no_net), \
             mock.patch.object(poa, "http_request", side_effect=no_net), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                poa.cmd_band_join(args())
        self.assertEqual(cm.exception.code, 2)

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.47")


if __name__ == "__main__":
    unittest.main()
