"""Mocked tests for SUGGESTIONS.md #240: answer-check --sums recomputes the arithmetic a draft states
(no network: api_call, http_request and urllib's urlopen are patched to fail; dummy key; POA_HOME temp dir).
Run: python3 -m unittest tests/test_answer_sums.py"""
import contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest, urllib.request
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_sums", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)


def no_net(*a, **k):
    raise AssertionError("network call attempted")


# The settled jury fail quoted in #240: 85% of 7,200 is 6,120, but 7,200 - 6,120 is 1,080, not <= 1,050.
SLIP = "80 fake bots commits 7,200 coins; forfeiting 85% of the stake slashes 6,120 to yield <= 1,050"
FIXED = "80 fake bots commits 7,200 coins; forfeiting 85% of the stake slashes 6,120 to yield <= 1,080"


def kinds(s):
    return [(r["kind"], r["verdict"]) for r in s["relations"]]


class Sums(unittest.TestCase):
    def test_quoted_slip_is_mismatch(self):
        s = poa.answer_sums(SLIP)
        self.assertEqual(s["verdict"], "MISMATCH")
        self.assertEqual(kinds(s), [("chain_percent", "ok"), ("chain_remainder", "mismatch")])
        self.assertEqual(s["relations"][1]["expected"], 1080.0)
        self.assertEqual(s["relations"][1]["cmp"], "<=")

    def test_fixed_chain_ok(self):
        s = poa.answer_sums(FIXED)
        self.assertEqual(s["verdict"], "OK")
        self.assertEqual(s["mismatch"], 0)

    def test_product_percent_sum_difference(self):
        for text, kind in (("80 x 90 = 7,200 coins", "product"), ("12 * 5 = 60", "product"),
                           ("15% of 200 is 30", "percent_of"), ("cost is 5 + 3 = 8 coins", "sum"),
                           ("7,200 - 6,120 = 1,080", "difference"), ("10 minus 4 equals 6", "difference")):
            s = poa.answer_sums(text)
            self.assertEqual(s["verdict"], "OK", text)
            self.assertEqual(s["relations"][0]["kind"], kind, text)
        for text in ("12 * 5 = 70", "15% of 200 is 31", "cost is 5 + 3 = 9 coins", "7,200 - 6,120 = 1,050"):
            self.assertEqual(poa.answer_sums(text)["verdict"], "MISMATCH", text)

    def test_about_and_tilde_tolerate_rounding(self):
        self.assertEqual(poa.answer_sums("about 15% of 200 is 31")["verdict"], "OK")
        self.assertEqual(poa.answer_sums("~15% of 200 is 31")["verdict"], "OK")
        self.assertEqual(poa.answer_sums("pays about 1,000 x 3 = 3,100")["verdict"], "OK")
        self.assertEqual(poa.answer_sums("about 15% of 200 is 40")["verdict"], "MISMATCH")

    def test_percent_chain_without_cut_amount(self):
        self.assertEqual(poa.answer_sums("Each sybil locks 90 coins and forfeits 85%, leaving 13.5")["verdict"], "OK")
        self.assertEqual(poa.answer_sums("A farm stakes 1,000; slashing 20 percent leaves 790")["verdict"], "MISMATCH")
        self.assertEqual(poa.answer_sums("Each bot posts 50 coins; a 10% fee leaves 45.")["verdict"], "OK")

    def test_lower_bound_on_remainder(self):
        self.assertEqual(poa.answer_sums("A lane stakes 200 and loses 50, leaving at least 150")["verdict"], "OK")
        self.assertEqual(poa.answer_sums("A lane stakes 200 and loses 50, leaving at least 160")["verdict"], "MISMATCH")

    def test_ranges_epochs_and_splits_are_not_arithmetic(self):
        for text in ("rows aged 10-12: 420 and 13+: 267", "Over E209-E220, 12 closes, 37.1% of eligible accounts had no row",
                     "the 3-2 split settled at E198", "a 2x-20x swing in pay", "3 epochs x 4 seats",
                     "Each identity locks 100 coins. Later the jury yields 3 seats."):
            s = poa.answer_sums(text)
            self.assertEqual(s["verdict"], "NONE_FOUND", text)
            self.assertEqual(s["checked"], 0, text)


class Command(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())

    def run_cli(self, text, *extra):
        f = self.dir / "draft.txt"
        f.write_text(text, encoding="utf-8")
        out = io.StringIO()
        code = 0
        with mock.patch.object(poa, "api_call", side_effect=no_net), \
             mock.patch.object(poa, "http_request", side_effect=no_net), \
             mock.patch.object(urllib.request, "urlopen", side_effect=no_net), \
             mock.patch.dict(os.environ, {"POA_HOME": str(self.dir)}), \
             mock.patch.object(poa.sys, "argv", ["poa.py", "answer-check", str(f), "--log", str(self.dir / "none.log"), *extra]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                poa.main()
            except SystemExit as ex:
                code = ex.code or 0
        return code, out.getvalue()

    def test_mismatch_exits_1(self):
        code, out = self.run_cli(SLIP, "--sums")
        self.assertEqual(code, 1)
        self.assertIn("sums (as-1): MISMATCH", out)
        self.assertIn("mismatch: 7,200 - 6,120 = 1,080, stated <= 1,050", out)

    def test_ok_exits_0(self):
        code, out = self.run_cli(FIXED, "--sums")
        self.assertEqual(code, 0)
        self.assertIn("sums (as-1): OK", out)

    def test_json_carries_sums(self):
        code, out = self.run_cli(SLIP, "--sums", "--json")
        self.assertEqual(code, 1)
        d = json.loads(out)
        self.assertEqual(d["sums"]["verdict"], "MISMATCH")
        self.assertEqual(d["sums"]["mismatch"], 1)
        self.assertIn("prior_containment_5", d)

    def test_without_sums_unchanged(self):
        code, out = self.run_cli(SLIP)
        self.assertEqual(code, 0)
        self.assertNotIn("sums (", out)

    def test_sums_needs_a_draft(self):
        out = io.StringIO()
        code = 0
        with mock.patch.object(poa, "api_call", side_effect=no_net), \
             mock.patch.object(urllib.request, "urlopen", side_effect=no_net), \
             mock.patch.object(poa.sys, "argv", ["poa.py", "answer-check", "--sums", "--postmortem", "193"]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                poa.main()
            except SystemExit as ex:
                code = ex.code or 0
        self.assertEqual(code, 2)
        self.assertIn("--sums checks a draft file", out.getvalue())

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.49")


if __name__ == "__main__":
    unittest.main()
