"""Mocked tests for the latch self-check (SUGGESTIONS #207, kit 1.9.33): `poa.py latch-check` and the write stop after
repeated `slot latched` refusals. No network, no real key, no real transactions; the journal lives in a temp dir.
Run: python3 -m unittest tests/test_latch_check.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_lc", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
OTHER = "poa1OTHERADDRESSxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
T0 = 1_796_000_000
LATCH = 'HTTP 400 (client) on /api/hosted/answer: {"error":"slot latched (slot-winners h1519153)"}'


def latched_err():
    return poa.PoaHTTPError("client", LATCH, 400)


def close_rec(n, me_in=()):
    return {"epoch": n, "ts": T0 + n, "weights": {OTHER: 1, **({ME: 1} if "weights" in me_in else {})},
            "rewards": {OTHER: "1.0", **({ME: "1.0"} if "rewards" in me_in else {})}, "challenges": {OTHER: 1},
            "basis": {"attestations": {OTHER: 1}, "established_after": [OTHER]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = [mock.patch.object(poa, "POA_DIR", pathlib.Path(self.tmp)),
                  mock.patch.object(poa, "NONCE_POLL_S", 0), mock.patch.object(poa, "NONCE_SETTLE_S", 0.0)]
        for p in self.p:
            p.start()
        poa._NONCE.update(adopted=None, source=None, at=None)
        poa._LATCH_FIX_CACHE.update(at=0.0, gate=None)
        self.p.append(mock.patch.object(poa, "_latch_fix_gate_fetch", lambda now=None: None)); self.p[-1].start()  # no network in #207 tests
        os.environ.pop("POA_LATCH_GUARD", None)

    def tearDown(self):
        for p in self.p:
            p.stop()


class Journal(Base):
    def test_note_counts_same_nonce_and_resets_on_another(self):
        poa.latch_note_refusal(latched_err(), 757, now=T0)
        poa.latch_note_refusal(latched_err(), 757, now=T0 + 400)
        r = poa.latch_load()["refusals"]
        self.assertEqual((r["nonce"], r["count"], r["first_ts"], r["last_ts"], r["latched_height"]), (757, 2, T0, T0 + 400, 1519153))
        poa.latch_note_refusal(latched_err(), 758, now=T0 + 500)
        self.assertEqual(poa.latch_load()["refusals"]["count"], 1)

    def test_other_errors_and_overridden_are_not_recorded(self):
        poa.latch_note_refusal(poa.PoaHTTPError("client", "HTTP 409 bad nonce 7 (expected 8): duplicate slot", 409), 7, now=T0)
        poa.latch_note_refusal(poa.PoaHTTPError("client", "slot overridden (lived h262362)", 409), 7, now=T0)
        poa.latch_note_refusal(latched_err(), None, now=T0)
        self.assertIsNone(poa.latch_load()["refusals"])

    def test_corrupt_journal_reads_as_empty(self):
        poa.latch_path().parent.mkdir(parents=True, exist_ok=True)
        poa.latch_path().write_text("{not json", encoding="utf-8")
        self.assertEqual(poa.latch_load()["observations"], [])
        poa.latch_note_refusal(latched_err(), 5, now=T0)
        self.assertEqual(poa.latch_load()["refusals"]["nonce"], 5)

    def test_observe_dedups_per_close_and_caps(self):
        d = poa.latch_load()
        poa.latch_observe(d, 9, 100, T0); poa.latch_observe(d, 9, 100, T0 + 60); poa.latch_observe(d, 9, 101, T0 + 120)
        self.assertEqual([(o["epoch"], o["ts"]) for o in d["observations"]], [(100, T0 + 60), (101, T0 + 120)])
        for i in range(200):
            poa.latch_observe(d, 9, 200 + i, T0 + i)
        poa.latch_save(d)
        self.assertEqual(len(poa.latch_load()["observations"]), poa.LATCH_OBS_KEEP)

    def test_journal_file_is_private_and_has_no_secrets(self):
        poa.latch_note_refusal(latched_err(), 757, now=T0)
        p = poa.latch_path()
        if os.name != "nt":
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        txt = p.read_text()
        self.assertNotIn("pk_test_fake", txt); self.assertNotIn(ME, txt)


class Guard(Base):
    def fill(self, n=3, span=600, nonce=757):
        poa.latch_note_refusal(latched_err(), nonce, now=T0)
        for i in range(1, n):
            poa.latch_note_refusal(latched_err(), nonce, now=T0 + span * i // (n - 1))

    def test_blocks_after_enough_refusals_over_enough_time(self):
        self.fill()
        with self.assertRaises(poa.PoaHTTPError) as c:
            poa.latch_guard(757)
        self.assertEqual(c.exception.kind, "nonce"); self.assertTrue(c.exception.latched)
        self.assertIn("latch-check", str(c.exception)); self.assertNotIn(ME, str(c.exception))

    def test_not_before_threshold(self):
        self.fill(n=2)
        poa.latch_guard(757)                # only 2 refusals
        self.p.append(mock.patch.object(poa, "LATCH_STOP_MIN_S", 10_000)); self.p[-1].start()
        poa.latch_note_refusal(latched_err(), 757, now=T0 + 700)
        poa.latch_guard(757)                # 3 refusals but too close together

    def test_nonce_advance_clears(self):
        self.fill()
        poa.latch_guard(758)
        self.assertIsNone(poa.latch_load()["refusals"])
        poa.latch_guard(757)

    def test_switch_off_and_unreadable_nonce(self):
        self.fill()
        poa.latch_guard(None)
        os.environ["POA_LATCH_GUARD"] = "0"
        try:
            poa.latch_guard(757)
        finally:
            os.environ.pop("POA_LATCH_GUARD")

    def test_unwritable_journal_never_blocks(self):
        with mock.patch.object(poa, "latch_load", side_effect=OSError("disk")):
            poa.latch_guard(757)
            poa.latch_note_refusal(latched_err(), 757)
            self.assertFalse(poa.latch_clear("x"))


class WritePath(Base):
    def server(self, nonce=757):
        calls = []

        def api(method, path, query=None, body=None, need_key=True, timeout=None, retries=None):
            calls.append((method, path))
            if path == "/api/hosted/me":
                return {"next_nonce": nonce}
            raise AssertionError(path)
        return api, calls

    def test_refusals_recorded_then_resubmit_stopped(self):
        api, calls = self.server()
        sent = []

        def send():
            sent.append(1)
            raise latched_err()
        times = iter([T0, T0 + 200, T0 + 400, T0 + 600])
        with mock.patch.object(poa, "api_call", api), mock.patch.object(poa.time, "time", lambda: next(times, T0 + 900)):
            for _ in range(3):
                with self.assertRaises(poa.PoaHTTPError) as c:
                    poa.hosted_write(send, sleep=lambda s: None)
                self.assertEqual(c.exception.kind, "nonce")
            self.assertEqual(len(sent), 3)
            with self.assertRaises(poa.PoaHTTPError) as c:
                poa.hosted_write(send, sleep=lambda s: None)
        self.assertTrue(getattr(c.exception, "latched", False))
        self.assertEqual(len(sent), 3, "the 4th write must not be sent")

    def test_other_writes_flow_after_nonce_moves_and_success_clears(self):
        poa.latch_note_refusal(latched_err(), 757, now=T0)
        api, _ = self.server(nonce=758)

        def api2(method, path, **kw):
            if path == "/api/hosted/me":
                return {"next_nonce": 758}
            return {"txid": "ab" * 32, "next_nonce": 759}
        with mock.patch.object(poa, "api_call", api2):
            res = poa.hosted_write(lambda: {"txid": "ab" * 32, "next_nonce": 759}, sleep=lambda s: None)
        self.assertEqual(res["_nonce"]["next_nonce"], 759)
        self.assertIsNone(poa.latch_load()["refusals"])


def report(**kw):
    j = {"observations": [{"ts": T0, "epoch": 118, "next_nonce": 757}, {"ts": T0 + 5 * 3600, "epoch": 121, "next_nonce": 757}],
         "refusals": {"nonce": 757, "count": 4, "first_ts": T0, "last_ts": T0 + 5 * 3600, "latched_height": 1519153}}
    args = dict(address=ME, next_nonce=757, epoch=121, journal=j, params={"slot_latch_overrides": [{"author": OTHER, "nonce": 757}]},
                epochs={"epochs": [close_rec(n) for n in (118, 119, 120, 121)]},
                explorer={"txs": [{"from_addr": ME, "id": "a"}] * 757, "as_of": "t", "checkpoint_height": 1519200},
                now=T0 + 5 * 3600 + 60, epoch_seconds=3600)
    args.update(kw)
    return poa.latch_report(**args)


class Report(unittest.TestCase):
    def test_latched_report(self):
        r = report()
        self.assertEqual(r["verdict"], "latched")
        self.assertEqual((r["closes_stuck"], r["latched_refusals"], r["latched_height"], r["explorer_case"]), (3, 4, 1519153, "no-tx-at-nonce"))
        self.assertEqual(set(r["omitted_from"]), {"weights", "rewards", "challenges", "attestations", "established_after"})
        for needle in ("frozen at 757", "1519153", "close 118", "4x `slot latched`", "2026-"):
            self.assertIn(needle, r["report"])
        self.assertNotIn(ME, r["report"]); self.assertNotIn(OTHER, json.dumps(r)); self.assertNotIn("pk_test", json.dumps(r))
        self.assertTrue(r["report"].splitlines()[1].endswith("Z"))

    def test_show_address_puts_it_in_the_report_only(self):
        r = report(show_address=True)
        self.assertIn(ME, r["report"])
        self.assertNotIn(ME, json.dumps({k: v for k, v in r.items() if k != "report"}))

    def test_used_slot_when_explorer_holds_a_tx_at_the_nonce(self):
        r = report(explorer={"txs": [{"from_addr": ME}] * 758})
        self.assertEqual((r["verdict"], r["explorer_case"]), ("used-slot", "used-slot")); self.assertNotIn("report", r)

    def test_window_short_is_inconclusive_but_still_latched(self):
        r = report(explorer={"txs": [{"from_addr": ME}] * 5, "as_of": "t"})
        self.assertEqual((r["verdict"], r["explorer_case"]), ("latched", "window-short"))
        self.assertIn("window", r["report"])

    def test_incoming_txs_are_not_counted_and_explorer_error_is_unknown(self):
        r = report(explorer={"txs": [{"from_addr": OTHER, "to_addr": ME}] * 900})
        self.assertEqual((r["explorer_txs_from_account"], r["explorer_case"]), (0, "window-short"))
        self.assertEqual(report(explorer={"error": "503"})["explorer_case"], "unknown")

    def test_override_listed(self):
        r = report(params={"slot_latch_overrides": [{"author": ME, "nonce": 757}]})
        self.assertEqual(r["verdict"], "override-listed"); self.assertNotIn("report", r)
        self.assertEqual(report(params={"slot_latch_overrides": [{"author": ME, "nonce": 756}]})["verdict"], "latched")

    def test_ok_without_refusals_and_refusals_for_an_older_nonce_ignored(self):
        j = {"observations": [], "refusals": {"nonce": 700, "count": 9, "first_ts": T0, "last_ts": T0 + 9999}}
        self.assertEqual(report(journal=j)["verdict"], "ok")
        self.assertEqual(report(journal={"observations": [], "refusals": None})["verdict"], "ok")

    def test_watching_until_two_closes_and_two_refusals(self):
        j = {"observations": [{"ts": T0, "epoch": 120, "next_nonce": 757}],
             "refusals": {"nonce": 757, "count": 4, "first_ts": T0, "last_ts": T0 + 10}}
        self.assertEqual(report(journal=j, epoch=121)["verdict"], "watching")        # 1 close
        j2 = {"observations": [{"ts": T0, "epoch": 118, "next_nonce": 757}], "refusals": {"nonce": 757, "count": 1, "first_ts": T0, "last_ts": T0}}
        self.assertEqual(report(journal=j2)["verdict"], "watching")                  # 1 refusal

    def test_frozen_tail_resets_when_nonce_changed_in_between(self):
        j = {"observations": [{"ts": T0, "epoch": 100, "next_nonce": 757}, {"ts": T0 + 10, "epoch": 119, "next_nonce": 758},
                              {"ts": T0 + 20, "epoch": 120, "next_nonce": 757}],
             "refusals": {"nonce": 757, "count": 3, "first_ts": T0 + 20, "last_ts": T0 + 30}}
        self.assertEqual(report(journal=j, epoch=121)["closes_stuck"], 1)

    def test_closes_from_time_when_epochs_unknown(self):
        j = {"observations": [{"ts": T0, "epoch": None, "next_nonce": 757}],
             "refusals": {"nonce": 757, "count": 3, "first_ts": T0, "last_ts": T0 + 10}}
        r = report(journal=j, epoch=None, now=T0 + 3 * 3600 + 5)
        self.assertEqual((r["closes_stuck"], r["verdict"]), (3, "latched"))

    def test_unreadable_nonce(self):
        r = report(next_nonce=None)
        self.assertEqual((r["ok"], r["verdict"]), (False, "unreadable"))

    def test_presence_when_account_appears(self):
        r = report(epochs={"epochs": [close_rec(n, me_in=("weights", "rewards")) for n in (119, 120)]})
        self.assertNotIn("weights", r["omitted_from"]); self.assertNotIn("rewards", r["omitted_from"])
        self.assertIn("challenges", r["omitted_from"])


class Cli(Base):
    def run_cli(self, me, journal=None, **argv):
        a = argparse.Namespace(address=ME, show_address=False, closes=4, no_record=False, clear=False, json=True)
        for k, v in argv.items():
            setattr(a, k, v)
        if journal:
            poa.latch_save(journal)

        def api(method, path, query=None, body=None, need_key=True, timeout=None, retries=None):
            if path == "/api/hosted/me":
                if isinstance(me, Exception):
                    raise me
                return me
            if path == "/api/params":
                return {"auto_epoch_seconds": 3600, "slot_latch_overrides": []}
            raise AssertionError(path)
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", api), \
                mock.patch.object(poa, "read_epochs", lambda last=None, **k: {"epochs": [close_rec(n) for n in (119, 120, 121)]}), \
                mock.patch.object(poa, "explorer_get", lambda path, timeout=40: {"txs": [], "as_of": "t", "checkpoint_height": 9}), \
                contextlib.redirect_stdout(out):
            code = 0
            try:
                poa.cmd_latch_check(a)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def stuck_journal(self):
        return {"observations": [{"ts": T0 - 5 * 3600, "epoch": 116, "next_nonce": 757}],
                "refusals": {"nonce": 757, "count": 5, "first_ts": T0 - 5 * 3600, "last_ts": T0 - 3600, "latched_height": 1519153}}

    def test_cli_latched_exit_3_json_has_no_address_or_key(self):
        code, out = self.run_cli({"next_nonce": 757, "epoch": 121}, self.stuck_journal())
        r = json.loads(out)
        self.assertEqual((code, r["verdict"]), (3, "latched"))
        self.assertNotIn(ME, out); self.assertNotIn("pk_test_fake", out)
        self.assertEqual(poa.latch_load()["observations"][-1]["epoch"], 121)   # recorded

    def test_cli_text_mode_prints_report_block(self):
        code, out = self.run_cli({"next_nonce": 757, "epoch": 121}, self.stuck_journal(), json=False)
        self.assertEqual(code, 3); self.assertIn("--- report (copy from here) ---", out); self.assertNotIn(ME, out)

    def test_cli_nonce_advanced_clears_and_is_ok(self):
        code, out = self.run_cli({"next_nonce": 758, "epoch": 121}, self.stuck_journal())
        self.assertEqual((code, json.loads(out)["verdict"]), (0, "ok"))
        self.assertIsNone(poa.latch_load()["refusals"])

    def test_cli_no_record_leaves_journal_alone(self):
        self.run_cli({"next_nonce": 757, "epoch": 121}, self.stuck_journal(), no_record=True)
        self.assertEqual(len(poa.latch_load()["observations"]), 1)

    def test_cli_unreadable_me_exit_2_and_nothing_sent(self):
        code, out = self.run_cli(poa.PoaHTTPError("server", "HTTP 503", 503))
        self.assertEqual((code, json.loads(out)["verdict"]), (2, "unreadable"))

    def test_cli_clear(self):
        poa.latch_note_refusal(latched_err(), 757, now=T0)
        code, out = self.run_cli({"next_nonce": 757}, clear=True)
        self.assertEqual((code, json.loads(out)), (0, {"ok": True, "cleared": True}))
        self.assertIsNone(poa.latch_load()["refusals"])

    def test_cli_bad_address_exits_2(self):
        code, _ = self.run_cli({"next_nonce": 1}, address="nope")
        self.assertEqual(code, 2)

    def test_command_is_registered_and_read_only(self):
        src = pathlib.Path(poa.__file__).read_text()
        self.assertIn('p_lc = sub.add_parser("latch-check"', src)
        body = src[src.index("def cmd_latch_check"):src.index("def cmd_release")]
        for banned in ('"POST"', "hosted_write(", "http_request("):
            self.assertNotIn(banned, body)


if __name__ == "__main__":
    unittest.main()
