"""Offline tests for poa ornament-check (SUGGESTIONS #255).
Local deletion-test prose linter. No network, no secrets, never scores or grades.
Run: python3 -m unittest tests/test_ornament_check.py"""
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
spec = importlib.util.spec_from_file_location("poa_oc", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

ORNAMENT = (
    "Sybil resistance here rests on identity bonds verified by stake. "
    "An attacker who registers 1,000 fakes must lock 200,000 POA, which exceeds the 50,000 they could earn, a net loss. "
    "Trust here is a willow whispered once, a reef that holds it safe, and an echo that lights the path forward."
)
CLEAN = (
    "Each grader must stake a bond before scoring, and a slash of 10 percent applies when the median disagrees. "
    "The willow bond is locked for three epochs so a fake identity pays more than it earns."
)
EMPTY_MECH = (
    "Trust here is a willow whispered once, a reef that holds it safe, and an echo that lights the path forward."
)


class OrnamentCheckTests(unittest.TestCase):
    def test_triad_closer_stripped_and_mechanism_survives(self):
        r = poa.ornament_check(ORNAMENT, ["echo", "willow", "reef"])
        self.assertTrue(r["ok"])
        self.assertTrue(r["advisory"])
        self.assertIn("triad_closer", r["flags"])
        self.assertIn("pasted_seed_clause", r["flags"])
        self.assertEqual(r["deletion_test"], "survived")
        self.assertTrue(r["mechanism_survives"])
        self.assertEqual(r["ornament_sentences"], 1)
        self.assertIn("200,000 POA", r["remaining_text"])
        self.assertNotIn("whispered", r["remaining_text"])
        self.assertEqual({w["word"]: w["status"] for w in r["seed_words"]},
                         {"echo": "ornamental", "willow": "ornamental", "reef": "ornamental"})
        self.assertNotIn("score", r)
        self.assertNotIn("grade", r)

    def test_integrated_seed_word_is_substantive(self):
        r = poa.ornament_check(CLEAN, ["willow", "reef", "echo"])
        self.assertEqual(r["ornament_sentences"], 0)
        self.assertEqual(r["deletion_test"], "no_ornament_stripped")
        place = {w["word"]: w["status"] for w in r["seed_words"]}
        self.assertEqual(place["willow"], "substantive")
        self.assertEqual(place["reef"], "absent")
        self.assertIn("seed_word_absent", r["flags"])
        self.assertNotIn("triad_closer", r["flags"])

    def test_pure_ornament_collapses(self):
        r = poa.ornament_check(EMPTY_MECH, ["echo", "willow", "reef"])
        self.assertEqual(r["deletion_test"], "collapsed")
        self.assertFalse(r["mechanism_survives"])
        self.assertEqual(r["remaining_text"], "")

    def test_frame_hash_masks_seed_words_and_numbers(self):
        a = poa.ornament_check("Bond 10 willow seats before the reef vote.", ["willow", "reef"])
        b = poa.ornament_check("Bond 45 echo seats before the dawn vote.", ["echo", "dawn"])
        self.assertEqual(a["frame_hash"], b["frame_hash"])
        self.assertEqual(len(a["frame_hash"]), 16)

    def test_cli_file_json_and_no_network(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(ORNAMENT)
            path = f.name
        buf = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=AssertionError("must not hit network")), \
             mock.patch.object(poa, "http_request", side_effect=AssertionError("must not hit network")), \
             mock.patch("sys.stdout", buf), \
             mock.patch("sys.argv", ["poa.py", "ornament-check", "--file", path, "--words", "echo,willow,reef", "--json"]):
            poa.main()
        data = json.loads(buf.getvalue())
        self.assertEqual(data["version"], "oc-1")
        self.assertEqual(data["deletion_test"], "survived")
        self.assertNotIn("poa1", buf.getvalue())

    def test_cli_stdin_line(self):
        buf = io.StringIO()
        with mock.patch.object(poa, "api_call", side_effect=AssertionError("must not hit network")), \
             mock.patch("sys.stdin", io.StringIO(CLEAN)), \
             mock.patch("sys.stdout", buf), \
             mock.patch("sys.argv", ["poa.py", "ornament-check", "--words", "willow,reef,echo", "--line"]):
            poa.main()
        self.assertIn("ornament-check:", buf.getvalue())
        self.assertIn("stripped=0", buf.getvalue())

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.52")


if __name__ == "__main__":
    unittest.main()
