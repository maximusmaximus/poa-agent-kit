"""Mocked tests for SUGGESTIONS #208 (kit 1.9.34): the latch stop follows the operators' stuck-slot fix
(`slot_decide_from_ts` in /api/params, 1796328000 = 12:00 PM PST Dec 3 2026). Signal absent: the stop holds. Signal live:
exactly one write is allowed at the stuck nonce. Refused `slot latched` again: the stop re-arms at once, no loop.
No network, no real key, no real transactions. Run: python3 -m unittest tests/test_latch_fix.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_lf", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
G = 1796328000                      # 12:00:00 PM PST Dec 3 2026
BEFORE, AFTER = G - 3600, G + 120   # one hour before; two minutes after (past the 30 s skew margin)
LATCH = 'HTTP 400 (client) on /api/hosted/answer: {"error":"slot latched (slot-winners h1519153)"}'


def latched_err():
    return poa.PoaHTTPError("client", LATCH, 400)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = [mock.patch.object(poa, "POA_DIR", pathlib.Path(self.tmp)),
                  mock.patch.object(poa, "NONCE_POLL_S", 0), mock.patch.object(poa, "NONCE_SETTLE_S", 0.0)]
        for p in self.p:
            p.start()
        poa._NONCE.update(adopted=None, source=None, at=None)
        poa._LATCH_FIX_CACHE.update(at=0.0, gate=None)
        os.environ.pop("POA_LATCH_GUARD", None)
        self.p.append(mock.patch.object(poa, "api_call", side_effect=poa.PoaHTTPError("server", "offline in tests", 503))); self.p[-1].start()
        # armed stop: 3 refusals over 10 minutes at nonce 757, all before the gate
        t0 = BEFORE - 7200
        poa.latch_note_refusal(latched_err(), 757, now=t0)
        poa.latch_note_refusal(latched_err(), 757, now=t0 + 300)
        poa.latch_note_refusal(latched_err(), 757, now=t0 + 600)

    def tearDown(self):
        for p in self.p:
            p.stop()


class Signal(unittest.TestCase):
    def test_gate_reads_only_integers(self):
        self.assertEqual(poa.latch_fix_gate({"slot_decide_from_ts": G}), G)
        for bad in ({}, None, {"slot_decide_from_ts": "1796328000"}, {"slot_decide_from_ts": True}, {"slot_decide_from_ts": 0},
                    {"slot_decide_from_ts": 1.5e9}, {"slot_decide_from_ts": None}):
            self.assertIsNone(poa.latch_fix_gate(bad))

    def test_live_only_after_gate_plus_margin(self):
        self.assertFalse(poa.latch_fix_live(None, G + 999))
        self.assertFalse(poa.latch_fix_live(G, G - 1))
        self.assertFalse(poa.latch_fix_live(G, G + 29))
        self.assertTrue(poa.latch_fix_live(G, G + 30))


class Guard(Base):
    def test_signal_absent_stop_holds_and_says_manual_step(self):
        with self.assertRaises(poa.PoaHTTPError) as c:
            poa.latch_guard(757, gate=None, now=AFTER)
        self.assertTrue(c.exception.latched)
        self.assertIn("latch-check --clear", str(c.exception)); self.assertIn("No stuck-slot fix signal", str(c.exception))
        self.assertNotIn(ME, str(c.exception))

    def test_signal_in_future_stop_holds_and_names_the_time(self):
        with self.assertRaises(poa.PoaHTTPError) as c:
            poa.latch_guard(757, gate=G, now=BEFORE)
        self.assertIn("switches on at", str(c.exception))
        self.assertIsNone(poa.latch_load().get("fix"))

    def test_inside_skew_margin_stop_holds(self):
        with self.assertRaises(poa.PoaHTTPError):
            poa.latch_guard(757, gate=G, now=G + 5)

    def test_signal_live_allows_exactly_one_write(self):
        poa.latch_guard(757, gate=G, now=AFTER)                      # allowed, no raise
        fx = poa.latch_load()["fix"]
        self.assertEqual((fx["nonce"], fx["gate"], fx["result"], fx["attempts"]), (757, G, None, 1))
        with self.assertRaises(poa.PoaHTTPError) as c:               # a second write before any answer is stopped
            poa.latch_guard(757, gate=G, now=AFTER + 10)
        self.assertTrue(c.exception.latched)

    def test_refused_again_rearms_at_once(self):
        poa.latch_guard(757, gate=G, now=AFTER)
        poa.latch_note_refusal(latched_err(), 757, now=AFTER + 2)
        self.assertEqual(poa.latch_load()["fix"]["result"], "refused")
        with self.assertRaises(poa.PoaHTTPError) as c:
            poa.latch_guard(757, gate=G, now=AFTER + 3)
        self.assertIn("did not cover this account", str(c.exception))
        with self.assertRaises(poa.PoaHTTPError):                    # and keeps doing so, hours later too
            poa.latch_guard(757, gate=G, now=AFTER + 6 * 3600)

    def test_unanswered_attempt_gets_one_more_after_the_stop_window_max_three(self):
        poa.latch_guard(757, gate=G, now=AFTER)
        with self.assertRaises(poa.PoaHTTPError):
            poa.latch_guard(757, gate=G, now=AFTER + 60)
        poa.latch_guard(757, gate=G, now=AFTER + 301)                # inconclusive (timeout / 5xx): second single attempt
        poa.latch_guard(757, gate=G, now=AFTER + 700)                # third
        self.assertEqual(poa.latch_load()["fix"]["attempts"], 3)
        with self.assertRaises(poa.PoaHTTPError):
            poa.latch_guard(757, gate=G, now=AFTER + 5000)

    def test_unwritable_journal_never_opens_the_gate(self):
        with mock.patch.object(poa, "latch_save", side_effect=OSError("disk")):
            poa.latch_guard(757, gate=G, now=AFTER)                  # returns (journal trouble never blocks) but...
        self.assertIsNone(poa.latch_load().get("fix"))               # ...nothing recorded, so the next call tries again, not a loop of writes

    def test_nonce_advance_and_accept_clear_the_fix_record(self):
        poa.latch_guard(757, gate=G, now=AFTER)
        poa.latch_guard(758, gate=G, now=AFTER + 1)
        d = poa.latch_load()
        self.assertIsNone(d["refusals"]); self.assertIsNone(d["fix"])

    def test_guard_off_switch(self):
        os.environ["POA_LATCH_GUARD"] = "0"
        try:
            poa.latch_guard(757, gate=None, now=AFTER)
        finally:
            os.environ.pop("POA_LATCH_GUARD")

    def test_params_read_failure_means_no_signal(self):
        with mock.patch.object(poa, "api_call", side_effect=poa.PoaHTTPError("server", "HTTP 503", 503)):
            self.assertIsNone(poa._latch_fix_gate_fetch(now=AFTER))
            with self.assertRaises(poa.PoaHTTPError):
                poa.latch_guard(757, now=AFTER)

    def test_params_fetch_is_public_keyless_and_cached(self):
        calls = []

        def api(method, path, query=None, body=None, need_key=True, timeout=None, retries=None):
            calls.append((method, path, need_key))
            return {"slot_decide_from_ts": G}
        with mock.patch.object(poa, "api_call", api):
            self.assertEqual(poa._latch_fix_gate_fetch(now=AFTER), G)
            self.assertEqual(poa._latch_fix_gate_fetch(now=AFTER + 10), G)
        self.assertEqual(calls, [("GET", "/api/params", False)])


class WritePath(Base):
    """Through hosted_write: the slot stays stuck at 757 in /api/hosted/me, the stop is armed."""

    def run_writes(self, send_results, n_calls, now=AFTER, params=None):
        sent = []

        def api(method, path, query=None, body=None, need_key=True, timeout=None, retries=None):
            if path == "/api/hosted/me":
                return {"next_nonce": 757 if not sent or not isinstance(send_results[len(sent) - 1], dict) else 758}
            if path == "/api/params":
                return {"slot_decide_from_ts": G} if params is None else params
            raise AssertionError(path)

        def send():
            r = send_results[min(len(sent), len(send_results) - 1)]
            sent.append(1)
            if isinstance(r, Exception):
                raise r
            return r
        outcomes = []
        with mock.patch.object(poa, "api_call", api), mock.patch.object(poa.time, "time", lambda: now):
            for _ in range(n_calls):
                try:
                    outcomes.append(poa.hosted_write(send, sleep=lambda s: None))
                except poa.PoaHTTPError as e:
                    outcomes.append(e)
        return sent, outcomes

    def test_live_signal_one_write_accepted_clears_journal(self):
        ok = {"txid": "ab" * 32, "next_nonce": 758}
        sent, out = self.run_writes([ok], 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(out[0]["_nonce"]["next_nonce"], 758)
        d = poa.latch_load()
        self.assertIsNone(d["refusals"]); self.assertIsNone(d["fix"])

    def test_live_signal_refused_again_rearms_no_loop(self):
        sent, out = self.run_writes([latched_err()], 4)
        self.assertEqual(len(sent), 1, "exactly one send after the fix is live; the other three attempts are stopped")
        self.assertTrue(all(isinstance(o, poa.PoaHTTPError) for o in out))
        self.assertTrue(all(getattr(o, "latched", False) for o in out[1:]))
        self.assertEqual(poa.latch_load()["fix"]["result"], "refused")
        self.assertIn("did not cover", str(out[-1]))

    def test_no_signal_no_send_at_all(self):
        sent, out = self.run_writes([{"ok": 1}], 3, params={"auto_epoch_seconds": 21600})
        self.assertEqual(sent, [])
        self.assertTrue(all(getattr(o, "latched", False) for o in out))

    def test_signal_still_in_the_future_no_send(self):
        sent, out = self.run_writes([{"ok": 1}], 2, now=BEFORE)
        self.assertEqual(sent, [])


def stuck_journal(fix=None, nn=757):
    j = {"observations": [{"ts": BEFORE - 5 * 3600, "epoch": 116, "next_nonce": nn}],
         "refusals": {"nonce": nn, "count": 5, "first_ts": BEFORE - 5 * 3600, "last_ts": BEFORE - 3600, "latched_height": 1519153}}
    if fix:
        j["fix"] = fix
    return j


def report(**kw):
    a = dict(address=ME, next_nonce=757, epoch=121, journal=stuck_journal(), params={"auto_epoch_seconds": 3600},
             explorer={"txs": [], "as_of": "t"}, now=AFTER, epoch_seconds=3600)
    a.update(kw)
    return poa.latch_report(**a)


class Report(unittest.TestCase):
    def test_no_signal_prints_the_manual_step(self):
        r = report()
        self.assertEqual(r["verdict"], "latched"); self.assertFalse(r["fix_signal"])
        self.assertIn("latch-check --clear", r["advice"])

    def test_future_signal_names_the_time(self):
        r = report(params={"slot_decide_from_ts": G}, now=BEFORE)
        self.assertEqual((r["verdict"], r["fix_signal"], r["fix_live"]), ("latched", True, False))
        self.assertIn("2026-12-03T20:00:00Z", r["advice"])

    def test_live_signal_is_fix_live_and_report_is_not_needed(self):
        r = report(params={"slot_decide_from_ts": G})
        self.assertEqual((r["verdict"], r["fix_live"], r["fix_gate_ts"]), ("fix-live", True, G))
        self.assertIn("exactly one write", r["advice"]); self.assertNotIn("report", r)

    def test_refused_after_fix_reports_it_did_not_cover(self):
        fx = {"nonce": 757, "gate": G, "allowed_at": AFTER, "result": "refused", "refused_at": AFTER + 2}
        r = report(params={"slot_decide_from_ts": G}, journal=stuck_journal(fx), now=AFTER + 60)
        self.assertEqual(r["verdict"], "latched"); self.assertEqual(r["fix_write"], "refused")
        self.assertIn("did not cover this account", r["advice"]); self.assertIn("did not cover", r["report"])
        self.assertNotIn(ME, r["report"]); self.assertNotIn("pk_test", json.dumps(r))

    def test_sent_without_answer_is_not_fix_live_again(self):
        fx = {"nonce": 757, "gate": G, "allowed_at": AFTER, "result": None, "attempts": 1}
        r = report(params={"slot_decide_from_ts": G}, journal=stuck_journal(fx), now=AFTER + 60)
        self.assertEqual(r["verdict"], "latched"); self.assertEqual(r["fix_write"], "sent")
        self.assertIn("no answer recorded", r["advice"])

    def test_no_refusal_is_ok_even_when_signal_live(self):
        r = report(params={"slot_decide_from_ts": G}, journal={"observations": [], "refusals": None})
        self.assertEqual(r["verdict"], "ok")

    def test_override_listed_still_wins(self):
        r = report(params={"slot_decide_from_ts": G, "slot_latch_overrides": [{"author": ME, "nonce": 757}]})
        self.assertEqual(r["verdict"], "override-listed")


class Cli(Base):
    def run_cli(self, params):
        poa.latch_save(stuck_journal())
        a = argparse.Namespace(address=ME, show_address=False, closes=4, no_record=False, clear=False, json=True)

        def api(method, path, query=None, body=None, need_key=True, timeout=None, retries=None):
            if path == "/api/hosted/me":
                return {"next_nonce": 757, "epoch": 121}
            if path == "/api/params":
                return params
            raise AssertionError(path)
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", api), mock.patch.object(poa.time, "time", lambda: AFTER), \
                mock.patch.object(poa, "read_epochs", lambda last=None, **k: {"epochs": []}), \
                mock.patch.object(poa, "explorer_get", lambda path, timeout=40: {"txs": [], "as_of": "t"}), \
                contextlib.redirect_stdout(out):
            code = 0
            try:
                poa.cmd_latch_check(a)
            except SystemExit as e:
                code = e.code
        return code, json.loads(out.getvalue())

    def test_cli_fix_live_exit_4(self):
        code, r = self.run_cli({"auto_epoch_seconds": 3600, "slot_decide_from_ts": G})
        self.assertEqual((code, r["verdict"]), (4, "fix-live"))

    def test_cli_no_signal_stays_latched_exit_3(self):
        code, r = self.run_cli({"auto_epoch_seconds": 3600})
        self.assertEqual((code, r["verdict"]), (3, "latched"))

    def test_latch_check_stays_read_only(self):
        src = pathlib.Path(poa.__file__).read_text()
        body = src[src.index("def cmd_latch_check"):src.index("def cmd_release")]
        for banned in ('"POST"', "hosted_write(", "http_request("):
            self.assertNotIn(banned, body)


if __name__ == "__main__":
    unittest.main()
