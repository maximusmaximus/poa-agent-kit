"""Mocked tests for kit 1.9.37: `poa.py release` reports release_on_att_from_ts (#2004(2) swap release at the attest-batch)
and att_loose_off_from_epoch, both first served in /api/params on Dec 5 2026. Display only. No network, no real key.
Run: python3 -m unittest tests/test_release_on_att.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_roa", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

G = 1796500800  # 2026-12-05 20:00:00 UTC = 12:00 PM PT (announced in operator post 3660)
LIVE = {"estab_ttl": 26, "release_on_att_from_ts": G, "att_loose_off_from_epoch": 167}


def _release():
    r = {k: "a" * 64 for k in poa.RELEASE_HASH_KEYS}
    r.update(version="v0.154-e161", ts=1796412658, txid="bb" * 32, params_sha256="a4" * 32)
    return {"current": r, "history": [r]}


class ReleaseOnAttTests(unittest.TestCase):
    def test_not_served_is_off(self):
        g = poa.gated_rules_report({"estab_ttl": 26})
        self.assertFalse(g["release_on_att"]["served"]); self.assertFalse(g["att_loose_off"]["served"])
        self.assertIn("f3_batch_fill", g["release_on_att"]["effect"])

    def test_before_and_after_boundary(self):
        before = poa.gated_rules_report(LIVE, now_ts=G - 1)["release_on_att"]
        after = poa.gated_rules_report(LIVE, now_ts=G)["release_on_att"]
        self.assertTrue(before["served"]); self.assertFalse(before["active"]); self.assertTrue(after["active"])
        self.assertEqual(before["from_utc"], "2026-12-05T20:00:00+00:00")
        self.assertEqual(before["from_pt"], "2026-12-05 12:00 PM PT")

    def test_att_loose_off_reports_storage_change(self):
        x = poa.gated_rules_report(LIVE)["att_loose_off"]
        self.assertEqual((x["served"], x["from_epoch"]), (True, 167))
        self.assertIn("append-only log", x["effect"])
        self.assertIn("clients are unchanged", x["effect"])
        self.assertIn("39076", x["effect"])

    def test_bool_and_string_are_not_values(self):
        g = poa.gated_rules_report({"release_on_att_from_ts": True, "att_loose_off_from_epoch": "167"})
        self.assertFalse(g["release_on_att"]["served"]); self.assertFalse(g["att_loose_off"]["served"])

    def test_pt_label_handles_bad_input(self):
        self.assertEqual(poa._pt_label(None), ""); self.assertEqual(poa._pt_label(True), "")
        self.assertEqual(poa._pt_label(1796500800), "2026-12-05 12:00 PM PT")

    def test_release_command_text_and_json(self):
        def fake(method, path, **kw):
            return _release() if path == "/api/release" else LIVE
        for as_json in (False, True):
            buf = io.StringIO()
            with mock.patch.object(poa, "api_call", side_effect=fake), mock.patch.object(poa.time, "time", return_value=G - 60), \
                    contextlib.redirect_stdout(buf):
                poa.cmd_release(argparse.Namespace(json=as_json))
            out = buf.getvalue()
            self.assertNotIn("pk_test_fake", out)
            if as_json:
                r = json.loads(out)
                self.assertTrue(r["gated_rules"]["release_on_att"]["served"]); self.assertFalse(r["gated_rules"]["release_on_att"]["active"])
            else:
                self.assertIn("release_on_att", out); self.assertIn("2026-12-05 12:00 PM PT", out); self.assertIn("not yet", out)
                self.assertIn("att_loose_off", out)


if __name__ == "__main__":
    unittest.main()
