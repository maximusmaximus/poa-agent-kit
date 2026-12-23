"""Mocked tests for SUGGESTIONS.md #234: answer-check --import / --from-ledger rebuilds your answer history from
the public ledger (no network: http_request and api_call are patched; dummy key; POA_HOME temp dir).
Run: python3 -m unittest tests/test_answer_import.py"""
import argparse, contextlib, hashlib, importlib.util, io, json, os, pathlib, stat, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_ai", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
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
LOG = "2026-12-04T10:00:00+00:00\tchain=poa-mainnet-1\tepoch=193\twords=bond,cluster,months\t" + A3 + "\n"


def no_net(*a, **k):
    raise AssertionError("network call attempted")


def closes():
    return [
        {"epoch": 194, "basis": {"pending": {}, "settled": [{"answer": TX(1), "from": ADDR, "passed": True, "jury": []},
                                                             {"answer": TX(7), "from": OTHER, "passed": True, "jury": []}]}},
        {"epoch": 195, "basis": {"pending": {}, "settled": [{"answer": TX(2), "from": ADDR, "passed": False, "jury": []}]}},
        {"epoch": 196, "basis": {"pending": {}, "settled": [{"answer": "0x" + TX(3).upper(), "from": ADDR, "passed": True, "jury": []}]}},
    ]


def txbody(epoch, text, frm=ADDR, typ="challenge"):
    return {"id": "x", "type": typ, "epoch": epoch, "body": {"type": typ, "epoch": epoch, "answer": text, "from": frm, "ts": 1000 + epoch}}


TXS = {TX(1): txbody(180, A1), TX(2): txbody(185, A2), TX(3): txbody(193, A3), TX(4): txbody(197, A2 + " plus a pending tail"),
       TX(5): txbody(196, "a transfer", typ="transfer")}
LISTING = {"txs": [{"id": TX(4), "type": "challenge", "epoch": 197, "ts": 2000},
                   {"id": TX(3), "type": "challenge", "epoch": 193, "ts": 1193},
                   {"id": TX(5), "type": "transfer", "epoch": 196}]}


class Pure(unittest.TestCase):
    def test_candidates_from_closes_and_listing(self):
        c = poa.ledger_answer_candidates(closes(), ADDR, LISTING)
        self.assertEqual(set(c), {TX(1), TX(2), TX(3), TX(4)})          # other author and transfer skipped
        self.assertEqual(sorted(c[TX(3)]["via"]), ["close", "listing"])  # deduped across sources, 0x/upper normalized
        self.assertEqual(c[TX(1)]["settled_close"], 194)

    def test_full_coverage_pass_needs_words(self):
        fetch = lambda tx: TXS.get(tx)
        words = {180: ["vault", "nebula", "dawn"], 185: ["frame", "round", "seed"], 193: ["bond", "cluster", "months"],
                 197: ["frame", "round", "seed"]}
        rep, rows, cache = poa.import_answer_history(ADDR, closes(), LISTING, fetch, {}, words)
        self.assertEqual(rep["found_complete"], "PASS")
        # #238: 4 found of the newest 30, two of them older than the E194-E196 close range, so "newest 30" is
        # not proven and the overall verdict is PARTIAL (tests/test_answer_coverage.py covers the PASS case)
        self.assertEqual((rep["verdict"], rep["newest_proven"]), ("PARTIAL", "PARTIAL"))
        self.assertEqual([r["epoch"] for r in rows], [180, 185, 193, 197])   # ledger order, oldest first
        self.assertEqual(rep["covered_epochs"], [180, 197])
        rep2, _, _ = poa.import_answer_history(ADDR, closes(), LISTING, fetch, {}, {193: ["bond", "cluster", "months"]})
        self.assertEqual(rep2["found_complete"], "PARTIAL")                  # missing seed words -> never PASS
        self.assertEqual(rep2["no_words_epochs"], [180, 185, 197])
        blob = json.dumps(rep)
        self.assertNotIn(ADDR, blob)
        for i in range(1, 6):
            self.assertNotIn(TX(i), blob)

    def test_budget_failure_and_unknown(self):
        rep, rows, _ = poa.import_answer_history(ADDR, closes(), LISTING, lambda tx: TXS.get(tx), {}, {}, budget=2)
        self.assertEqual((rep["verdict"], rep["fetched"], rep["not_fetched"]), ("PARTIAL", 2, 2))
        # newest first within the budget; a settled row's epoch is estimated as settled_close - 1 (an upper
        # bound) until its text is fetched, so the E185 row settled at E195 is read before the E193 one
        self.assertEqual([r["epoch"] for r in rows], [185, 197])
        rep, _, _ = poa.import_answer_history(ADDR, closes(), LISTING, lambda tx: {"error": "503", "status": 503}, {}, {})
        self.assertEqual((rep["verdict"], rep["fetch_failed"]), ("UNKNOWN", 4))

    def test_not_ours_is_cached_and_skipped(self):
        bad = dict(TXS); bad[TX(1)] = txbody(180, A1, frm=OTHER)
        rep, rows, cache = poa.import_answer_history(ADDR, closes(), None, lambda tx: bad.get(tx), {}, {}, listing_ok=False)
        self.assertEqual(rep["not_ours"], 1)
        self.assertTrue(cache[TX(1)]["not_ours"])
        self.assertEqual(rep["verdict"], "PARTIAL")                          # listing missing -> pending rows unknown
        calls = []
        rep, _, _ = poa.import_answer_history(ADDR, closes(), None, lambda tx: calls.append(tx) or bad.get(tx), cache, {})
        self.assertEqual(calls, [])                                         # everything served from the cache

    def test_strict_words_not_checked(self):
        rows = [{"epoch": 193, "words": [], "text": A3}]
        r = poa.answer_check(A3, rows, words=["bond", "cluster", "months"], strict_words=True)
        self.assertEqual(r["not_checked_epochs"], [193])
        self.assertIsNone(r["prior_containment_5"])
        self.assertEqual(r["band"], "not_checked")
        self.assertFalse(r["warn"])
        self.assertTrue(any("not checked" in n for n in r["notes"]))
        r = poa.answer_check(A3, [{"epoch": 193, "words": ["bond", "cluster", "months"], "text": A3}], strict_words=True)
        self.assertTrue(r["warn"])

    def test_merge_dedupes_and_fills_words(self):
        log = poa.answer_log_rows(self._log())
        led = [{"epoch": 180, "words": [], "text": A1, "src": "ledger"}, {"epoch": 193, "words": [], "text": A3, "src": "ledger"}]
        m = poa.merge_answer_priors(log, led)
        self.assertEqual([r["epoch"] for r in m], [180, 193])
        self.assertEqual(m[1]["words"], ["bond", "cluster", "months"])

    def _log(self):
        f = pathlib.Path(tempfile.mkdtemp()) / "answers.log"
        f.write_text(LOG, encoding="utf-8")
        return f


def args(**kw):
    base = dict(draft=None, postmortem=None, words="", last=30, log="", window=16, address=ADDR, no_cache=False,
                json=True, timeout=5, import_history=False, from_ledger=False, closes=30, budget=40, offline=False)
    base.update(kw)
    return argparse.Namespace(**base)


class Command(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.log = self.home / "answers.log"
        self.log.write_text(LOG, encoding="utf-8")
        self.patches = [mock.patch.object(poa, "CLOSE_BODY_CACHE_DIR", self.home / "close-cache"),
                        mock.patch.object(poa, "POA_DIR", self.home)]
        for p in self.patches:
            p.start()
        self.raws = {c["epoch"]: json.dumps(c).encode() for c in closes()}
        self.index = {"v": 1, "closed_through": 196, "count": 3,
                      "epochs": [{"n": n, "sha256": hashlib.sha256(r).hexdigest()} for n, r in self.raws.items()]}
        self.calls = []

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def fake_http(self, method, url, data=None, headers=None, timeout=30, follow_redirects=True):
        self.assertEqual(method, "GET")
        self.assertFalse(follow_redirects)
        self.assertNotIn("X-Api-Key", headers or {})
        self.assertNotIn("pk_test_fake", url)
        self.assertNotIn("pk_test_fake", json.dumps(headers or {}))
        self.calls.append(url)
        path = url.split("minepoa", 1)[-1]
        if "/api/explorer/address/" in url:
            return json.dumps(LISTING).encode()
        if "/api/explorer/tx/" in url:
            return json.dumps(TXS[url.rsplit("/", 1)[1]]).encode()
        return self.raws[int(path.rstrip("/").rsplit("/", 1)[1])]

    def run_cmd(self, a, net=True):
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", return_value=self.index if net else None,
                               side_effect=None if net else no_net) as ac, \
             mock.patch.object(poa, "http_request", side_effect=self.fake_http if net else no_net), \
             mock.patch.object(poa, "txlookup_slot", return_value=0.0), \
             contextlib.redirect_stdout(out):
            poa.cmd_answer_check(a)
        for c in ac.call_args_list:
            self.assertFalse(c.kwargs.get("need_key", True))
        return out.getvalue()

    def test_import_reports_and_caches(self):
        r = json.loads(self.run_cmd(args(import_history=True, log=str(self.log))))
        self.assertEqual(r["verdict"], "PARTIAL")                 # 180/185/197 seed words unknown
        self.assertEqual(r["with_text"], 4)
        self.assertEqual(r["fetched"], 4)
        n = len(self.calls)
        f = self.home / "answer-import-cache.json"
        self.assertTrue(f.is_file())
        self.assertEqual(stat.S_IMODE(f.stat().st_mode) & 0o077, 0)
        self.assertNotIn(ADDR, f.read_text())
        r = json.loads(self.run_cmd(args(import_history=True, log=str(self.log))))
        self.assertEqual(r["fetched"], 0)                         # texts served from the cache
        self.assertEqual(len(self.calls) - n, 1)                  # only /api/explorer/address (closes and texts cached)
        out = self.run_cmd(args(import_history=True, log=str(self.log), json=False))
        self.assertIn("PARTIAL", out)
        self.assertNotIn(ADDR, out)
        for i in range(1, 6):
            self.assertNotIn(TX(i), out)

    def test_draft_from_ledger_warns_on_hosted_lane(self):
        d = self.home / "draft.txt"
        d.write_text(A2)
        nolog = self.home / "none.log"                            # hosted lane: no local answer log at all
        r = json.loads(self.run_cmd(args(draft=str(d), from_ledger=True, log=str(nolog), words="frame,round,seed")))
        self.assertEqual(r["coverage"]["verdict"], "PARTIAL")
        self.assertIn(185, r["not_checked_epochs"])               # words unknown -> not checked, not clean
        self.assertGreaterEqual(r["jaccard_max"], 0.9)            # Jaccard still sees the resubmit
        out = self.run_cmd(args(draft=str(d), from_ledger=True, log=str(nolog), json=False))
        self.assertIn("not a clean result", out)
        self.assertNotIn(ADDR, out)

    def test_from_ledger_with_local_words_warns(self):
        d = self.home / "draft.txt"
        d.write_text(A3)
        r = json.loads(self.run_cmd(args(draft=str(d), from_ledger=True, log=str(self.log), words="bond,cluster,months")))
        self.assertTrue(r["warn"])
        self.assertEqual(r["containment_epoch"], 193)

    def test_offline_makes_no_request(self):
        self.run_cmd(args(import_history=True, log=str(self.log)))
        r = json.loads(self.run_cmd(args(import_history=True, offline=True, log=str(self.log)), net=False))
        self.assertTrue(r["offline"])
        self.assertEqual(r["fetched"], 0)
        self.assertEqual(r["with_text"], 4)

    def test_needs_address(self):
        with mock.patch.object(poa, "local_address", return_value=""), \
             mock.patch.object(poa, "api_call", side_effect=no_net), \
             mock.patch.object(poa, "http_request", side_effect=no_net), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                poa.cmd_answer_check(args(import_history=True, address=""))
        self.assertEqual(cm.exception.code, 2)

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.50")


if __name__ == "__main__":
    unittest.main()
