"""Mocked tests for SUGGESTIONS.md #218 (payday forecast): `poa.py payday` reads which of our pending answers can
put us in challenge_eligible at the next close, from public close records (no network, dummy key).
Run: python3 -m unittest tests/test_payday.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_pd", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"  # dummy, not a real address
OTHER = "poa1OTHERXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"


def tx(i):
    return f"{i:02x}" + "c" * 62


def pend(since, seals=0, panel=4):
    return {"kind": "short", "panel": [f"g{j}" for j in range(panel)], "since": since,
            "grades": [{"grader": f"g{j}", "score": 2} for j in range(seals)]}


def settled(i, frm, passed=True, expired=False):
    return {"answer": tx(i), "from": frm, "passed": passed, "expired": expired,
            "jury": [] if expired else [{"grader": "g", "aligned": True}]}


def build(me_elig_at_21=True):
    # ttl 4, quorum 4. Newest close E22.
    e20 = {"epoch": 20, "rewards": {OTHER: 3.0}, "basis": {"challenge_eligible": [OTHER], "pending": {},
                                                           "settled": [settled(50, OTHER)]}}
    e21 = {"epoch": 21, "rewards": {ME: 1.5, OTHER: 2.0},
           "basis": {"challenge_eligible": [ME, OTHER], "pending": {},
                     "settled": [settled(1, ME), settled(51, OTHER)]}}
    e22 = {"epoch": 22, "rewards": {OTHER: 2.5},
           "basis": {"challenge_eligible": [OTHER, "agent_untraced"], "pending": {
               tx(2): pend(19, 3), tx(3): pend(21, 1), tx(4): pend(18, 3), tx(5): pend(20, 0, 0), tx(60): pend(22, 2)},
               "settled": [settled(61, OTHER), settled(6, ME, passed=False), settled(7, ME, passed=False, expired=True)]}}
    return [e20, e21, e22]


NOLOG = pathlib.Path(tempfile.mkdtemp()) / "no-such-LOG.md"  # keep the tests off any real handoff log


OWN = [tx(2), tx(3)[:12], tx(4), tx(1), "deadbeef" * 8, "0xabc"]  # full, prefix, full, settled earlier, absent, short junk


class PaydayTests(unittest.TestCase):
    def test_rows_states_and_expiry(self):
        r = poa.payday_report(build(), address=ME, own_txids=OWN, quorum=4, ttl=4)
        self.assertTrue(r["ok"]); self.assertEqual(r["close"], 22)
        self.assertEqual(r["own_pending"], 3)
        by = {x["txid"]: x for x in r["own_rows"]}
        a, b, c = by[tx(2)[:16]], by[tx(3)[:16]], by[tx(4)[:16]]
        self.assertEqual((a["grades"], a["state"], a["can_settle_next_close"]), (3, "one_seal_from_jury", True))
        self.assertEqual((a["expires_after_close"], a["closes_left"], a["due_next_close"]), (23, 1, True))
        self.assertEqual((b["grades"], b["state"], b["to_quorum"], b["can_settle_next_close"]), (1, "needs_3_seals", 3, False))
        self.assertEqual((b["expires_after_close"], b["due_next_close"]), (25, False))
        self.assertEqual((c["expires_after_close"], c["closes_left"]), (22, 0))
        # oldest first
        self.assertEqual([x["since"] for x in r["own_rows"]], [18, 19, 21])
        self.assertEqual(r["outlook"], "possible")
        self.assertIn("2 of your 3", r["outlook_why"])
        self.assertEqual(r["book_by_grades"], {"0": 1, "1": 1, "2": 1, "3": 2})
        self.assertEqual(r["pending_total"], 5)

    def test_projected_disposal_follows_cap(self):
        r = poa.payday_report(build(), address=ME, own_txids=OWN, quorum=4, ttl=4, cap=1)
        by = {x["txid"]: x for x in r["own_rows"]}
        # rows due in (since, txid) order, one per close: since 18 -> E23? 18+4=22<=23 yes first, then 19 -> E24
        self.assertEqual(by[tx(4)[:16]]["projected_disposal_close"], 23)
        self.assertEqual(by[tx(2)[:16]]["projected_disposal_close"], 24)

    def test_outlook_unlikely_none_unknown(self):
        eps = build()
        r = poa.payday_report(eps, address=ME, own_txids=[tx(3)], quorum=4, ttl=4)
        self.assertEqual(r["outlook"], "unlikely"); self.assertIn("none is one seal from a jury", r["outlook_why"])
        r = poa.payday_report(eps, address=ME, own_txids=["feedface" * 8], quorum=4, ttl=4)
        self.assertEqual((r["outlook"], r["own_pending"]), ("none", 0))
        r = poa.payday_report(eps, address=ME, own_txids=[], quorum=4, ttl=4, own_known=False)
        self.assertEqual(r["outlook"], "unknown")

    def test_history_in_out_reward_and_passed_row(self):
        r = poa.payday_report(build(), address=ME, own_txids=OWN, quorum=4, ttl=4, last=3)
        h = {x["close"]: x for x in r["history"]}
        self.assertFalse(h[20]["in_challenge_eligible"]); self.assertEqual(h[20]["reward"], "0.000000")
        self.assertTrue(h[21]["in_challenge_eligible"]); self.assertEqual(h[21]["reward"], "1.500000")
        self.assertEqual(h[21]["passed_rows"], [tx(1)[:12]])
        self.assertFalse(h[22]["in_challenge_eligible"])
        self.assertEqual((h[22]["failed_rows"], h[22]["expired_rows"]), (1, 1))
        self.assertEqual(r["last_eligible_in_window"], 21)
        self.assertEqual(h[21]["flags"], [])

    def test_history_flags_are_not_strict_equality(self):
        eps = build()
        # eligible with no passed row of ours -> flagged but not an error; passed but not eligible -> flagged
        eps[2]["basis"]["challenge_eligible"].append(ME)
        eps[1]["basis"]["challenge_eligible"] = [OTHER]
        h = {x["close"]: x for x in poa.payday_report(eps, address=ME, own_txids=[], quorum=4, ttl=4, last=3)["history"]}
        self.assertIn("eligible_without_passed_row", h[22]["flags"])
        self.assertIn("passed_not_eligible", h[21]["flags"])

    def test_no_address_shows_book_only_and_never_leaks(self):
        r = poa.payday_report(build(), address="", own_txids=[], quorum=4, ttl=4, own_known=False)
        self.assertFalse(r["address_configured"]); self.assertIsNone(r["history"][-1]["in_challenge_eligible"])
        self.assertIsNone(r["history"][-1]["reward"])
        r = poa.payday_report(build(), address=ME, own_txids=OWN, quorum=4, ttl=4)
        self.assertNotIn(ME, json.dumps(r)); self.assertNotIn("pk_test_fake", json.dumps(r))
        self.assertNotIn(ME, poa.payday_line(r))

    def test_no_pending_snapshot_is_not_ok(self):
        self.assertFalse(poa.payday_report({"epochs": [{"epoch": 3, "basis": {}}]})["ok"])
        self.assertFalse(poa.payday_report({"epochs": []})["ok"])

    def test_line_form(self):
        r = poa.payday_report(build(), address=ME, own_txids=OWN, quorum=4, ttl=4)
        self.assertEqual(poa.payday_line(r), "payday E22: eligible at E22 no | own pending 3 (2 at 3+/4 grades, oldest expires E22) | next close: possible")

    def _run(self, **kw):
        eps = {"epochs": build()}
        calls, http = [], []

        def fake_api(method, path, **k):
            calls.append((method, path, k.get("need_key")))
            return eps if path == "/api/epochs" else {"grade_quorum": 4, "pending_ttl_epochs": 4}

        def fake_http(method, url, **k):
            http.append((method, url, dict(k.get("headers") or {})))
            if "/api/explorer/address/" in url:
                return json.dumps({"txs": [{"type": "challenge", "id": tx(2), "epoch": 19},
                                           {"type": "challenge", "id": tx(4), "epoch": 18},
                                           {"type": "transfer", "id": tx(99)}]}).encode()
            raise AssertionError("unexpected network call: " + url)
        ns = argparse.Namespace(address=kw.pop("address", ME), closes=3, log=kw.pop("log", ""), json=False, line=False, timeout=5)
        for k, v in kw.items():
            setattr(ns, k, v)
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=fake_api), mock.patch.object(poa, "http_request", side_effect=fake_http), \
             mock.patch.object(poa, "HANDOFF_LOG", NOLOG), contextlib.redirect_stdout(out):
            poa.cmd_payday(ns)
        return out.getvalue(), calls, http

    def test_cmd_text_keyless_header_free(self):
        txt, calls, http = self._run()
        self.assertIn("next close: possible", txt)
        self.assertIn("one_seal_from_jury", txt)
        self.assertNotIn(ME, txt)
        self.assertTrue(all(c[2] is False for c in calls))  # api_call never asked for the key
        self.assertEqual(len(http), 1)
        self.assertNotIn("X-Api-Key", http[0][2]); self.assertNotIn("pk_test_fake", json.dumps(http))
        self.assertTrue(http[0][1].endswith("/api/explorer/address/" + ME + "?sort=new"))

    def test_cmd_json_and_line(self):
        txt, _, _ = self._run(json=True)
        d = json.loads(txt)
        self.assertEqual((d["outlook"], d["own_pending"]), ("possible", 2))
        txt, _, _ = self._run(line=True)
        self.assertTrue(txt.startswith("payday E22: eligible at E22 no | own pending 2"))

    def test_cmd_without_address_makes_no_explorer_call(self):
        with mock.patch.object(poa, "local_address", return_value=""):
            txt, calls, http = self._run(address="")
        self.assertEqual(http, [])
        self.assertIn("next close: unknown", txt)

    def test_cmd_explorer_failure_is_unknown_not_none(self):
        eps = {"epochs": build()}
        ns = argparse.Namespace(address=ME, closes=3, log="", json=True, line=False, timeout=5)

        def fake_http(method, url, **k):
            raise OSError("boom")
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=lambda m, p, **k: eps if p == "/api/epochs" else {}), \
             mock.patch.object(poa, "http_request", side_effect=fake_http), mock.patch.object(poa, "HANDOFF_LOG", NOLOG), \
             contextlib.redirect_stdout(out):
            poa.cmd_payday(ns)
        self.assertEqual(json.loads(out.getvalue())["outlook"], "unknown")

    def test_cmd_error_exits_2(self):
        ns = argparse.Namespace(address="", closes=2, log="", json=False, line=False, timeout=5)
        with mock.patch.object(poa, "api_call", side_effect=lambda m, p, **k: {"epochs": []} if p == "/api/epochs" else {}), \
             mock.patch.object(poa, "HANDOFF_LOG", NOLOG), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
            poa.cmd_payday(ns)
        self.assertEqual(cm.exception.code, 2)

    def test_parser_registers_command(self):
        src = pathlib.Path(poa.__file__).read_text()
        self.assertIn('sub.add_parser("payday"', src)
        self.assertIn('args.command == "payday"', src)

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.40")


if __name__ == "__main__":
    unittest.main()
