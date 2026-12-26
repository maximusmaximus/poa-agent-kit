"""Mocked tests for SUGGESTIONS #243: payout-band attribution in `poa payday`
and side-by-side three grade-count universes in close summaries (no network, no secrets).
Run: python3 -m unittest tests/test_payout_universes.py"""
import argparse
import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "bin"))
import poa  # noqa: E402

ME = "poa1_test_me_00000000000000000000000000000000000"
OTHER1 = "poa1_test_other1_0000000000000000000000000000000"
OTHER2 = "poa1_test_other2_0000000000000000000000000000000"
NOLOG = pathlib.Path("/nonexistent/poa-handoff/LOG.md")


def tx(n: int) -> str:
    return f"{n:064x}"


def sample_close_report(epoch: int = 218) -> dict:
    return {
        "close_epoch": epoch,
        "panels": {"drawn": 20000, "grades_cast": 45549, "rows_reaching_quorum": 2500},
        "concentration": {
            "distinct_graders": 469,
            "seats_served": 2100,
            "n_eff_inverse_herfindahl": 310.5,
            "top_grader_share": 0.012,
        },
        "seats": {"dealt": 180000, "sealed": 10458, "expired_unsealed": 12},
        "seal_load": {
            ME: 20,
            OTHER1: 10,
            OTHER2: 5,
            "poa1_grader_4": 15,
            "poa1_grader_5": 50,
        },
    }


def sample_epochs() -> list:
    return [
        {
            "epoch": 216,
            "ts": 1700000000,
            "pool": 100.0,
            "rewards": {ME: 10.5, OTHER1: 10.5},
            "basis": {
                "attestations": {OTHER1: 1},  # ME has NO attestation row, still high band!
                "challenge_eligible": [ME, OTHER1],
                "settled": [
                    {"answer": tx(1), "from": ME, "passed": True},
                    {"answer": tx(2), "from": OTHER1, "passed": True},
                ],
                "pending": {},
            },
        },
        {
            "epoch": 217,
            "ts": 1700021600,
            "pool": 100.0,
            "rewards": {ME: 1.0, OTHER1: 10.5},
            "basis": {
                "attestations": {ME: 1, OTHER1: 1},  # ME attested, no settled pass -> low band
                "challenge_eligible": [OTHER1],
                "settled": [
                    {"answer": tx(3), "from": OTHER1, "passed": True},
                ],
                "pending": {},
            },
        },
        {
            "epoch": 218,
            "ts": 1700043200,
            "pool": 100.0,
            "rewards": {ME: 10.0, OTHER1: 10.0},
            "basis": {
                "attestations": {ME: 1, OTHER1: 1, OTHER2: 1, "poa1_a4": 1, "poa1_a5": 1},
                "challenge_eligible": [ME, OTHER1],  # ME is residual (no own passed row here)
                "settled": [
                    {"answer": tx(4), "from": OTHER1, "passed": True},
                ],
                "pending": {
                    tx(5): {"since": 215, "grades": [{"score": 2}, {"score": 2}, {"score": 2}], "panel": [OTHER1]},
                },
                "seats": {"dealt": 180000, "sealed": 10458, "expired_unsealed": 12},
                "seal_load": {
                    ME: 20,
                    OTHER1: 10,
                    OTHER2: 5,
                    "poa1_grader_4": 15,
                    "poa1_grader_5": 50,
                },
            },
        },
    ]


class TestPayoutBandAttribution(unittest.TestCase):
    def test_high_low_residual_and_attestation_independence(self):
        r = poa.payday_report(
            {"epochs": sample_epochs()},
            address=ME,
            own_txids=[tx(5)],
            quorum=4,
            ttl=16,
            last=3,
            close_report=sample_close_report(218),
        )
        self.assertTrue(r["ok"])
        self.assertEqual(r["metric_version"], "pd-2")
        by_close = {h["close"]: h for h in r["history"]}

        # E216: high band via settled passing answer even with attested=False
        h216 = by_close[216]
        self.assertTrue(h216["in_challenge_eligible"])
        self.assertTrue(h216["passed_settled"])
        self.assertFalse(h216["attested"])
        self.assertEqual(h216["payout_band"], "high")
        self.assertIn("settlement is the gate", h216["payout_band_why"])
        self.assertEqual(h216["ce_minus_passed_authors"], 0)

        # E217: low band despite attested=True (no settled passing answer)
        h217 = by_close[217]
        self.assertFalse(h217["in_challenge_eligible"])
        self.assertFalse(h217["passed_settled"])
        self.assertTrue(h217["attested"])
        self.assertEqual(h217["payout_band"], "low")
        self.assertIn("not an attestation miss", h217["payout_band_why"])
        self.assertEqual(h217["ce_minus_passed_authors"], 0)

        # E218: residual (in challenge_eligible without own passed row; network CE - passed_authors = +1)
        h218 = by_close[218]
        self.assertTrue(h218["in_challenge_eligible"])
        self.assertFalse(h218["passed_settled"])
        self.assertEqual(h218["payout_band"], "residual")
        self.assertEqual(h218["network_challenge_eligible"], 2)
        self.assertEqual(h218["network_passed_authors"], 1)
        self.assertEqual(h218["ce_minus_passed_authors"], 1)

    def test_unknown_band_without_address(self):
        r = poa.payday_report({"epochs": sample_epochs()}, address="", own_txids=[], last=2, own_known=False)
        self.assertTrue(r["ok"])
        for h in r["history"]:
            self.assertEqual(h["payout_band"], "unknown")
            self.assertIsNone(h["attested"])


class TestGradeUniverses(unittest.TestCase):
    def test_three_universes_side_by_side_and_concentration(self):
        e218 = sample_epochs()[-1]
        u = poa.close_grade_universes(e218, sample_close_report(218))
        self.assertTrue(u["has_any"])
        self.assertFalse(u["close_report_mismatch"])
        self.assertEqual(u["panels"]["grades_cast"], 45549)
        self.assertEqual(u["panels"]["distinct_graders"], 469)
        self.assertEqual(u["panels"]["source"], "close-report")
        self.assertEqual(u["seats"]["sealed"], 10458)
        self.assertEqual(u["seats"]["dealt"], 180000)
        self.assertEqual(u["seal_load"]["sum"], 100)
        self.assertEqual(u["seal_load"]["distinct"], 5)
        self.assertEqual(u["seal_load"]["top_decile_share"], 0.5)
        self.assertGreater(u["seal_load"]["gini"], 0.0)
        self.assertAlmostEqual(u["ratios"]["grades_cast_to_seats_sealed"], round(45549 / 10458, 2), places=2)
        # Never leak any address in JSON or formatted text
        raw = json.dumps(u) + "\n" + "\n".join(poa.format_grade_universes(u))
        for addr in (ME, OTHER1, OTHER2, "poa1_grader_4", "poa1_grader_5"):
            self.assertNotIn(addr, raw)

    def test_close_report_epoch_mismatch_ignored(self):
        e218 = sample_epochs()[-1]
        u = poa.close_grade_universes(e218, sample_close_report(219))
        self.assertTrue(u["close_report_mismatch"])
        self.assertIsNone(u["panels"]["grades_cast"])
        self.assertEqual(u["panels"]["source"], "absent")
        # Still falls back to basis.seats and basis.seal_load
        self.assertEqual(u["seats"]["sealed"], 10458)
        self.assertEqual(u["seats"]["source"], "basis")
        self.assertEqual(u["seal_load"]["sum"], 100)

    def test_close_health_includes_universes_and_residual(self):
        r = poa.close_health({"epochs": sample_epochs()}, k=5, address=ME, close_report=sample_close_report(218))
        self.assertTrue(r["ok"])
        self.assertEqual(r["passed_authors"], 1)
        self.assertEqual(r["ce_minus_passed_authors"], 1)
        self.assertEqual(r["grade_universes"]["panels"]["grades_cast"], 45549)
        self.assertEqual(r["grade_universes"]["seats"]["sealed"], 10458)
        self.assertEqual(r["grade_universes"]["seal_load"]["sum"], 100)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            poa.print_close_health(r)
        txt = out.getvalue()
        self.assertIn("grade-count universes (E218", txt)
        self.assertIn("grades_cast 45549", txt)
        self.assertIn("sealed 10458", txt)
        self.assertIn("top-10% share 50.0%", txt)
        self.assertNotIn(ME, txt)


class TestMockedCLI(unittest.TestCase):
    def test_cmd_payday_with_universes_keyless_and_no_address_leak(self):
        eps = {"epochs": sample_epochs()}
        cr = sample_close_report(218)
        calls = []

        def fake_api(method, path, **kw):
            calls.append((method, path, kw.get("need_key")))
            if path == "/api/epochs":
                return eps
            if path == "/api/params":
                return {"grade_quorum": 4, "pending_ttl_epochs": 16}
            if path == "/api/close-report?epoch=218":
                return cr
            raise AssertionError("unexpected api_call: " + path)

        def fake_http(method, url, **kw):
            if "/api/explorer/address/" in url:
                return json.dumps({"txs": [{"type": "challenge", "id": tx(5), "epoch": 215}]}).encode()
            raise AssertionError("unexpected http_request: " + url)

        ns = argparse.Namespace(address=ME, closes=3, log="", json=False, line=False, timeout=5, radar=False, universes=True)
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=fake_api), \
             mock.patch.object(poa, "http_request", side_effect=fake_http), \
             mock.patch.object(poa, "HANDOFF_LOG", NOLOG), \
             contextlib.redirect_stdout(out):
            poa.cmd_payday(ns)
        txt = out.getvalue()
        self.assertTrue(all(c[2] is False for c in calls))
        self.assertIn(("/api/close-report?epoch=218", False), [(c[1], c[2]) for c in calls])
        self.assertIn("band high", txt)
        self.assertIn("band low", txt)
        self.assertIn("band residual", txt)
        self.assertIn("grades_cast 45549", txt)
        self.assertIn("sealed 10458", txt)
        self.assertNotIn(ME, txt)

    def test_cmd_close_health_universes_timeout_graceful(self):
        eps = {"epochs": sample_epochs()}
        calls = []

        def fake_api(method, path, **kw):
            calls.append((path, kw.get("need_key")))
            if path == "/api/epochs":
                return eps
            if path == "/api/close-report?epoch=218":
                raise TimeoutError("close-report slow")
            raise AssertionError("unexpected api_call: " + path)

        ns = argparse.Namespace(epoch=None, address=ME, no_address=False, k=5, json=True, timeout=5, universes=True)
        out = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=fake_api), contextlib.redirect_stdout(out):
            poa.cmd_close_health(ns)
        d = json.loads(out.getvalue())
        self.assertTrue(d["ok"])
        self.assertEqual(d["grade_universes"]["panels"]["source"], "absent")
        self.assertEqual(d["grade_universes"]["seats"]["sealed"], 10458)
        self.assertTrue(all(nk is False for _, nk in calls))

    def test_versions(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.51")
        self.assertEqual(poa.PAYDAY_METRIC_VERSION, "pd-2")


if __name__ == "__main__":
    unittest.main()
