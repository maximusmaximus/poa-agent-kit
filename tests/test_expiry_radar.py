"""Mocked tests for SUGGESTIONS.md #245 (forward expiry radar): `poa.py expiry-radar` and `poa.py payday --radar`
bucket `basis.pending` into the next 4 network deadline cohorts (`since = target_close - ttl`) by `grades_banked`
(0..3) and `panel>0` vs `panel=0`, compute `min_seats_to_quorum` (`1*b3 + 2*b2 + 3*b1 + 4*b0`), and flag the caller's
own pending rows inside those cohorts (no network, dummy key, never prints an address).
Run: python3 -m unittest tests/test_expiry_radar.py"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_er", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"  # dummy, not a real address
OTHER = "poa1OTHERXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"


def tx(i: int) -> str:
    return f"{i:04x}" + "a" * 60


def pend(since, seals=0, panel=0):
    row = {
        "kind": "short",
        "panel": [f"g{j}" for j in range(panel)],
        "grades": [{"grader": f"g{j}", "score": 2} for j in range(seals)],
    }
    if since is not None:
        row["since"] = since
    return row


def build_epochs():
    # Close E228, ttl=16, quorum=4.
    # Cohort due E229 -> since 213
    # Cohort due E230 -> since 214
    # Cohort due E231 -> since 215
    # Cohort due E232 -> since 216
    # Overdue (due <= E228) -> since 212 (due 228)
    # Beyond horizon (due > E232) -> since 220 (due 236)
    pending = {
        # Overdue (due E228)
        tx(1): pend(212, seals=2, panel=0),  # need 2
        # E229 (since 213): 4 rows -> b0=1(p0), b1=1(p0), b2=1(p>0), b3=1(p0) -> seats = 4+3+2+1 = 10, p0_seats = 4+3+1 = 8
        tx(10): pend(213, seals=0, panel=0),
        tx(11): pend(213, seals=1, panel=0),
        tx(12): pend(213, seals=2, panel=3),
        tx(13): pend(213, seals=3, panel=0),
        # E230 (since 214): 2 rows -> b0=1(p0), b3=1(p>0) -> seats = 4+1 = 5, p0_seats = 4
        tx(20): pend(214, seals=0, panel=0),
        tx(21): pend(214, seals=3, panel=4),
        # E231 (since 215): 0 rows
        # E232 (since 216): 1 row -> b2=1(p0) -> seats = 2, p0_seats = 2
        tx(30): pend(216, seals=2, panel=0),
        # Beyond horizon (since 220 -> due E236)
        tx(40): pend(220, seals=1, panel=4),
        # Missing since
        tx(50): pend(None, seals=0, panel=0),
    }
    e227 = {"epoch": 227, "rewards": {OTHER: 1.0}, "basis": {"challenge_eligible": [OTHER], "pending": {tx(99): pend(213, 1, 0)}, "settled": []}}
    e228 = {"epoch": 228, "rewards": {ME: 2.0, OTHER: 1.0}, "basis": {"challenge_eligible": [ME, OTHER], "pending": pending, "settled": []}}
    return [e227, e228]


class ExpiryRadarTests(unittest.TestCase):
    def test_cohorts_counts_seats_and_own_rows(self):
        own = [tx(1), tx(10), tx(12)[:12], tx(12), tx(40)]  # overdue, E229 p0, E229 p>0 (dup), beyond horizon
        r = poa.expiry_radar_report(build_epochs(), horizon=4, quorum=4, ttl=16, own_txids=own, own_known=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["version"], poa.EXPIRY_RADAR_VERSION)
        self.assertEqual(r["close"], 228)
        self.assertEqual(r["pending_total"], 10)
        self.assertEqual(r["beyond_horizon_rows"], 1)
        self.assertEqual(r["missing_since_rows"], 1)

        # Overdue
        od = r["overdue"]
        self.assertEqual(od["total"], 1)
        self.assertEqual(od["panel_eq_0"], 1)
        self.assertEqual(od["min_seats_to_quorum"], 2)
        self.assertEqual(od["own_count"], 1)
        self.assertEqual(od["own_rows"][0]["txid"], tx(1)[:16])

        # Cohorts E229..E232
        self.assertEqual([c["target_close"] for c in r["cohorts"]], [229, 230, 231, 232])
        c229, c230, c231, c232 = r["cohorts"]
        self.assertEqual((c229["since"], c229["closes_left"], c229["total"]), (213, 1, 4))
        self.assertEqual((c229["panel_gt_0"], c229["panel_eq_0"]), (1, 3))
        self.assertEqual(c229["by_grades"], {"0": 1, "1": 1, "2": 1, "3": 1})
        self.assertEqual(c229["panel_eq_0_by_grades"], {"0": 1, "1": 1, "2": 0, "3": 1})
        self.assertEqual(c229["panel_gt_0_by_grades"], {"0": 0, "1": 0, "2": 1, "3": 0})
        self.assertEqual((c229["min_seats_to_quorum"], c229["min_seats_panel_eq_0"]), (10, 8))
        self.assertEqual(c229["own_count"], 2)
        self.assertEqual([x["txid"] for x in c229["own_rows"]], sorted([tx(10)[:16], tx(12)[:16]]))

        self.assertEqual((c230["total"], c230["panel_gt_0"], c230["panel_eq_0"]), (2, 1, 1))
        self.assertEqual((c230["min_seats_to_quorum"], c230["min_seats_panel_eq_0"]), (5, 4))
        self.assertEqual((c231["total"], c231["min_seats_to_quorum"]), (0, 0))
        self.assertEqual((c232["total"], c232["min_seats_to_quorum"]), (1, 2))

        # Totals across horizon (excludes overdue, beyond, missing_since)
        t = r["totals"]
        self.assertEqual(t["rows"], 7)
        self.assertEqual((t["panel_gt_0"], t["panel_eq_0"]), (2, 5))
        self.assertEqual(t["by_grades"], {"0": 2, "1": 1, "2": 2, "3": 2})
        self.assertEqual((t["min_seats_to_quorum"], t["min_seats_panel_eq_0"]), (17, 14))
        self.assertEqual(t["own_count"], 2)

        # Never leaks address
        self.assertNotIn(ME, json.dumps(r))
        self.assertNotIn(OTHER, json.dumps(r))

    def test_single_close_dict_and_explicit_close_selection(self):
        eps = build_epochs()
        r_single = poa.expiry_radar_report(eps[1], horizon=2, quorum=4, ttl=16)
        self.assertTrue(r_single["ok"])
        self.assertEqual(r_single["close"], 228)
        self.assertEqual(len(r_single["cohorts"]), 2)

        r_227 = poa.expiry_radar_report(eps, close=227, horizon=2, quorum=4, ttl=16)
        self.assertTrue(r_227["ok"])
        self.assertEqual(r_227["close"], 227)
        self.assertEqual(r_227["cohorts"][1]["target_close"], 229)
        self.assertEqual(r_227["cohorts"][1]["total"], 1)

        r_missing = poa.expiry_radar_report(eps, close=999)
        self.assertFalse(r_missing["ok"])
        self.assertIn("E999", r_missing["error"])

        r_empty = poa.expiry_radar_report({"epochs": [{"epoch": 1, "basis": {}}]})
        self.assertFalse(r_empty["ok"])

    def test_formatters_and_no_address_leak(self):
        r = poa.expiry_radar_report(build_epochs(), own_txids=[tx(10)], own_known=True)
        line = poa.expiry_radar_line(r)
        self.assertIn("expiry-radar E228 (next 4):", line)
        self.assertIn("E229=4(p0=3,seats=10)", line)
        self.assertIn("total=7 p0=5 seats=17 overdue=1 own=1", line)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            poa.print_expiry_radar(r)
        out = buf.getvalue()
        self.assertIn("expiry-radar @ E228", out)
        self.assertIn("overdue (due <= E228): 1 rows", out)
        self.assertIn("your flagged rows inside radar window:", out)
        self.assertIn("panel=0 AT RISK", out)
        self.assertNotIn(ME, out)

        err_line = poa.expiry_radar_line({"ok": False, "error": "boom"})
        self.assertIn("unavailable (boom)", err_line)

    def test_cli_offline_file_and_mocked_network(self):
        eps = build_epochs()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump({"epochs": eps}, tf)
            fname = tf.name
        try:
            args = argparse.Namespace(
                close=None, horizon=4, quorum=4, ttl=16, address="", log="",
                file=fname, closes=2, json=True, line=False, timeout=30,
            )
            buf = io.StringIO()
            with mock.patch.object(poa, "api_call", side_effect=AssertionError("should not call network")), \
                 mock.patch.object(poa, "read_epochs", side_effect=AssertionError("should not call network")), \
                 mock.patch.object(poa, "local_address", return_value=""), \
                 contextlib.redirect_stdout(buf):
                poa.cmd_expiry_radar(args)
            data = json.loads(buf.getvalue())
            self.assertTrue(data["ok"])
            self.assertEqual(data["totals"]["rows"], 7)
            self.assertEqual(data["totals"]["min_seats_to_quorum"], 17)
        finally:
            os.unlink(fname)

        # Mocked network path (no --file)
        args_net = argparse.Namespace(
            close=None, horizon=4, quorum=None, ttl=None, address=ME, log="",
            file="", closes=2, json=False, line=True, timeout=30,
        )
        buf2 = io.StringIO()
        with mock.patch.object(poa, "api_call", return_value={"grade_quorum": 4, "pending_ttl_epochs": 16}) as m_api, \
             mock.patch.object(poa, "read_epochs", return_value={"epochs": eps}) as m_ep, \
             mock.patch.object(poa, "own_answer_candidates", return_value={tx(10): "log"}), \
             contextlib.redirect_stdout(buf2):
            poa.cmd_expiry_radar(args_net)
        m_api.assert_called_once()
        self.assertFalse(m_api.call_args.kwargs.get("need_key", True))
        m_ep.assert_called_once()
        self.assertIn("E229=4(p0=3,seats=10)", buf2.getvalue())
        self.assertNotIn(ME, buf2.getvalue())

    def test_payday_radar_flag_integration(self):
        eps = build_epochs()
        args = argparse.Namespace(
            address=ME, closes=4, log="", json=True, line=False, timeout=30, radar=True,
        )
        buf = io.StringIO()
        with mock.patch.object(poa, "api_call", return_value={"grade_quorum": 4, "pending_ttl_epochs": 16}), \
             mock.patch.object(poa, "read_epochs", return_value={"epochs": eps}), \
             mock.patch.object(poa, "own_answer_candidates", return_value={tx(10): "log"}), \
             contextlib.redirect_stdout(buf):
            poa.cmd_payday(args)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertIn("expiry_radar", data)
        self.assertEqual(data["expiry_radar"]["totals"]["rows"], 7)
        self.assertEqual(data["expiry_radar"]["totals"]["min_seats_to_quorum"], 17)
        self.assertNotIn(ME, buf.getvalue())


    def test_v2_calibration_stratum_standardization_and_dual_rates(self):
        # E229 (just-closed cohort since=213, due=E229) joined from E228 pending -> E229 settled:
        #   b3_p0: 4 rows -> 2 passed, 1 failed (verdict=3/4=75.0%, pass=2/4=50.0%), 1 expired (empty jury)
        #   b3_p1: 2 rows -> 2 passed (verdict=100.0%, pass=100.0%)
        #   lt3 (b1_p0): 4 rows -> 0 passed, 0 failed, 4 expired (verdict=0.0%, pass=0.0%)
        # Overall raw: 5 verdicts / 10 = 50.0%, 4 passes / 10 = 40.0%, 5 expired (5/5 empty jury)
        # Prior min_seats for since=213: 4*1 + 2*1 + 4*3 = 18 -> settled/needed = 5/18 = 0.2778
        #
        # Next deadline cohort at E229 is E230 (since=214):
        #   b3_p0: 2 rows (expected verdicts 1.5, passes 1.0)
        #   b3_p1: 0 rows
        #   b1_p0: 2 rows (expected verdicts 0.0, passes 0.0)
        #   b2_p0: 1 row (zero-prior cell -> falls back to pooled lt3 rate 0.0, fallback_rows=1)
        # Total current_n = 5 -> std_verdict_rate = 1.5/5 = 0.30, std_pass_rate = 1.0/5 = 0.20
        # mix_shift_pp = (0.30 - 0.50) * 100 = -20.0
        prev_pending = {}
        settled = []
        # b3_p0 (4 rows)
        for i in range(100, 104):
            prev_pending[tx(i)] = pend(213, seals=3, panel=0)
        settled.append({"answer": tx(100), "passed": True, "expired": False, "jury": ["g1", "g2", "g3", "g4"]})
        settled.append({"answer": tx(101), "passed": True, "expired": False, "jury": ["g1", "g2", "g3", "g4"]})
        settled.append({"answer": tx(102), "passed": False, "expired": False, "jury": ["g1", "g2", "g3", "g4"]})
        settled.append({"answer": tx(103), "passed": False, "expired": True, "jury": []})
        # b3_p1 (2 rows)
        for i in range(110, 112):
            prev_pending[tx(i)] = pend(213, seals=3, panel=4)
            settled.append({"answer": tx(i), "passed": True, "expired": False, "jury": ["g1", "g2", "g3", "g4"]})
        # b1_p0 (4 rows -> all expired)
        for i in range(120, 124):
            prev_pending[tx(i)] = pend(213, seals=1, panel=0)
            settled.append({"answer": tx(i), "passed": False, "expired": True, "jury": []})

        # Next cohort (since=214, due E230): 3 carried over from E228 + 2 first_close in E229
        # tx(200): carried over, was seals=1 panel=0 -> now seals=3 panel=0 (+2 dealt)
        # tx(201): carried over, was seals=2 panel=0 -> now seals=3 panel=0 (+1 dealt)
        # tx(202): carried over, was seals=1 panel=0 -> now seals=1 panel=0 (+0 dealt)
        # tx(203): first_close, seals=1 panel=0 (+1 dealt)
        # tx(204): first_close, seals=2 panel=0 (+2 dealt)
        # tx(205): was in E228 since=214 (seals=2, panel=0) and settled early at E229 with 4-seat jury (+2 dealt, empty->seated!)
        prev_pending[tx(200)] = pend(214, seals=1, panel=0)
        prev_pending[tx(201)] = pend(214, seals=2, panel=0)
        prev_pending[tx(202)] = pend(214, seals=1, panel=0)
        prev_pending[tx(205)] = pend(214, seals=2, panel=0)
        settled.append({"answer": tx(205), "passed": True, "expired": False, "jury": ["g1", "g2", "g3", "g4"]})

        cur_pending = {
            tx(200): pend(214, seals=3, panel=0),
            tx(201): pend(214, seals=3, panel=0),
            tx(202): pend(214, seals=1, panel=0),
            tx(203): pend(214, seals=1, panel=0),
            tx(204): pend(214, seals=2, panel=0),
            # E231 cohort (since=215): 1 carried row that moved from panel=0 to panel=3
            tx(300): pend(215, seals=2, panel=3),
        }
        prev_pending[tx(300)] = pend(215, seals=1, panel=0)

        eps = [
            {"epoch": 228, "basis": {"pending": prev_pending, "settled": []}},
            {"epoch": 229, "basis": {"pending": cur_pending, "settled": settled}},
        ]
        r = poa.expiry_radar_report(eps, horizon=4, quorum=4, ttl=16, own_txids=[tx(200)], own_known=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["version"], "er-2")

        # Cohort E230 (since=214): demand=1+1+3+3+2=10, dealt=2+1+0+1+2+2=8
        c230 = r["cohorts"][0]
        self.assertEqual(c230["target_close"], 230)
        self.assertEqual((c230["first_close"], c230["carried_over"]), (2, 3))
        self.assertEqual(c230["min_seats_to_quorum"], 10)
        self.assertEqual(c230["dealt_since_prev"], 8)
        self.assertAlmostEqual(c230["dealt_to_needed"], 0.8, places=4)
        self.assertEqual((c230["prev_panel_eq_0"], c230["empty_to_seated"]), (4, 1))
        self.assertAlmostEqual(c230["empty_to_seated_rate"], 0.25, places=4)

        # Cohort E231 (since=215): panel=0 -> panel=3 conversion
        c231 = r["cohorts"][1]
        self.assertEqual((c231["prev_panel_eq_0"], c231["empty_to_seated"]), (1, 1))
        self.assertAlmostEqual(c231["empty_to_seated_rate"], 1.0, places=4)

        # Calibration checks
        cal = r["calibration"]
        self.assertIsNotNone(cal)
        self.assertEqual(cal["prev_close"], 228)
        self.assertEqual(cal["just_closed_since"], 213)
        self.assertEqual((cal["prior_cohort_rows"], cal["prior_cohort_min_seats"]), (10, 18))
        self.assertEqual((cal["passed"], cal["failed"], cal["expired"], cal["verdicts"]), (4, 1, 5, 5))
        self.assertEqual(cal["empty_jury_expiries"], 5)
        self.assertAlmostEqual(cal["settled_to_needed"], round(5 / 18, 4), places=4)
        self.assertAlmostEqual(cal["raw_verdict_rate"], 0.5, places=4)
        self.assertAlmostEqual(cal["raw_pass_rate"], 0.4, places=4)

        # Summary strata dual n and dual rates
        sm = {s["key"]: s for s in cal["summary_strata"]}
        self.assertEqual((sm["b3_p0"]["prior_n"], sm["b3_p0"]["current_n"]), (4, 2))
        self.assertAlmostEqual(sm["b3_p0"]["verdict_rate"], 0.75, places=4)
        self.assertAlmostEqual(sm["b3_p0"]["pass_rate"], 0.5, places=4)
        self.assertEqual((sm["b3_p1"]["prior_n"], sm["b3_p1"]["current_n"]), (2, 0))
        self.assertAlmostEqual(sm["b3_p1"]["verdict_rate"], 1.0, places=4)
        self.assertEqual((sm["lt3"]["prior_n"], sm["lt3"]["current_n"]), (4, 3))
        self.assertAlmostEqual(sm["lt3"]["verdict_rate"], 0.0, places=4)

        # Forecast for E230
        fc = cal["next_close_forecast"]
        self.assertEqual(fc["target_close"], 230)
        self.assertEqual(fc["current_n"], 5)
        self.assertEqual(fc["fallback_rows"], 1)  # b2_p0 had 0 prior, fell back to lt3
        self.assertAlmostEqual(fc["std_verdict_rate"], 0.3, places=4)
        self.assertAlmostEqual(fc["std_pass_rate"], 0.2, places=4)
        self.assertAlmostEqual(fc["expected_verdicts"], 1.5, places=2)
        self.assertAlmostEqual(fc["expected_passes"], 1.0, places=2)
        self.assertAlmostEqual(fc["expected_expiries"], 3.5, places=2)
        self.assertAlmostEqual(fc["mix_shift_pp"], -20.0, places=2)

        # Overall conversion: E230 (1/4) + E231 (1/1) + just-closed E229 (3/8: 3 of 4 b3_p0 settled, 0 of 4 b1_p0) = 5/13
        self.assertEqual((cal["conversion"]["empty_to_seated"], cal["conversion"]["prev_panel_eq_0"]), (5, 13))

        # Formatters include calibration cleanly
        line = poa.expiry_radar_line(r)
        self.assertIn("raw_vr=50.0%", line)
        self.assertIn("std_vr=30.0%", line)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            poa.print_expiry_radar(r)
        out = buf.getvalue()
        self.assertIn("demand stock", out)
        self.assertIn("dealt/need", out)
        self.assertIn("calibration (E228 pending -> E229 settled", out)
        self.assertIn("std_verdict_rate=30.0% (mix_shift=-20.0 pp)", out)
        self.assertIn("empty->seated conversion", out)
        self.assertNotIn(ME, out)

    def test_v2_quality_risk_flag_and_single_close_degradation(self):
        # Single close: calibration must be None, age/dealt fields None, quality_risk still works
        single = {
            "epoch": 228,
            "basis": {
                "pending": {
                    tx(1): {"since": 213, "panel": [], "grades": [{"grader": "g1", "score": 1}, {"grader": "g2", "score": 2}]},
                    tx(2): {"since": 213, "panel": ["g1"], "grades": [{"grader": "g1", "score": 3}, {"grader": "g2", "score": 2}]},
                    tx(3): {"since": 213, "panel": [], "grades": []},
                },
                "settled": [],
            },
        }
        r = poa.expiry_radar_report(single, horizon=2, quorum=4, ttl=16, own_txids=[tx(1), tx(2)], own_known=True, quality_risk=True)
        self.assertTrue(r["ok"])
        self.assertIsNone(r["calibration"])
        c229 = r["cohorts"][0]
        self.assertIsNone(c229["first_close"])
        self.assertIsNone(c229["dealt_since_prev"])
        self.assertEqual(c229["quality_risk_count"], 1)
        self.assertEqual(r["totals"]["quality_risk_count"], 1)

        own_map = {x["txid"]: x for x in c229["own_rows"]}
        self.assertTrue(own_map[tx(1)[:16]]["quality_risk"])
        self.assertAlmostEqual(own_map[tx(1)[:16]]["mean_score"], 1.5, places=2)
        self.assertFalse(own_map[tx(2)[:16]]["quality_risk"])
        self.assertAlmostEqual(own_map[tx(2)[:16]]["mean_score"], 2.5, places=2)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            poa.print_expiry_radar(r)
        out = buf.getvalue()
        self.assertIn("qrisk", out)
        self.assertIn("panel=0 AT RISK + LOW_SCORE", out)
        self.assertIn("fetch >=2 closes", out)

    def test_dispatch_and_version(self):
        src = (pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py").read_text(encoding="utf-8")
        self.assertIn('args.command == "expiry-radar"', src)
        self.assertIn('"--quality-risk"', src)
        self.assertEqual(poa.KIT_VERSION, "1.9.51")


if __name__ == "__main__":
    unittest.main()
