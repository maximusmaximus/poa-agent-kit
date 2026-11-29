"""Offline tests for the BOM-safe, date-parsed answered-epoch check and `poa.py answered-check`
(SUGGESTIONS.md #202). No network, no real key: http_request, api_call and
socket.create_connection are patched to fail in every test; logs are temp files.
Run: python3 -m unittest tests/test_answered_check.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, socket, sys, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location(
    "poa_ac", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py"
)
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

BOM = "\ufeff"
PRE = "2026-10-18T18:20:00.000000+00:00\tchain=poa-testnet-3\tepoch=141\twords=a,b,c\told testnet answer"
MAIN = "2026-11-28T10:00:00.123456+00:00\tchain=poa-mainnet-1\tepoch=141\twords=a,b,c\tmainnet answer"
PS_MAIN = "2026-11-28T10:00:00.1234567-08:00\tepoch=143\tpowershell answer"   # Get-Date -Format o
PS_PRE = "2026-10-20T10:00:00.1234567-07:00\tepoch=144\tpowershell testnet answer"
GARBAGE = "not-a-date\tchain=poa-mainnet-1\tepoch=145\tgarbage ts"
H_PRE = "2026-10-18T18:20-07:00 | node=pc | epoch=150 | event=ANSWERED | words=x | note=testnet"
H_MAIN = "2026-11-29T09:26-08:00 | node=pc | epoch=151 | event=ANSWERED | words=x | note=ok"
H_GRADED = "2026-11-29T09:30-08:00 | node=pc | epoch=152 | event=GRADED | words=x | note=not an answer"


def no_net(*a, **k):
    raise AssertionError("network call in an offline test")


class AnsweredCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.alog = self.tmp / "answers.log"
        self.hlog = self.tmp / "LOG.md"
        patches = [mock.patch.object(poa, "http_request", side_effect=no_net),
                   mock.patch.object(poa, "api_call", side_effect=no_net),
                   mock.patch.object(socket, "create_connection", side_effect=no_net),
                   mock.patch.object(poa, "ANSWERS_LOG", self.alog),
                   mock.patch.object(poa, "HANDOFF_LOG", self.hlog)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write(self, path, lines, bom=False):
        path.write_bytes(((BOM if bom else "") + "\n".join(lines) + "\n").encode("utf-8"))

    # --- the bug: a BOM on a pre-genesis row used to read as a mainnet answer ---
    def test_kit_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.30")

    def test_old_string_compare_was_wrong(self):
        self.assertTrue((BOM + "2026-10-18") >= poa.MAINNET_GENESIS_UTC)  # why #202 exists

    def test_bom_prefixed_pre_genesis_row_is_not_answered(self):
        self.write(self.alog, [PRE], bom=True)
        self.assertFalse(poa.has_answered_epoch_locally(141))

    def test_bom_prefixed_mainnet_row_is_answered(self):
        self.write(self.alog, [MAIN], bom=True)
        self.assertTrue(poa.has_answered_epoch_locally(141))

    def test_bom_on_every_line_and_mid_file(self):
        self.alog.write_bytes(("\n".join(BOM + l for l in [PRE, PS_PRE]) + "\n").encode("utf-8"))
        self.assertFalse(poa.has_answered_epoch_locally(141))
        self.assertFalse(poa.has_answered_epoch_locally(144))

    def test_garbage_timestamp_never_counts(self):
        self.write(self.alog, [GARBAGE])
        self.assertFalse(poa.has_answered_epoch_locally(145))

    def test_powershell_seven_digit_fraction_and_offset(self):
        self.write(self.alog, [PS_MAIN, PS_PRE], bom=True)
        self.assertTrue(poa.has_answered_epoch_locally(143))
        self.assertFalse(poa.has_answered_epoch_locally(144))

    def test_epoch_marker_is_exact(self):
        self.write(self.alog, [MAIN])
        self.assertFalse(poa.has_answered_epoch_locally(14))
        self.assertFalse(poa.has_answered_epoch_locally(1410))

    def test_handoff_log_bom_and_dates(self):
        self.write(self.hlog, [H_PRE, H_MAIN, H_GRADED], bom=True)
        self.assertFalse(poa.has_answered_epoch_locally(150))
        self.assertTrue(poa.has_answered_epoch_locally(151))
        self.assertFalse(poa.has_answered_epoch_locally(152))

    def test_genesis_boundary(self):
        self.write(self.alog, ["2026-10-24T21:00:00+00:00\tepoch=160\tx", "2026-10-24T20:59:59+00:00\tepoch=161\tx",
                               "2026-10-24T21:00:00\tepoch=162\tnaive utc"])
        self.write(self.hlog, ["2026-10-24T14:00 | node=pc | epoch=163 | event=ANSWERED | x",
                               "2026-10-24T13:59 | node=pc | epoch=164 | event=ANSWERED | x"])
        self.assertTrue(poa.has_answered_epoch_locally(160))
        self.assertFalse(poa.has_answered_epoch_locally(161))
        self.assertTrue(poa.has_answered_epoch_locally(162))
        self.assertTrue(poa.has_answered_epoch_locally(163))
        self.assertFalse(poa.has_answered_epoch_locally(164))

    def test_missing_logs_and_none(self):
        self.assertFalse(poa.has_answered_epoch_locally(141))
        self.assertFalse(poa.has_answered_epoch_locally(None))

    def test_is_challenge_answered_uses_fixed_check(self):
        self.write(self.alog, [PRE], bom=True)
        self.assertFalse(poa.is_challenge_answered({"epoch": 141}))
        self.assertTrue(poa.is_challenge_answered({"epoch": 141, "answered": True}))

    def test_other_log_readers_strip_bom(self):
        self.write(self.alog, [MAIN], bom=True)
        rows = poa.own_answers_from_log(self.alog)
        self.assertEqual(rows[0]["epoch"], "141")
        self.assertTrue(all(not l.startswith(BOM) for l in poa.read_log_lines(self.alog)))

    def test_parse_log_ts(self):
        self.assertIsNone(poa.parse_log_ts(""))
        self.assertIsNone(poa.parse_log_ts("2026-13-40T00:00"))
        self.assertEqual(poa.parse_log_ts("2026-11-01T00:00:00Z").isoformat(), "2026-11-01T00:00:00+00:00")
        self.assertEqual(poa.parse_log_ts(BOM + "2026-11-01T00:00:00.1234567-08:00").isoformat(),
                         "2026-11-01T08:00:00.123456+00:00")

    # --- the command ---
    def run_cmd(self, **kw):
        base = dict(epoch=None, answers_log=None, handoff_log=None, json=True)
        base.update(kw)
        buf = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(buf):
            try:
                poa.cmd_answered_check(argparse.Namespace(**base))
            except SystemExit as e:
                code = e.code or 0
        return code, buf.getvalue()

    def test_cmd_epoch_not_answered_flags_bom_row(self):
        self.write(self.alog, [PRE, GARBAGE], bom=True)
        code, out = self.run_cmd(epoch=141)
        r = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(r["answered_locally"])
        a = r["sources"]["answers_log"]
        self.assertEqual(a["bom_lines"], 1)
        self.assertEqual(a["rows"][0]["verdict"], "pre_genesis")
        self.assertEqual(a["bom_rows_old_check_miscounted"][0]["epoch"], "141")
        self.assertTrue(r["read_only"])

    def test_cmd_epoch_answered_exit0(self):
        self.write(self.hlog, [H_MAIN])
        code, out = self.run_cmd(epoch=151)
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["answered_locally"])

    def test_cmd_summary_and_text(self):
        self.write(self.alog, [PRE, MAIN, GARBAGE], bom=True)
        code, out = self.run_cmd()
        r = json.loads(out)
        self.assertEqual(code, 3)  # warnings present
        self.assertEqual(r["sources"]["answers_log"]["counts"], {"mainnet": 1, "pre_genesis": 1, "bad_timestamp": 1})
        self.assertEqual(r["sources"]["answers_log"]["latest_mainnet_epoch"], 141)
        code, out = self.run_cmd(json=False, epoch=141)
        self.assertIn("ANSWERED locally", out)
        self.assertIn("BOM", out)
        self.write(self.alog, [MAIN])
        code, _ = self.run_cmd()
        self.assertEqual(code, 0)

    def test_cmd_explicit_paths_and_parser(self):
        other = self.tmp / "other.log"
        self.write(other, [MAIN], bom=True)
        code, out = self.run_cmd(epoch=141, answers_log=str(other), handoff_log=str(self.tmp / "none.md"))
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["sources"]["handoff_log"]["present"])
        argv = ["poa.py", "answered-check", "--epoch", "141", "--answers-log", str(other), "--json"]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                poa.main()
        self.assertEqual(cm.exception.code, 0)
        self.assertTrue(json.loads(buf.getvalue())["answered_locally"])


if __name__ == "__main__":
    unittest.main()
