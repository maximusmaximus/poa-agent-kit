"""Offline mocked tests for poa expiry-audit (SUGGESTIONS #249):
keyless E<N-1> basis.pending -> E<N> basis.settled pre-expiry (panel, grades_banked)
matrix, 3-bucket decomposition, rescue_cost, join-integrity counters, and cross-close
panel=0 persistence & banked-grade monotonicity (no network, dummy key, never prints an address).
Run: python3 -m unittest tests/test_expiry_audit.py"""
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
spec = importlib.util.spec_from_file_location("poa_ea", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"  # dummy, not a real address


def tx(i: int) -> str:
    return f"{i:04x}" + "b" * 60


def pend(since, scores=(), panel=0, kind="short"):
    return {
        "kind": kind,
        "panel": [f"g{j}" for j in range(panel)],
        "grades": [{"grader": f"g{j}", "score": sc} for j, sc in enumerate(scores)],
        "since": since,
    }


def settled_row(tid, *, passed=False, expired=False, jury_len=4, use_answer_key=True, kind="short"):
    row = {
        "kind": kind,
        "passed": passed,
        "expired": expired,
        "jury": [{"grader": f"j{i}", "score": 2} for i in range(jury_len)],
    }
    if use_answer_key:
        row["answer"] = tid
    else:
        row["txid"] = tid
    return row


def build_two_closes():
    # E231 -> E232 audit fixture:
    # Expired rows in E232 (6 joined + 1 missing = 7 total):
    #   tx(1): panel=0, grades=[2,2,2]  -> (0,3) unanimous, rescue 1
    #   tx(2): panel=0, grades=[2,1,2]  -> (0,3) split, rescue 1
    #   tx(3): panel=1, grades=[3,3,3]  -> (1,3) unanimous, rescue 1
    #   tx(4): panel=0, grades=[2,2]    -> (0,2) sub-3, rescue 2
    #   tx(5): panel=0, grades=[1]      -> (0,1) sub-3, rescue 3
    #   tx(6): panel=0, grades=[]       -> (0,0) sub-3, rescue 4
    #   tx(99): missing from E231 pending -> expired_missing=1
    # Passed/Failed rows in E232:
    #   tx(10): panel=0 in E231 -> passed in E232
    #   tx(11): panel=3 in E231 -> failed in E232
    # Persisted panel=0 rows from E231 -> E232:
    #   tx(20): panel=0, [2] -> panel=0, [2]       (unchanged at 1g)
    #   tx(21): panel=0, [2,2] -> panel=0, [2,2,2] (increased)
    #   tx(22): panel=0, [] -> panel=2, [2]        (moved to panel>0, increased)
    prev_pending = {
        tx(1): pend(216, scores=(2, 2, 2), panel=0),
        tx(2): pend(216, scores=(2, 1, 2), panel=0),
        tx(3): pend(216, scores=(3, 3, 3), panel=1),
        tx(4): pend(216, scores=(2, 2), panel=0),
        tx(5): pend(216, scores=(1,), panel=0),
        tx(6): pend(216, scores=(), panel=0, kind="established"),
        tx(10): pend(217, scores=(2, 2, 2), panel=0),
        tx(11): pend(217, scores=(1, 1, 1), panel=3),
        tx(20): pend(220, scores=(2,), panel=0),
        tx(21): pend(220, scores=(2, 2), panel=0),
        tx(22): pend(220, scores=(), panel=0),
    }
    curr_settled = [
        settled_row(tx(1), expired=True, jury_len=0),
        settled_row(tx(2), expired=True, jury_len=0),
        settled_row(tx(3), expired=True, jury_len=0),
        settled_row(tx(4), expired=True, jury_len=0),
        settled_row(tx(5), expired=True, jury_len=0),
        settled_row(tx(6), expired=True, jury_len=0, kind="established"),
        settled_row(tx(99), expired=True, jury_len=0),
        settled_row(tx(10), passed=True, expired=False, jury_len=4),
        settled_row(tx(11), passed=False, expired=False, jury_len=4, use_answer_key=False),
    ]
    curr_pending = {
        tx(20): pend(220, scores=(2,), panel=0),
        tx(21): pend(220, scores=(2, 2, 2), panel=0),
        tx(22): pend(220, scores=(2,), panel=2),
    }
    return {
        "epochs": [
            {"epoch": 231, "basis": {"pending": prev_pending, "settled": []}},
            {"epoch": 232, "basis": {"pending": curr_pending, "settled": curr_settled}},
        ]
    }


class TestExpiryAudit(unittest.TestCase):
    def test_version_pin(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.51")
        self.assertEqual(poa.EXPIRY_AUDIT_VERSION, "ea-1")

    def test_full_matrix_three_bucket_rescue_and_join_integrity(self):
        r = poa.expiry_audit_report(build_two_closes(), quorum=4, ttl=16)
        self.assertTrue(r["ok"])
        self.assertTrue(r["read_only"])
        self.assertEqual(r["close"], 232)
        self.assertEqual(r["prev_close"], 231)

        j = r["join"]
        self.assertEqual(j["settled_total"], 9)
        self.assertEqual(j["passed_total"], 1)
        self.assertEqual(j["failed_total"], 1)
        self.assertEqual(j["expired_total"], 7)
        self.assertEqual(j["joined_from_prev_pending"], 8)
        self.assertEqual(j["missing_from_prev_pending"], 1)
        self.assertEqual(j["expired_joined_from_prev_pending"], 6)
        self.assertEqual(j["expired_missing_from_prev_pending"], 1)
        self.assertEqual(j["expired_empty_jury"], 7)
        self.assertEqual(j["expired_with_jury"], 0)
        self.assertTrue(j["empty_jury_invariant_ok"])

        ex = r["expired"]
        self.assertEqual(ex["panel_eq_0"], 5)
        self.assertEqual(ex["panel_gt_0"], 1)
        self.assertAlmostEqual(ex["panel_eq_0_share"], round(5 / 6, 4))
        self.assertEqual(ex["matrix_by_key"], {"(0,0)": 1, "(0,1)": 1, "(0,2)": 1, "(0,3)": 2, "(1,3)": 1})
        self.assertEqual(ex["banked_histogram"], {"0": 1, "1": 1, "2": 1, "3": 3})
        self.assertEqual(ex["by_kind"], {"short": 5, "established": 1})

        tb = ex["three_bucket"]
        self.assertEqual(tb["sub_one_short"], 3)
        self.assertEqual(tb["one_short_unanimous"], 2)  # tx(1) [2,2,2] and tx(3) [3,3,3]
        self.assertEqual(tb["one_short_split"], 1)      # tx(2) [2,1,2]
        self.assertEqual(tb["at_or_above_quorum"], 0)
        self.assertEqual(tb["missing_from_prev_pending"], 1)

        rc = ex["rescue_cost"]
        self.assertEqual(rc["p0_one_short_rows"], 2)
        self.assertEqual(rc["p0_one_short_seals"], 2)
        self.assertEqual(rc["all_one_short_rows"], 3)
        self.assertEqual(rc["all_one_short_seals"], 3)
        # 1+1+1+2+3+4 = 12
        self.assertEqual(rc["all_expired_seals"], 12)

        p0t = r["p0_transition"]
        self.assertEqual(p0t["p0_prev_total"], 9)  # tx 1,2,4,5,6,10,20,21,22
        self.assertEqual(p0t["p0_to_settled"], 6)  # tx 1,2,4,5,6 (exp) + tx 10 (pass)
        self.assertEqual(p0t["p0_to_settled_by_outcome"], {"passed": 1, "failed": 0, "expired": 5})
        self.assertEqual(p0t["p0_persisted_p0"], 2)  # tx 20, 21
        self.assertEqual(p0t["p0_to_panel_gt0"], 1)  # tx 22
        self.assertEqual(p0t["p0_missing_from_curr"], 0)
        self.assertEqual(p0t["persisted_grades_unchanged"], 1)  # tx 20
        self.assertEqual(p0t["persisted_grades_increased"], 2)  # tx 21, 22
        self.assertEqual(p0t["persisted_grades_decreased"], 0)
        self.assertTrue(p0t["banked_grades_monotonic_ok"])
        self.assertEqual(p0t["stalled_by_banked"], {"0": 0, "1": 1, "2": 0, "3": 0})
        self.assertIn("dealt[]", r["schema_note"])

    def test_empty_jury_violation_and_grade_decrease_flagged(self):
        data = build_two_closes()
        # Inject non-empty jury on an expired row and decreased banked grades on a persisted row
        data["epochs"][1]["basis"]["settled"][0]["jury"] = [{"grader": "g0", "score": 2}]
        data["epochs"][1]["basis"]["pending"][tx(21)]["grades"] = [{"grader": "g0", "score": 2}]
        r = poa.expiry_audit_report(data, quorum=4, ttl=16)
        self.assertFalse(r["join"]["empty_jury_invariant_ok"])
        self.assertEqual(r["join"]["expired_with_jury"], 1)
        self.assertFalse(r["p0_transition"]["banked_grades_monotonic_ok"])
        self.assertEqual(r["p0_transition"]["persisted_grades_decreased"], 1)

    def test_missing_prior_close_returns_error(self):
        only_one = {"epochs": [build_two_closes()["epochs"][1]]}
        r = poa.expiry_audit_report(only_one)
        self.assertFalse(r["ok"])
        self.assertIn("E231", r["error"])

    def test_prev_curr_dict_input_and_formatters_never_leak_address(self):
        eps = build_two_closes()["epochs"]
        r = poa.expiry_audit_report({"prev": eps[0], "curr": eps[1]})
        self.assertTrue(r["ok"])
        line = poa.expiry_audit_line(r)
        self.assertIn("expiry-audit E232 (<-E231):", line)
        self.assertIn("rescue(0,3)=2", line)
        self.assertIn("empty_jury=ok", line)
        self.assertNotIn(ME, line)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            poa.print_expiry_audit(r)
        out = buf.getvalue()
        self.assertIn("(panel, grades_banked) matrix:", out)
        self.assertIn("3-bucket decomposition:", out)
        self.assertIn("rescue_cost:", out)
        self.assertNotIn(ME, out)

    def test_cli_offline_file_and_prev_curr_files_zero_network(self):
        eps = build_two_closes()
        with tempfile.TemporaryDirectory() as td:
            bundle = pathlib.Path(td) / "epochs.json"
            bundle.write_text(json.dumps(eps), encoding="utf-8")
            prev_f = pathlib.Path(td) / "e231.json"
            curr_f = pathlib.Path(td) / "e232.json"
            prev_f.write_text(json.dumps(eps["epochs"][0]), encoding="utf-8")
            curr_f.write_text(json.dumps(eps["epochs"][1]), encoding="utf-8")

            with mock.patch.object(poa, "api_call", side_effect=AssertionError("must not hit network")), \
                 mock.patch.object(poa, "read_epochs", side_effect=AssertionError("must not hit network")):
                # --file --json
                args = argparse.Namespace(
                    close=None, quorum=4, ttl=16, closes=2,
                    file=str(bundle), prev_file="", curr_file="",
                    json=True, line=False, timeout=30,
                )
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    poa.cmd_expiry_audit(args)
                parsed = json.loads(buf.getvalue())
                self.assertTrue(parsed["ok"])
                self.assertEqual(parsed["expired"]["rescue_cost"]["p0_one_short_seals"], 2)

                # --prev-file + --curr-file --line
                args2 = argparse.Namespace(
                    close=None, quorum=None, ttl=None, closes=2,
                    file="", prev_file=str(prev_f), curr_file=str(curr_f),
                    json=False, line=True, timeout=30,
                )
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    poa.cmd_expiry_audit(args2)
                self.assertIn("expiry-audit E232 (<-E231):", buf2.getvalue())

    def test_cli_mocked_network_keyless(self):
        eps = build_two_closes()
        with mock.patch.object(poa, "api_call", return_value={"grade_quorum": 4, "pending_ttl_epochs": 16}) as m_api, \
             mock.patch.object(poa, "read_epochs", return_value=eps) as m_ep:
            args = argparse.Namespace(
                close=232, quorum=None, ttl=None, closes=2,
                file="", prev_file="", curr_file="",
                json=True, line=False, timeout=60,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                poa.cmd_expiry_audit(args)
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["close"], 232)
            # Verify keyless GET /api/params
            m_api.assert_called_once()
            self.assertFalse(m_api.call_args.kwargs.get("need_key", True))
            m_ep.assert_called_once()


if __name__ == "__main__":
    unittest.main()
