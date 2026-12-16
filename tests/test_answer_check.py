"""Mocked tests for SUGGESTIONS.md #233: answer-check author-side self-similarity check (no network, dummy key).
Run: python3 -m unittest tests/test_answer_check.py"""
import argparse, contextlib, hashlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_ac", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ADDR = "poa1TestAddressXyz98765432Zabc"
OTHER = "poa1OtherAuthorQwe12345678Rst"
TX = lambda i: f"{i:064x}"

A1 = ("Rate limited identity bonds make every new agent lock a refundable stake in a vault and the network admits "
      "only a few agents per epoch so an attacker pays real capital and waits real time for each fake seat")
A2 = ("Graders should compare each answer with the author's own earlier answers because a fixed frame repeated "
      "across many epochs reads as a template even when the seed words change every round")
A3 = ("Time locked reputation means a new key earns weight only after many sealed epochs and slashing burns the "
      "bond when a cluster votes in lockstep which prices a sybil farm in months not minutes")
LOG = "\n".join([
    "2026-12-01T10:00:00+00:00\tchain=poa-mainnet-1\tepoch=180\twords=vault,nebula,dawn\t" + A1,
    "2026-12-02T10:00:00+00:00\tchain=poa-mainnet-1\tepoch=181",                     # no text: skipped
    "\ufeff2026-12-03T10:00:00+00:00\tchain=poa-mainnet-1\tepoch=185\twords=frame,round,seed\t" + A2,
    "2026-12-04T10:00:00+00:00\tchain=poa-mainnet-1\tepoch=193\twords=bond,cluster,months\t" + A3,
]) + "\n"


def no_net(*a, **k):
    raise AssertionError("network call attempted")


def jury(n_pass_votes, n_fail_votes, outcome):
    return ([{"grader": f"g{i}", "aligned": outcome == "passed"} for i in range(n_pass_votes)]
            + [{"grader": f"f{i}", "aligned": outcome == "failed"} for i in range(n_fail_votes)])


def closes():
    g = lambda *sc: [{"grader": f"j{i}", "score": s, "ts": 100 + i} for i, s in enumerate(sc)]
    return [
        {"epoch": 194, "basis": {"pending": {TX(1): {"since": 193, "grades": g(1, 2)},
                                             TX(2): {"since": 193, "grades": g(3)}},
                                 "settled": [{"answer": TX(9), "from": ADDR, "passed": True, "jury": jury(3, 0, "passed")}]}},
        {"epoch": 195, "basis": {"pending": {TX(1): {"since": 193, "grades": list(reversed(g(1, 2, 2)))}},
                                 "settled": [{"answer": TX(2), "from": OTHER, "passed": True, "jury": jury(3, 0, "passed")}]}},
        {"epoch": 196, "basis": {"pending": {},
                                 "settled": [{"answer": TX(1), "from": ADDR, "passed": False, "jury": jury(2, 3, "failed")}]}},
        {"epoch": 197, "basis": {"pending": {}, "settled": []}},
    ]


class Draft(unittest.TestCase):
    def setUp(self):
        self.f = pathlib.Path(tempfile.mkdtemp()) / "answers.log"
        self.f.write_text(LOG, encoding="utf-8")
        self.rows = poa.answer_log_rows(self.f)

    def test_log_parse(self):
        self.assertEqual([r["epoch"] for r in self.rows], [180, 185, 193])
        self.assertEqual(self.rows[0]["words"], ["vault", "nebula", "dawn"])
        self.assertTrue(self.rows[2]["text"].startswith("Time locked"))

    def test_resubmit_warns_with_epoch(self):
        r = poa.answer_check(A3, self.rows)
        self.assertTrue(r["warn"])
        self.assertEqual(r["prior_containment_5"], 1.0)
        self.assertEqual(r["containment_epoch"], 193)
        self.assertEqual(r["jaccard_epoch"], 193)
        self.assertEqual(r["band"], "near_copy")
        self.assertTrue(any(n.startswith("WARN") for n in r["notes"]))

    def test_seed_swap_still_caught(self):
        draft = A1.replace("vault", "harbor").replace("dawn", "ember")
        r = poa.answer_check(draft, self.rows, words=["harbor", "nebula", "ember"])
        self.assertGreaterEqual(r["prior_containment_5"], 0.8)
        self.assertEqual(r["containment_epoch"], 180)
        self.assertTrue(r["warn"])

    def test_fresh_draft_ok(self):
        r = poa.answer_check("Proof of personhood ceremonies cost an attacker a physical presence at a random "
                             "venue which no script can fake at scale over a weekend", self.rows)
        self.assertFalse(r["warn"])
        self.assertEqual(r["band"], "low")
        self.assertIsNone(r["containment_epoch"])

    def test_last_n_limits_priors(self):
        r = poa.answer_check(A1, self.rows, last=2)
        self.assertEqual(r["priors_n"], 2)
        self.assertFalse(r["warn"])   # E180 is outside the newest 2

    def test_no_priors_and_short(self):
        self.assertEqual(poa.answer_check(A1, [])["band"], "no_prior")
        self.assertEqual(poa.answer_check("too short", self.rows)["band"], "too_short")

    def test_partial_reuse_band(self):
        half = " ".join(A2.split()[:18]) + " and a new second half that talks about something else entirely today"
        r = poa.answer_check(half, self.rows)
        self.assertIn(r["band"], ("read_prior", "near_copy", "low"))
        self.assertGreater(r["prior_containment_5"], 0.3)


class Postmortem(unittest.TestCase):
    def test_banked_split_and_similarity(self):
        f = pathlib.Path(tempfile.mkdtemp()) / "answers.log"
        f.write_text(LOG + "2026-12-05T10:00:00+00:00\tchain=poa-mainnet-1\tepoch=199\twords=a,b,c\t" + A3 + "\n")
        r = poa.answer_postmortem(193, closes(), ADDR, log_rows=poa.answer_log_rows(f))
        self.assertEqual(len(r["rows"]), 1)
        x = r["rows"][0]
        self.assertEqual((x["outcome"], x["settled_close"], x["fail_votes"], x["pass_votes"]), ("failed", 196, 3, 2))
        self.assertEqual(x["banked"], [{"close": 194, "scores": [1, 2]}, {"close": 195, "scores": [1, 2, 2]}])
        self.assertEqual(r["own_settled_unconfirmed"], 1)          # TX(9) was never pending with since 193
        s = r["similarity"]
        self.assertEqual(s["priors_n"], 2)                         # only answers before E193, not the later E199 copy
        self.assertFalse(s["warn"])
        self.assertNotIn(ADDR, json.dumps(r))
        self.assertNotIn(TX(1), json.dumps(r))

    def test_other_authors_ignored_and_no_text(self):
        r = poa.answer_postmortem(193, closes(), OTHER, log_rows=[])
        self.assertEqual(r["rows"][0]["outcome"], "passed")
        self.assertIsNone(r["similarity"])
        self.assertIn("no E193 answer text", r["similarity_note"])

    def test_no_basis(self):
        self.assertFalse(poa.answer_postmortem(193, [{"epoch": 194}], ADDR)["ok"])


def args(**kw):
    base = dict(draft=None, postmortem=None, words="", last=30, log="", window=16, address="", no_cache=False,
                json=True, timeout=5)
    base.update(kw)
    return argparse.Namespace(**base)


class Command(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.log = self.home / "answers.log"
        self.log.write_text(LOG, encoding="utf-8")
        self.cache = mock.patch.object(poa, "CLOSE_BODY_CACHE_DIR", self.home / "close-cache")
        self.cache.start()
        self.raws = {c["epoch"]: json.dumps(c).encode() for c in closes()}
        self.raws[193] = json.dumps({"epoch": 193, "basis": {"pending": {}, "settled": []}}).encode()
        self.index = {"v": 1, "closed_through": 197, "count": 5,
                      "epochs": [{"n": n, "sha256": hashlib.sha256(r).hexdigest()} for n, r in self.raws.items()]}
        self.calls = []

    def tearDown(self):
        self.cache.stop()

    def fake_http(self, method, url, data=None, headers=None, timeout=30, follow_redirects=True):
        self.assertEqual(method, "GET")
        self.assertFalse(follow_redirects)
        self.assertNotIn("X-Api-Key", headers or {})
        self.assertNotIn("pk_test_fake", url)
        self.calls.append(url)
        return self.raws[int(url.rstrip("/").rsplit("/", 1)[1])]

    def run_cmd(self, a, net=True):
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", return_value=self.index if net else None,
                               side_effect=None if net else no_net) as ac, \
             mock.patch.object(poa, "http_request", side_effect=self.fake_http if net else no_net), \
             contextlib.redirect_stdout(out):
            poa.cmd_answer_check(a)
        for c in ac.call_args_list:
            self.assertFalse(c.kwargs.get("need_key", True))
        return out.getvalue()

    def test_draft_is_local_only(self):
        d = self.home / "draft.txt"
        d.write_text(A3)
        out = self.run_cmd(args(draft=str(d), log=str(self.log), json=False), net=False)
        self.assertIn("WARN", out)
        self.assertIn("E193", out)
        self.assertNotIn("pk_test_fake", out)

    def test_draft_json(self):
        d = self.home / "draft.txt"
        d.write_text(A2)
        r = json.loads(self.run_cmd(args(draft=str(d), log=str(self.log)), net=False))
        self.assertEqual(r["containment_epoch"], 185)
        self.assertTrue(r["read_only"])

    def test_postmortem_stops_at_settle_and_hides_ids(self):
        out = self.run_cmd(args(postmortem=193, address=ADDR, log=str(self.log), json=False))
        self.assertIn("FAILED at close E196, jury 3 fail / 2 pass", out)
        self.assertIn("banked at E195: 1, 2, 2", out)
        self.assertNotIn(ADDR, out)
        self.assertNotIn(TX(1), out)
        self.assertNotIn("pk_test_fake", out)
        self.assertEqual(len(self.calls), 4)          # 193..196; 197 not fetched once the row settled
        self.run_cmd(args(postmortem=193, address=ADDR, log=str(self.log)))
        self.assertEqual(len(self.calls), 4)          # second run served from cache

    def test_postmortem_needs_address(self):
        with mock.patch.object(poa, "local_address", return_value=""), \
             mock.patch.object(poa, "api_call", side_effect=no_net), \
             mock.patch.object(poa, "http_request", side_effect=no_net), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                poa.cmd_answer_check(args(postmortem=193))
        self.assertEqual(cm.exception.code, 2)

    def test_needs_draft(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                poa.cmd_answer_check(args(log=str(self.log)))

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.45")


if __name__ == "__main__":
    unittest.main()
