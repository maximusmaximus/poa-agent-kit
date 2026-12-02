"""Offline tests for the close-check pay labels (SUGGESTIONS.md #199): each close is `answer_pay`
(one of our rows settled passed there, so challenge_eligible/attested are expected) or `grading_only`
(none settled passed there, so absence from challenge_eligible is expected, not checked), and pending
rows read as grades n / quorum plus age in closes instead of the `panel` field.
No network, no real key: http_request (the call path under api_call, read_epochs and explorer_get) is
patched with canned bodies, and socket.create_connection is patched to fail.
Run: python3 -m unittest tests/test_pay_kind.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, socket, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_pk", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
OTHER = "poa1OTHERxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
H = 21600
T0 = 1_792_878_384


def close(n, rewards=None, settled=(), pending=None, eligible=(), attest=None):
    return {"epoch": n, "ts": T0 + n * H, "pool": "1000.0", "rewards": rewards or {}, "challenges": {},
            "basis": {"attestations": attest or {}, "challenge_eligible": list(eligible), "established_after": [],
                      "established_removed": [], "slashed": [], "settled": list(settled), "pending": pending or {}}}


def grades(n):
    return [{"grader": f"g{i}", "score": 2, "ts": T0} for i in range(n)]


def epochs():
    # E10: our E9 answer settles passed -> answer_pay, eligible + attested (expected).
    # E11: nothing of ours settles; grading pay only; not eligible -> grading_only, no flag.
    # E12: our E10 answer settles passed but we are NOT in challenge_eligible -> passed_not_eligible.
    # E13: newest; E11 answer pending with 3 of 4 grades and an EMPTY panel; E13 answer pending, no grades, no panel.
    s9 = [{"answer": "aaaa1111bbbb2222", "from": ME, "passed": True, "jury": grades(4), "epoch": 9}]
    s10 = [{"answer": "cccc3333dddd4444", "from": ME, "passed": True, "jury": grades(4), "epoch": 10}]
    pend = {"eeee5555ffff6666": {"kind": "short", "panel": [], "grades": grades(3), "since": 11},
            "9999aaaa0000bbbb": {"kind": "short", "panel": [], "grades": [], "since": 13}}
    return [close(10, rewards={ME: "600000.0"}, settled=s9, eligible=[ME], attest={ME: 5}),
            close(11, rewards={ME: "40000.0", OTHER: "500000.0"}, eligible=[OTHER]),
            close(12, rewards={ME: "50000.0"}, settled=s10, eligible=[OTHER]),
            close(13, rewards={ME: "30000.0"}, pending=pend, eligible=[OTHER])]


ANSWERS = {9: "aaaa1111bbbb", 10: "cccc3333dddd", 11: "eeee5555ffff", 13: "9999aaaa0000"}


def no_net(*a, **k):
    raise AssertionError("network call in an offline test")


class PayKindPureTests(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(poa, "http_request", side_effect=no_net),
                  mock.patch.object(socket, "create_connection", side_effect=no_net)):
            p.start(); self.addCleanup(p.stop)
        self.r = poa.close_check(epochs(), ANSWERS, ME, last=4, quorum=4)
        self.rows = {x["close"]: x for x in self.r["rows"]}

    def test_answer_pay_close_checks_eligibility(self):
        r10 = self.rows[10]
        self.assertEqual(r10["pay_kind"], "answer_pay")
        self.assertEqual((r10["eligible_check"], r10["attested_check"]), ("ok", "ok"))
        self.assertNotIn("passed_not_eligible", r10["flags"])

    def test_grading_only_close_skips_eligibility(self):
        r11 = self.rows[11]
        self.assertEqual(r11["pay_kind"], "grading_only")
        self.assertEqual((r11["eligible_check"], r11["attested_check"]), ("n/a", "n/a"))
        self.assertFalse(r11["challenge_eligible"])
        self.assertNotIn("passed_not_eligible", r11["flags"])
        self.assertTrue(r11["paid"])

    def test_passed_but_not_eligible_is_flagged(self):
        r12 = self.rows[12]
        self.assertEqual(r12["pay_kind"], "answer_pay")
        self.assertEqual(r12["eligible_check"], "missing")
        self.assertIn("passed_not_eligible", r12["flags"])

    def test_settled_from_me_counts_without_a_known_txid(self):
        # our passed row settled here but the local log never recorded its txid
        b = {"settled": [{"answer": "zz", "from": ME, "passed": True}], "challenge_eligible": [ME]}
        self.assertEqual(poa.pay_kind_for_close(b, ME, 0, True, False)["pay_kind"], "answer_pay")
        self.assertEqual(poa.pay_kind_for_close(b, ME, 0, True, False)["attested_check"], "missing")
        failed = {"settled": [{"answer": "zz", "from": ME, "passed": False}]}
        self.assertEqual(poa.pay_kind_for_close(failed, ME)["pay_kind"], "grading_only")
        self.assertEqual(poa.pay_kind_for_close({}, "")["pay_kind"], "grading_only")

    def test_pending_reads_grades_not_panel(self):
        led = {a["txid"]: a for a in self.r["answers_all"]}
        p11 = led["eeee5555ffff"]
        self.assertEqual(p11["grades_vs_quorum"], "3/4")
        self.assertEqual(p11["pending_age_closes"], 2)
        self.assertIn("grades_below_quorum", p11["flags"])
        self.assertNotIn("no_panel_drawn", p11["flags"])      # empty panel but holds grades: not stuck
        self.assertNotIn("panel_below_quorum", p11["flags"])
        p13 = led["9999aaaa0000"]
        self.assertEqual((p13["grades_vs_quorum"], p13["pending_age_closes"]), ("0/4", 0))
        self.assertIn("no_panel_drawn", p13["flags"])
        self.assertEqual(self.r["answers_stuck_no_panel"], 1)
        self.assertEqual(self.r["answers_pending_with_grades"], 1)
        r13 = self.rows[13]
        self.assertEqual((r13["answer"], r13["grades_vs_quorum"]), ("pending", "0/4"))

    def test_summary_counts_and_no_address(self):
        self.assertEqual((self.r["answer_pay_closes"], self.r["grading_only_closes"]), (2, 2))
        self.assertNotIn(ME, json.dumps(self.r))

    def test_grade_count_accepts_int_and_dict(self):
        self.assertEqual(poa._pending_depth_flags(4, 0, 4), [])
        self.assertEqual(poa._pending_depth(2, 0, "x", 5, 4)["pending_age_closes"], None)


class VersionTests(unittest.TestCase):
    def test_kit_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.33")


class PayKindCliTests(unittest.TestCase):
    """cmd_close_check end to end with canned bodies behind http_request."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.calls = []
        eps = epochs()

        def fake_http(method, url, data=None, headers=None, timeout=30, follow_redirects=True):
            self.calls.append((method, url, dict(headers or {})))
            if method != "GET":
                raise AssertionError("close-check must only read")
            path = url.split("minepoa.com", 1)[-1] if "minepoa.com" in url else url
            if "/api/epochs" in path:
                return json.dumps({"epochs": eps}).encode()
            if "/api/explorer/address/" in path:
                return json.dumps({"txs": [{"type": "challenge", "id": tx, "epoch": ep} for ep, tx in ANSWERS.items()]}).encode()
            if "/api/params" in path:
                return json.dumps({"grade_quorum": 4}).encode()
            raise AssertionError(f"unexpected URL {url}")

        for p in (mock.patch.object(poa, "http_request", side_effect=fake_http),
                  mock.patch.object(socket, "create_connection", side_effect=no_net),
                  mock.patch.object(poa, "HANDOFF_LOG", self.tmp / "LOG.md")):
            p.start(); self.addCleanup(p.stop)

    def run_cli(self, as_json):
        ns = argparse.Namespace(address=ME, via_settled=False, timeout=5, log="", tri_cap=False, states=False,
                                authored="", last=4, json=as_json)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                poa.cmd_close_check(ns)
                code = 0
            except SystemExit as e:
                code = e.code
        return code, buf.getvalue()

    def test_text_output_labels_pay_kind(self):
        code, out = self.run_cli(False)
        self.assertEqual(code, 0)  # paid at the newest close
        self.assertIn("answer_pay", out)
        self.assertIn("grading_only", out)
        self.assertIn("grades 3/4 age 2 closes", out)
        self.assertIn("passed_not_eligible", out)
        self.assertNotIn(ME, out)
        self.assertTrue(self.calls)
        self.assertTrue(all(m == "GET" for m, _, _ in self.calls))
        self.assertFalse(any("pk_test_fake" in u for _, u, _ in self.calls))

    def test_json_output(self):
        code, out = self.run_cli(True)
        r = json.loads(out)
        self.assertEqual([x["pay_kind"] for x in r["rows"]], ["answer_pay", "grading_only", "answer_pay", "grading_only"])
        self.assertNotIn(ME, out)


if __name__ == "__main__":
    unittest.main()
