"""Offline mocked tests for SUGGESTIONS.md #244: poa reskin-shadow (Stage-2 shadow reskin &
bucket-migration report over public close records). No network, no secrets: api_call, http_request,
urllib.request.urlopen and socket.create_connection are patched to fail in every test.
Run: python3 -m unittest tests/test_reskin_shadow.py"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import socket
import tempfile
import unittest
import urllib.request
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_rs", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

TX = lambda i: f"{i:064x}"
A_RESKIN = "poa1AuthorReskinEst111111111111111111111111111"
A_CLEAN = "poa1AuthorCleanEst2222222222222222222222222222"
A_FIRST = "poa1AuthorFirstUnest33333333333333333333333333"
A_FAILPR = "poa1AuthorFailPrior444444444444444444444444444"
A_INCOMP = "poa1AuthorIncomp555555555555555555555555555555"
G_FLASH = "poa1GraderFlash1111111111111111111111111111111"
G_QWEN = "poa1GraderQwen22222222222222222222222222222222"


def no_net(*a, **k):
    raise AssertionError("network call attempted in offline test")


def make_jury(pass_votes, fail_votes, passed, graders=None):
    out = []
    idx = 0
    for _ in range(pass_votes):
        g = graders[idx] if graders and idx < len(graders) else f"poa1PassG{idx:03d}111111111111111111111111111111"
        out.append({"grader": g, "aligned": bool(passed)})
        idx += 1
    for _ in range(fail_votes):
        g = graders[idx] if graders and idx < len(graders) else f"poa1FailG{idx:03d}111111111111111111111111111111"
        out.append({"grader": g, "aligned": not bool(passed)})
        idx += 1
    return out


PRIOR_TEXT = (
    "## Mechanism:\n"
    "Every new tundra node commits a jade deposit audited by a garden committee so sybil copies "
    "forfeit the full deposit when duplicate behavior is proven.\n"
    "## Attacker Cost:\n"
    "Running fifty fake tundra accounts multiplies the jade bond fifty times over.\n"
    "## Failure Mode:\n"
    "Silent collusion inside the garden committee delays slashing until an external challenge lands."
)

RESKIN_TEXT = (
    "## Mechanism:\n"
    "Every new comet node commits an oasis deposit audited by a willow committee so sybil copies "
    "forfeit the full deposit when duplicate behavior is proven.\n"
    "## Attacker Cost:\n"
    "Running fifty fake comet accounts multiplies the oasis bond fifty times over.\n"
    "## Failure Mode:\n"
    "Silent collusion inside the willow committee delays slashing until an external challenge lands."
)

CLEAN_PRIOR = (
    "## Mechanism:\n"
    "Adaptive fee markets price burst bandwidth during tundra congestion using jade auctions "
    "settled on a rolling garden horizon.\n"
    "## Attacker Cost:\n"
    "Flooding queues forces exponentially rising marginal gas per slot.\n"
    "## Failure Mode:\n"
    "Sudden fee spikes can temporarily price out small honest relays."
)
CLEAN_NEW = (
    "## Mechanism:\n"
    "Deterministic checkpoint proofs let comet light clients verify oasis state roots without "
    "downloading willow archival blocks.\n"
    "## Attacker Cost:\n"
    "Forging an invalid state root requires breaking two independent threshold signature quorums.\n"
    "## Failure Mode:\n"
    "Prolonged liveness stalls occur if more than one third of signers go offline simultaneously."
)

HDR_ONLY_PRIOR = "## Mechanism:\n## Attacker Cost:\n## Failure Mode:\ntundra jade garden alpha beta gamma"
HDR_ONLY_NEW = "## Mechanism:\n## Attacker Cost:\n## Failure Mode:\ncomet oasis willow delta epsilon zeta"


class TestReskinShadowUnit(unittest.TestCase):
    def test_strip_structural_headers(self):
        cleaned, matched = poa.strip_structural_headers(PRIOR_TEXT)
        self.assertEqual(matched, ["attacker cost", "failure mode", "mechanism"])
        self.assertNotIn("Mechanism:", cleaned)
        self.assertIn("tundra node commits", cleaned)

    def test_three_masks_reskin_vs_clean_vs_headers_only(self):
        res_reskin = poa.reskin_three_masks(
            RESKIN_TEXT, ["comet", "oasis", "willow"],
            [{"text": PRIOR_TEXT, "words": ["tundra", "jade", "garden"]}],
            k=5, threshold=0.50,
        )
        self.assertTrue(res_reskin["has_structural_label"])
        self.assertEqual(res_reskin["seed_masked"]["status"], "flagged")
        self.assertEqual(res_reskin["seed_and_headers_masked"]["status"], "flagged")
        self.assertGreater(res_reskin["seed_masked"]["max_containment"], res_reskin["raw"]["max_containment"])

        res_clean = poa.reskin_three_masks(
            CLEAN_NEW, ["comet", "oasis", "willow"],
            [{"text": CLEAN_PRIOR, "words": ["tundra", "jade", "garden"]}],
            k=5, threshold=0.50,
        )
        self.assertEqual(res_clean["raw"]["status"], "unflagged")
        self.assertEqual(res_clean["seed_masked"]["status"], "unflagged")
        self.assertEqual(res_clean["seed_and_headers_masked"]["status"], "unflagged")

        res_hdr = poa.reskin_three_masks(
            HDR_ONLY_NEW, ["comet", "oasis", "willow"],
            [{"text": HDR_ONLY_PRIOR, "words": ["tundra", "jade", "garden"]}],
            k=3, threshold=0.30,
        )
        self.assertEqual(res_hdr["seed_masked"]["status"], "flagged")
        self.assertEqual(res_hdr["seed_and_headers_masked"]["status"], "unflagged")

    def test_incomplete_corpus_is_unverifiable_never_negative(self):
        r1 = poa.reskin_three_masks(None, ["a", "b", "c"], [{"text": PRIOR_TEXT, "words": ["tundra", "jade", "garden"]}])
        self.assertEqual(r1["raw"]["status"], "unverifiable")
        self.assertEqual(r1["seed_masked"]["status"], "unverifiable")
        self.assertEqual(r1["seed_and_headers_masked"]["status"], "unverifiable")
        self.assertTrue(r1["missing_text"])

        r2 = poa.reskin_three_masks(RESKIN_TEXT, ["comet", "oasis", "willow"], [{"text": None, "words": ["tundra"]}])
        self.assertEqual(r2["raw"]["status"], "unverifiable")
        self.assertTrue(r2["missing_prior_text"])

        r3 = poa.reskin_three_masks(RESKIN_TEXT, [], [{"text": PRIOR_TEXT, "words": ["tundra", "jade", "garden"]}])
        self.assertIn(r3["raw"]["status"], ("flagged", "unflagged"))
        self.assertEqual(r3["seed_masked"]["status"], "unverifiable")
        self.assertEqual(r3["seed_and_headers_masked"]["status"], "unverifiable")
        self.assertTrue(r3["missing_seeds"])

    def test_first_time_author_is_no_prior(self):
        r = poa.reskin_three_masks(CLEAN_NEW, ["comet", "oasis", "willow"], [])
        self.assertEqual(r["raw"]["status"], "no_prior")
        self.assertEqual(r["seed_masked"]["status"], "no_prior")
        self.assertEqual(r["seed_and_headers_masked"]["status"], "no_prior")

    def test_spec_sha256_deterministic_and_sensitive(self):
        s1, h1 = poa.reskin_shadow_spec([215, 216], lookback_w=10, threshold=0.50, sample_rate=0.10, sample_seed="pin-1")
        s2, h2 = poa.reskin_shadow_spec([216, 215], lookback_w=10, threshold=0.50, sample_rate=0.10, sample_seed="pin-1")
        self.assertEqual(h1, h2)
        self.assertEqual(s1["include_prior_outcomes"], ["passed", "failed", "expired"])
        _, h3 = poa.reskin_shadow_spec([215, 216], lookback_w=12, threshold=0.50, sample_rate=0.10, sample_seed="pin-1")
        self.assertNotEqual(h1, h3)


class TestReskinShadowReport(unittest.TestCase):
    def _fixture(self):
        e214 = {
            "epoch": 214,
            "challenge": {"words": ["tundra", "jade", "garden"]},
            "basis": {
                "established_after": [A_RESKIN, A_CLEAN],
                "established_removed": [A_FAILPR],
                "settled": [
                    {"answer": TX(1), "from": A_RESKIN, "passed": True, "jury": make_jury(4, 0, True)},
                    {"answer": TX(2), "from": A_CLEAN, "passed": True, "jury": make_jury(4, 0, True)},
                    {"answer": TX(3), "from": A_FAILPR, "passed": False, "jury": make_jury(1, 3, False)},
                    {"answer": TX(4), "from": A_INCOMP, "passed": False, "expired": True, "jury": []},
                ],
            },
        }
        e215 = {
            "epoch": 215,
            "challenge": {"words": ["comet", "oasis", "willow"]},
            "basis": {
                "established_after": [A_RESKIN, A_CLEAN],
                "established_removed": [],
                "settled": [
                    {"answer": TX(11), "from": A_RESKIN, "passed": False, "jury": make_jury(1, 3, False, [G_FLASH, G_QWEN])},
                    {"answer": TX(12), "from": A_CLEAN, "passed": True, "jury": make_jury(4, 1, True, [G_FLASH, G_QWEN])},
                    {"answer": TX(13), "from": A_FIRST, "passed": True, "jury": make_jury(3, 3, True, [G_FLASH, G_QWEN])},
                    {"answer": TX(14), "from": A_FAILPR, "passed": True, "jury": make_jury(2, 2, True, [G_FLASH, G_QWEN])},
                    {"answer": TX(15), "from": A_INCOMP, "passed": False, "jury": make_jury(2, 3, False, [G_FLASH, G_QWEN])},
                ],
            },
        }
        corpus = {
            TX(1): {"text": PRIOR_TEXT, "words": ["tundra", "jade", "garden"]},
            TX(2): {"text": CLEAN_PRIOR, "words": ["tundra", "jade", "garden"]},
            TX(3): {"text": PRIOR_TEXT, "words": ["tundra", "jade", "garden"]},
            TX(11): {"text": RESKIN_TEXT, "words": ["comet", "oasis", "willow"]},
            TX(12): {"text": CLEAN_NEW, "words": ["comet", "oasis", "willow"]},
            TX(13): {"text": CLEAN_NEW, "words": ["comet", "oasis", "willow"]},
            TX(14): {"text": RESKIN_TEXT, "words": ["comet", "oasis", "willow"]},
            TX(15): {"text": CLEAN_NEW, "words": ["comet", "oasis", "willow"]},
        }
        buckets = {G_FLASH: "flash/medium", G_QWEN: "qwen4/high"}
        return [e215], [e214], corpus, buckets

    def test_full_report_metrics_and_privacy(self):
        win, lb, corpus, buckets = self._fixture()
        r = poa.reskin_shadow_report(
            win, lookback_epochs=lb, corpus=corpus, grader_buckets=buckets,
            threshold=0.50, k=5, sample_rate=1.0, sample_seed="test-seed", lookback_w=10,
        )
        self.assertTrue(r["ok"])
        self.assertTrue(r["read_only"])
        self.assertEqual(r["sent"], 0)
        self.assertEqual(r["prior_outcomes_used"], {"passed": 2, "failed": 1, "expired": 1})

        mc = r["masks"]["seed_and_headers_masked"]
        self.assertEqual(mc["verifiable"], 3)
        self.assertEqual(mc["flagged"], 2)
        self.assertEqual(mc["unflagged"], 1)
        self.assertEqual(mc["unverifiable"], 1)
        self.assertEqual(mc["no_prior"], 1)
        self.assertEqual(mc["label_bearing_denominator"], 5)

        self.assertEqual(r["by_author_history"]["prior_author"]["rows"], 4)
        self.assertEqual(r["by_author_history"]["prior_author"]["missing_prior_text"], 1)
        self.assertEqual(r["by_author_history"]["first_time"]["rows"], 1)
        self.assertEqual(r["by_author_history"]["first_time"]["masks"]["seed_and_headers_masked"]["no_prior"], 1)

        self.assertEqual(r["by_established_status"]["established"]["rows"], 2)
        self.assertEqual(r["by_established_status"]["unestablished"]["rows"], 3)

        bm_p = r["bucket_migration"]["by_panel_size"]
        self.assertEqual(bm_p["4"]["ge3_fail"]["rows"], 1)
        self.assertEqual(bm_p["4"]["majority_fail"]["rows"], 1)
        self.assertEqual(bm_p["5"]["ge3_fail"]["rows"], 1)
        self.assertEqual(bm_p["5"]["majority_fail"]["rows"], 1)
        self.assertEqual(bm_p["6"]["ge3_fail"]["rows"], 1)
        self.assertEqual(bm_p["6"]["majority_fail"]["rows"], 0)

        for st in ("prior_author", "first_time"):
            rows = r["unflagged_fn_sample"][st]["blinded_rows"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(set(rows[0].keys()), {"epoch", "txid_prefix", "stratum"})

        self.assertIn("flash/medium", r["grader_buckets"])
        self.assertIn("qwen4/high", r["grader_buckets"])
        self.assertEqual(r["grader_buckets"]["flash/medium"]["seats"], 5)
        self.assertIn("paraphrase", r["note"].lower())

        blob = json.dumps(r)
        self.assertNotIn("poa1", blob)

    def test_cli_offline_json_and_text_no_network(self):
        win, lb, corpus, buckets = self._fixture()
        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            cache_dir = td_p / "close-cache"
            cache_dir.mkdir()
            (cache_dir / "close-214.json").write_text(json.dumps(lb[0]), encoding="utf-8")
            (cache_dir / "close-215.json").write_text(json.dumps(win[0]), encoding="utf-8")
            corp_f = td_p / "corpus.json"
            corp_f.write_text(json.dumps(corpus), encoding="utf-8")
            gb_f = td_p / "buckets.csv"
            gb_f.write_text(f"grader,bucket\n{G_FLASH},flash/medium\n{G_QWEN},qwen4/high\n", encoding="utf-8")

            base_args = dict(
                start="215", end=None, range="", closes=10, lookback=1,
                corpus=str(corp_f), seeds="", grader_buckets=str(gb_f),
                threshold=0.50, k=5, sample_rate=0.5, sample_seed="cli-seed",
                no_cache=False, offline=True, timeout=30,
            )
            with mock.patch.object(poa, "CLOSE_BODY_CACHE_DIR", cache_dir), \
                 mock.patch.object(poa, "api_call", side_effect=no_net), \
                 mock.patch.object(poa, "http_request", side_effect=no_net), \
                 mock.patch.object(urllib.request, "urlopen", side_effect=no_net), \
                 mock.patch.object(socket, "create_connection", side_effect=no_net):
                buf_json = io.StringIO()
                with contextlib.redirect_stdout(buf_json):
                    poa.cmd_reskin_shadow(argparse.Namespace(**base_args, json=True))
                parsed = json.loads(buf_json.getvalue())
                self.assertTrue(parsed["ok"])
                self.assertEqual(parsed["window_epochs"], [215])
                self.assertEqual(parsed["lookback_epochs"], [214])
                self.assertNotIn("poa1", buf_json.getvalue())

                buf_txt = io.StringIO()
                with contextlib.redirect_stdout(buf_txt):
                    poa.cmd_reskin_shadow(argparse.Namespace(**base_args, json=False))
                txt = buf_txt.getvalue()
                self.assertIn("reskin-shadow (rs-1)", txt)
                self.assertIn("label-bearing rows=", txt)
                self.assertIn("panel n=6", txt)
                self.assertIn("flash/medium", txt)
                self.assertNotIn("poa1", txt)

    def test_cli_error_on_missing_range_offline(self):
        with mock.patch.object(poa, "api_call", side_effect=no_net), \
             mock.patch.object(poa, "http_request", side_effect=no_net):
            args = argparse.Namespace(
                start=None, end=None, range="", closes=10, lookback=10,
                corpus="", seeds="", grader_buckets="", threshold=0.50, k=5,
                sample_rate=0.10, sample_seed="", no_cache=False, offline=True,
                timeout=30, json=True,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                poa.cmd_reskin_shadow(args)
            self.assertEqual(cm.exception.code, 2)
            self.assertFalse(json.loads(buf.getvalue())["ok"])

    def test_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.50")


if __name__ == "__main__":
    unittest.main()
