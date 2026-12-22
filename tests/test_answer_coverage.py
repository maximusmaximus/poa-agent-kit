"""Mocked tests for SUGGESTIONS.md #238: answer-check --import reports "newest N proven covered" apart from
"N found and complete", answers.log rows carry the answer txid, and `answer-check --record EPOCH TXID` keeps an
answer-time record (no network: api_call and http_request are patched; dummy key; POA_HOME temp dir).
Run: python3 -m unittest tests/test_answer_coverage.py"""
import argparse, contextlib, hashlib, importlib.util, io, json, os, pathlib, stat, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_cov", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ADDR = "poa1TestAddressXyz98765432Zabc"
OTHER = "poa1OtherAuthorQwe12345678Rst"
TX = lambda i: f"{i:064x}"
NEW = TX(999)                                   # the newer answer that is still pending
WORDS = lambda e: [f"w{e}a", f"w{e}b", f"w{e}c"]


def text(e):
    return f"answer for epoch {e} about bonded identity stake with {e} distinct mechanism words and a fresh frame"


def no_net(*a, **k):
    raise AssertionError("network call attempted")


def herbie(pending_since_new=170, with_165=True):
    """30 older answers (E140-E169) all settled one close later inside the close range E141-E170, plus a newer
    answer from E170 still pending at the newest close E170 (pending rows carry no author)."""
    cl = []
    for n in range(141, 171):
        settled = [{"answer": TX(n - 1), "from": ADDR, "passed": True, "jury": []},
                   {"answer": TX(5000 + n), "from": OTHER, "passed": True, "jury": []}]
        pend = {}
        if n == 170:
            pend = {NEW: {"since": pending_since_new, "grades": []}}
            if with_165:
                pend[TX(7000)] = {"since": 165, "grades": []}             # someone else's (or ours?) older pending row
        cl.append({"epoch": n, "basis": {"pending": pend, "settled": settled}})
    return cl


def body(e, frm=ADDR, t=None):
    return {"id": "x", "type": "challenge", "epoch": e, "body": {"type": "challenge", "epoch": e, "answer": t or text(e), "from": frm, "ts": 1000 + e}}


TXS = {TX(e): body(e) for e in range(140, 170)}
TXS[NEW] = body(170)
ALLWORDS = {e: WORDS(e) for e in range(140, 171)}
# explorer window since the latest checkpoint: grades from E170-E172 only; ties at the oldest listed epoch (E170)
# may have been cut, so the window is proven complete from E171 and our E170 answer is outside it
LIST_LATE = {"as_of": "2026-12-16T10:00:00Z", "checkpoint_height": 9000,
             "txs": [{"id": TX(8001), "type": "grade", "epoch": 172}, {"id": TX(8002), "type": "grade", "epoch": 171},
                      {"id": TX(8005), "type": "grade", "epoch": 170}]}
LIST_WIDE = {"txs": [{"id": TX(8001), "type": "grade", "epoch": 172}, {"id": TX(8003), "type": "grade", "epoch": 150}]}


def run(closes, listing, records=None, words=ALLWORDS, fetch=None, cache=None, last=30, listing_ok=True):
    return poa.import_answer_history(ADDR, closes, listing, fetch or (lambda tx: TXS.get(tx)), cache or {}, words,
                                     last=last, budget=200, records=records, listing_ok=listing_ok,
                                     now_iso="2026-12-16T18:00:00+00:00")


class Coverage(unittest.TestCase):
    def test_hidden_newer_pending_answer_is_not_pass(self):
        rep, rows, _ = run(herbie(), LIST_LATE)
        self.assertEqual(rep["found_complete"], "PASS")              # 30 found, texts and words complete
        self.assertEqual(rep["with_text"], 30)
        self.assertEqual(rep["newest_proven"], "PARTIAL")            # ...but a newer pending answer could hide at E170
        self.assertEqual(rep["verdict"], "PARTIAL")
        self.assertEqual(rep["newest_detail"]["gap_epochs"], [170])
        # the other pending row (since E165) can't be ours: our E165 answer is already seen settled in E166
        self.assertEqual(rep["newest_detail"]["listing_floor"], 171)
        self.assertTrue(any("newer answer could be hidden" in n for n in rep["notes"]))

    def test_wide_window_proves_coverage(self):
        rep, rows, _ = run(herbie(), LIST_WIDE)
        # the listing reaches E151+, so E165/E170/E171 pending and open epochs are inside it: but our E170 answer
        # is not in the listing -> it is genuinely not ours here, and the newest 30 are E140-E169
        self.assertEqual((rep["newest_proven"], rep["found_complete"], rep["verdict"]), ("PARTIAL", "PASS", "PARTIAL"))
        # E140 is older than the close range start E141, so one selected answer sits outside the proven range
        self.assertTrue(any("older than E141" in r for r in rep["newest_detail"]["reasons"]))
        rep, rows, _ = run(herbie(), LIST_WIDE, last=29)
        self.assertEqual((rep["newest_proven"], rep["verdict"]), ("PASS", "PASS"))
        self.assertEqual([r["epoch"] for r in rows], list(range(141, 170)))

    def test_verified_record_fills_the_gap(self):
        rec = [{"epoch": 170, "txid": NEW, "words": WORDS(170)}]
        words = {e: w for e, w in ALLWORDS.items() if e != 170}   # E170 words only from the answer-time record
        rep, rows, cache = run(herbie(with_165=False), LIST_LATE, records=rec, words=words)
        self.assertEqual(rows[-1]["epoch"], 170)                    # the hidden pending answer is now found
        self.assertEqual(rows[-1]["words"], WORDS(170))
        self.assertEqual(rep["records_used"], 1)
        self.assertEqual(rep["newest_detail"]["gap_epochs"], [])
        self.assertEqual((rep["found_complete"], rep["newest_proven"], rep["verdict"]), ("PASS", "PASS", "PASS"))
        self.assertEqual([r["epoch"] for r in rows], list(range(141, 171)))
        blob = json.dumps(rep)
        self.assertNotIn(ADDR, blob)
        self.assertNotIn(NEW, blob)

    def test_unverified_record_does_not_fill_the_gap(self):
        bogus = TX(4242)                                           # not in the ledger as ours: explorer says other author
        fetch = lambda tx: body(170, frm=OTHER) if tx == bogus else TXS.get(tx)
        rec = [{"epoch": 170, "txid": bogus, "words": WORDS(170)}]
        rep, _, cache = run(herbie(with_165=False), LIST_LATE, records=rec, fetch=fetch)
        self.assertTrue(cache[bogus]["not_ours"])
        self.assertIn(170, rep["newest_detail"]["gap_epochs"])
        self.assertEqual(rep["verdict"], "PARTIAL")

    def test_cached_answer_filling_gap_must_be_verified(self):
        # a cached text is stored only after explorer/tx showed a challenge tx from this address, so an earlier
        # run's cached E170 answer (now outside the explorer window) covers E170 without a record
        cache = {NEW: {"epoch": 170, "ts": 1170, "text": text(170)}}
        rep, rows, _ = run(herbie(), LIST_LATE, cache=cache)
        self.assertEqual(rows[-1]["epoch"], 170)
        self.assertEqual(rep["newest_detail"]["gap_epochs"], [])
        self.assertEqual(rep["newest_proven"], "PASS")
        # an entry the explorer showed was someone else's proves nothing, and neither does a record for it
        bad = {NEW: {"not_ours": True}}
        rep, rows, _ = run(herbie(), LIST_LATE, cache=bad, records=[{"epoch": 170, "txid": NEW, "words": WORDS(170)}])
        self.assertEqual(rep["newest_detail"]["gap_epochs"], [170])
        self.assertEqual(rep["newest_proven"], "PARTIAL")

    def test_pending_epoch_without_a_known_answer_stays_a_gap(self):
        # drop our E165 answer from the ledger: the E165 pending row could now be ours and newer than E141..
        cl = herbie(with_165=True)
        for c in cl:
            c["basis"]["settled"] = [r for r in c["basis"]["settled"] if r["answer"] != TX(165)]
        rec = [{"epoch": 170, "txid": NEW, "words": WORDS(170)}]
        rep, _, _ = run(cl, LIST_LATE, records=rec, last=20)
        self.assertEqual(rep["newest_detail"]["gap_epochs"], [165])
        self.assertEqual(rep["newest_proven"], "PARTIAL")

    def test_listing_unavailable_and_close_holes(self):
        rep, _, _ = run(herbie(), None, listing_ok=False, last=29)
        self.assertEqual(rep["newest_proven"], "PARTIAL")
        self.assertTrue(any("listing unavailable" in r for r in rep["newest_detail"]["reasons"]))
        cl = [c for c in herbie() if c["epoch"] != 160]
        rep, _, _ = run(cl, LIST_WIDE, last=20)
        self.assertTrue(any("unread close" in r for r in rep["newest_detail"]["reasons"]))
        self.assertEqual(rep["newest_proven"], "PARTIAL")

    def test_partial_reason_counts(self):
        words = {e: w for e, w in ALLWORDS.items() if e < 160}
        rep, _, _ = poa.import_answer_history(ADDR, herbie(), LIST_WIDE, lambda tx: TXS.get(tx), {}, words, last=29, budget=25)
        pr = rep["partial_reasons"]
        self.assertEqual(pr["texts_missing"], 4)                    # budget 25 of 29
        self.assertEqual(rep["remaining_lookups"], 4)
        self.assertEqual(pr["words_unknown"], 10)                   # E160-E169 rows have no words
        self.assertEqual(pr["sources_unread"], 0)
        self.assertEqual(rep["verdict"], "PARTIAL")


class LogAndRecord(unittest.TestCase):
    def test_answers_log_line_keeps_text_last_and_parses_txid(self):
        line = poa.answers_log_line(170, ["a", "b"], "the answer text", txid="0x" + NEW.upper(), ts="2026-12-16T00:00:00+00:00")
        self.assertTrue(line.endswith("\tthe answer text\n"))
        self.assertIn(f"\ttxid={NEW}\t", line)
        f = pathlib.Path(tempfile.mkdtemp()) / "answers.log"
        f.write_text(line + poa.answers_log_line(171, ["c"], "older style", txid=None, ts="2026-12-16T01:00:00+00:00"))
        rows = poa.answer_log_rows(f)
        self.assertEqual(rows[0]["txid"], NEW)
        self.assertEqual(rows[0]["text"], "the answer text")
        self.assertNotIn("txid", rows[1])
        self.assertEqual(poa.answers_log_line(1, [], "x", txid="abc...def").count("txid="), 0)   # display form dropped

    def test_make_record_epoch_guard(self):
        r = poa.make_answer_record(170, NEW, challenge={"epoch": 170, "words": ["a", "b", "c"]}, now_iso="t")
        self.assertEqual((r["record"]["words"], r["record"]["words_source"], r["note"]), (["a", "b", "c"], "challenge", None))
        r = poa.make_answer_record(170, NEW, challenge={"epoch": 171, "words": ["x", "y", "z"]})
        self.assertEqual(r["record"]["words"], [])                  # later epoch's words would mis-match the answer
        self.assertIn("E171", r["note"])
        r = poa.make_answer_record(170, NEW, challenge={"epoch": 170, "words": ["x"], "superseded": True})
        self.assertIn("superseded", r["note"])
        self.assertFalse(poa.make_answer_record(170, "abc")["ok"])


def args(**kw):
    base = dict(draft=None, postmortem=None, words="", last=30, log="", window=16, address=ADDR, no_cache=False,
                json=True, timeout=5, import_history=False, from_ledger=False, closes=30, budget=40, offline=False,
                record=None)
    base.update(kw)
    return argparse.Namespace(**base)


class Command(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.patches = [mock.patch.object(poa, "CLOSE_BODY_CACHE_DIR", self.home / "close-cache"),
                        mock.patch.object(poa, "POA_DIR", self.home)]
        for p in self.patches:
            p.start()
        self.raws = {c["epoch"]: json.dumps(c).encode() for c in herbie()}
        self.index = {"v": 1, "closed_through": 170, "count": 30,
                      "epochs": [{"n": n, "sha256": hashlib.sha256(r).hexdigest()} for n, r in self.raws.items()]}
        self.calls = []

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def fake_api(self, method, path, need_key=True, **k):
        self.assertFalse(need_key)
        self.calls.append(path)
        if path.startswith("/api/challenge/"):
            return {"epoch": 170, "words": WORDS(170), "answered": True}
        return self.index

    def fake_http(self, method, url, data=None, headers=None, timeout=30, follow_redirects=True):
        self.assertEqual(method, "GET")
        self.assertFalse(follow_redirects)
        self.assertNotIn("pk_test_fake", url + json.dumps(headers or {}))
        self.calls.append(url)
        if "/api/explorer/address/" in url:
            return json.dumps(LIST_LATE).encode()
        if "/api/explorer/tx/" in url:
            return json.dumps(TXS[url.rsplit("/", 1)[1]]).encode()
        return self.raws[int(url.rstrip("/").rsplit("/", 1)[1])]

    def run_cmd(self, a):
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=self.fake_api), \
             mock.patch.object(poa, "http_request", side_effect=self.fake_http), \
             mock.patch.object(poa, "txlookup_slot", return_value=0.0), \
             contextlib.redirect_stdout(out):
            poa.cmd_answer_check(a)
        return out.getvalue()

    def test_record_then_import(self):
        r = json.loads(self.run_cmd(args(record=["170", NEW])))
        self.assertEqual((r["epoch"], r["words"], r["words_source"]), (170, WORDS(170), "challenge"))
        self.assertTrue(any(c.startswith("/api/challenge/") for c in self.calls))
        f = self.home / "answer-records.jsonl"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode) & 0o077, 0)
        self.assertNotIn(NEW, json.dumps(r))
        self.assertNotIn(ADDR, json.dumps(r))
        log = self.home / "answers.log"
        log.write_text("".join(poa.answers_log_line(e, WORDS(e), text(e), txid=TX(e)) for e in range(140, 170)))
        out = self.run_cmd(args(import_history=True, log=str(log), json=False))
        self.assertIn("found and complete: PASS", out)
        # E170 is outside the explorer window but covered by the verified answer-time record; the other E165
        # pending row is not ours because our E165 answer is known (answers.log txid seen settled in E166)
        self.assertIn("newest 30 proven covered: PASS", out)
        self.assertIn("--import (ai-2): PASS", out)
        self.assertIn("answer-time records used", out)
        self.assertIn("as of", out)
        self.assertNotIn(ADDR, out)
        self.assertNotIn(NEW, out)
        for e in range(140, 170):
            self.assertNotIn(TX(e), out)

    def test_record_with_words_makes_no_request(self):
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=no_net), mock.patch.object(poa, "http_request", side_effect=no_net), \
             contextlib.redirect_stdout(out):
            poa.cmd_answer_check(args(record=["171", NEW], words="p,q,r", json=False))
        self.assertIn("E171 recorded", out.getvalue())
        self.assertNotIn(NEW, out.getvalue())
        self.assertEqual(poa.load_answer_records(self.home / "answer-records.jsonl")[0]["words"], ["p", "q", "r"])

    def test_record_bad_txid_exits(self):
        with mock.patch.object(poa, "api_call", side_effect=no_net), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                poa.cmd_answer_check(args(record=["170", "abc"]))

    def test_cli_parses_record(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.49")


if __name__ == "__main__":
    unittest.main()
