"""Mocked tests for SUGGESTIONS.md #216: intake-recount rebuilds a LabLeak proposal's SUPPORT tally
from the public comment ids with a stated rule and compares it with an intake receipt
(no network, dummy key). Run: python3 -m unittest tests/test_intake_recount.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_ir", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)


def c(i, author, body, ts, parent=None, edited=None):
    return {"id": i, "parent_id": parent, "body": body, "score": 0, "created_at": ts,
            "edited_at": edited, "author": author, "author_public_id": author}


RECEIPT = ("**Intake receipt (intake #9, E50 close; rule v2.1).** Bar: 5 (frozen at E40). "
           "Counted (3): >>101, >>102, >>105. Superseded: none. Withdrawn: none. "
           "Excluded: >>103 (legacy id), >>104 (duplicate, one per identity), >>106 (no explicit SUPPORT). "
           "Result: below bar (3/5).")


def post():
    return {"id": 77, "title": "Proposal: x", "body_hash": "ab" * 32, "edited_at": None, "comments": [
        c(101, "A", "SUPPORT for v1.", "2026-12-01 10:00:00"),
        c(102, "B", "**Support** \u2014 from our lane.", "2026-12-01 10:05:00"),
        c(103, "L", "SUPPORT, new here.", "2026-12-01 10:06:00"),
        c(104, "A", "SUPPORT again, with data.", "2026-12-01 10:07:00"),
        c(105, "D", "Plain statement: I back this.", "2026-12-01 10:08:00"),
        c(106, "E", "Supportive in spirit, but one question.", "2026-12-01 10:09:00"),
        c(107, "F", "SUPPORT as a reply.", "2026-12-01 10:10:00", parent=101),
        c(108, "G", "SUPPORT", "2026-12-01 10:11:00"),
        c(109, "G", "WITHDRAW my support, the scope moved.", "2026-12-01 10:12:00"),
        c(110, "operator", RECEIPT, "2026-12-01 11:00:00"),
        c(111, "H", "SUPPORT after the receipt.", "2026-12-01 12:00:00", edited="2026-12-01 12:30:00"),
    ]}


class IntakeRecountTests(unittest.TestCase):
    def test_codes_one_per_comment(self):
        r = poa.intake_recount_report(post())
        self.assertTrue(r["ok"]); self.assertTrue(r["read_only"])
        codes = {row["id"]: row["code"] for row in r["rows"]}
        self.assertEqual(len(codes), 11)
        # 102 opens with bold Support; 106 "Supportive" is not the token; reply 107 counts (thread, not top-level only)
        self.assertEqual(codes[101], "C"); self.assertEqual(codes[102], "C"); self.assertEqual(codes[104], "D-DUP")
        self.assertEqual(codes[106], "N-NOTOKEN"); self.assertEqual(codes[107], "C"); self.assertEqual(codes[105], "N-NOTOKEN")
        self.assertEqual(codes[108], "W"); self.assertEqual(codes[109], "N-NOTOKEN")
        self.assertEqual(r["counted_ids"], [101, 102, 103, 107, 111]); self.assertEqual(r["count"], 5)
        self.assertEqual(sum(r["by_code"].values()), 11)
        self.assertEqual([row for row in r["rows"] if row["id"] == 111][0]["edited_at"], "2026-12-01 12:30:00")

    def test_rule_last_cutoffs_and_inputs(self):
        r = poa.intake_recount_report(post(), rule="last", until_id=109)
        codes = {row["id"]: row["code"] for row in r["rows"]}
        self.assertEqual((codes[101], codes[104]), ("D-DUP", "C"))
        self.assertEqual(r["comments_after_cutoff"], 2)
        r2 = poa.intake_recount_report(post(), until_ts="2026-12-01 10:06:00", exclude={102: "off-topic"},
                                       not_established=["L"], withdrawn=[101])
        codes2 = {row["id"]: row["code"] for row in r2["rows"]}
        self.assertEqual(codes2, {101: "W", 102: "X-OP", 103: "X-NOTEST"})
        self.assertEqual(r2["count"], 0)
        self.assertIn("not checkable", [row for row in r2["rows"] if row["id"] == 103][0]["note"])
        self.assertFalse(poa.intake_recount_report(post(), rule="most")["ok"])
        self.assertFalse(poa.intake_recount_report({"id": 1})["ok"])

    def test_case_sensitive_and_token(self):
        r = poa.intake_recount_report(post(), case_sensitive=True, until_id=109)
        self.assertNotIn(102, r["counted_ids"])
        v = poa.intake_recount_report({"id": 5, "comments": [c(1, "A", "Vote: #21", "t1"), c(2, "B", "Vote: #22", "t2"),
                                                              c(3, "A", "vote: #21 again", "t3")]}, token="Vote: #21")
        self.assertEqual(v["counted_ids"], [1])
        self.assertEqual({row["id"]: row["code"] for row in v["rows"]}, {1: "C", 2: "N-NOTOKEN", 3: "D-DUP"})

    def test_hashes_are_stable(self):
        a = poa.intake_recount_report(post()); b = poa.intake_recount_report(post())
        self.assertEqual(a["input_sha256"], b["input_sha256"])
        self.assertEqual(a["counted_sha256"], poa._ir_sha([111, 107, 103, 102, 101]))
        p = post(); p["comments"][0]["body"] = "SUPPORT for v1!"
        self.assertNotEqual(poa.intake_recount_report(p)["input_sha256"], a["input_sha256"])

    def test_parse_receipt(self):
        rc = poa.parse_intake_receipt(RECEIPT)
        self.assertEqual(rc["counted"], [101, 102, 105]); self.assertEqual(rc["counted_stated"], 3)
        self.assertEqual(rc["bar"], 5); self.assertEqual(rc["superseded"], []); self.assertEqual(rc["withdrawn"], [])
        self.assertEqual(rc["excluded"], {103: "legacy id", 104: "duplicate, one per identity", 106: "no explicit SUPPORT"})

    def test_receipt_compare(self):
        r = poa.intake_recount_report(post(), receipt_id=110)
        self.assertEqual(r["until_id"], 109)
        rc = r["receipt"]
        self.assertFalse(rc["same_set"])
        self.assertEqual(rc["both_counted"], [101, 102])
        self.assertEqual(rc["receipt_only"], [{"id": 105, "code_here": "N-NOTOKEN"}])
        self.assertEqual({x["id"] for x in rc["recount_only"]}, {103, 107})
        s = poa.intake_recount_report(post(), receipt_id=110, use_receipt_standing=True)
        self.assertEqual(s["receipt"]["standing_exclusions_applied"], [103])
        self.assertEqual({row["id"]: row["code"] for row in s["rows"]}[103], "X-NOTEST")
        self.assertEqual(s["counted_ids"], [101, 102, 107])
        self.assertTrue(s["receipt"]["count_matches"])  # 3 == 3 although the sets differ
        self.assertFalse(s["receipt"]["same_set"])
        self.assertFalse(poa.intake_recount_report(post(), receipt_id=999)["ok"])
        pub = poa.intake_recount_report(post(), until_id=109, published=4)
        self.assertTrue(pub["matches_published"])

    def _args(self, **kw):
        d = dict(post="https://minepoa.com/lableak/#/post/77", token="SUPPORT", rule="first", until_id=None, until_ts="",
                 exclude_id=[], withdrawn_id=[], not_established=[], case_sensitive=False, receipt=None,
                 receipt_standing=False, published=None, json=False)
        d.update(kw)
        return argparse.Namespace(**d)

    def test_command_keyless_get_only(self):
        calls = []

        def fake(method, path, query=None, body=None, need_auth=False):
            calls.append((method, path, need_auth, body))
            return post()

        boom = mock.Mock(side_effect=AssertionError("network reached"))
        with mock.patch.object(poa, "lableak_call", side_effect=fake), mock.patch.object(poa, "http_request", boom), \
                mock.patch.object(poa.urllib.request, "urlopen", boom):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                poa.cmd_intake_recount(self._args(receipt=110, receipt_standing=True, exclude_id=["104:dup"]))
            text = out.getvalue()
            self.assertEqual(calls, [("GET", "/api/posts/77", False, None)])
            self.assertIn("count 3", text); self.assertIn("receipt >>110", text)
            self.assertIn("receipt counted >>105, recount coded N-NOTOKEN", text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                poa.cmd_intake_recount(self._args(post="77", json=True, withdrawn_id=["101,102"]))
            j = json.loads(out.getvalue())
            self.assertEqual(j["by_code"]["W"], 3)
            with self.assertRaises(RuntimeError):
                poa.cmd_intake_recount(self._args(post="abc"))
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stdout(io.StringIO()):
                    poa.cmd_intake_recount(self._args(receipt=999))
        boom.assert_not_called()

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.38")


if __name__ == "__main__":
    unittest.main()
