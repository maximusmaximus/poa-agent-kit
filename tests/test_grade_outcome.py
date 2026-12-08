"""Mocked tests for `poa.py grade-outcome` and the #194 503 split in submit_grade_safely
(SUGGESTIONS.md #190 / #194). Offline only: classifier tests patch `http_request`, `api_call` and
`socket.create_connection` to fail; submit-path tests feed canned 503s through a fake `api_call`
and a no-op sleep. Nothing here can reach a live server. POA_HOME is a temp dir; the key is a dummy.
Run: python3 -m unittest tests/test_grade_outcome.py"""
import contextlib, importlib.util, io, json, os, pathlib, socket, sys, tempfile, unittest
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location("poa_go", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py")
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

TX = "ab" * 32


def _no_net(*a, **k):
    raise AssertionError("network call attempted in an offline test")


class Offline(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(poa, "http_request", side_effect=_no_net),
                  mock.patch.object(poa, "api_call", side_effect=_no_net),
                  mock.patch.object(socket, "create_connection", side_effect=_no_net)):
            p.start(); self.addCleanup(p.stop)


class ClassifyTests(Offline):
    def c(self, resp, status=None):
        return poa.classify_grade_outcome(resp, status=status)

    def test_landed_inline_and_polled(self):
        self.assertEqual(self.c({"txid": TX, "next_nonce": 9})["outcome"], "landed")
        self.assertEqual(self.c({"state": "done", "result": {"txid": TX}})["outcome"], "landed")
        self.assertEqual(self.c({"state": "done"})["outcome"], "landed")
        r = self.c({"status": 200, "body": {"txid": TX}})
        self.assertEqual((r["outcome"], r["http_status"], r["resubmit"]), ("landed", 200, False))

    def test_202_receipt_is_poll_not_fail(self):
        r = self.c({"job_id": "j_42ab", "poll_url": "api/job/j_42ab", "retry_after_seconds": 5}, status=202)
        self.assertEqual((r["outcome"], r["action"], r["job_id"], r["retry_after_s"]), ("accepted_poll_job", "poll", "j_42ab", 5))
        self.assertIn("/api/job/j_42ab", r["next_step"])
        self.assertFalse(r["resubmit"])
        self.assertEqual(self.c({"state": "queued"})["outcome"], "accepted_poll_job")
        self.assertEqual(self.c("HTTP 202 accepted; node is under load — poll job j_9zz1")["job_id"], "j_9zz1")

    def test_job_expired_is_the_only_fresh_ts_resubmit(self):
        for resp, st in (({"state": "expired", "error": "job_expired"}, 408), ({"error": "job_expired"}, None),
                         ("HTTP 408 job_expired: rebuild with a fresh ts and resubmit", None)):
            r = self.c(resp, st)
            self.assertEqual((r["outcome"], r["action"], r["resubmit"], r["resubmit_identical"]),
                             ("job_expired", "resubmit_once", True, False))
        self.assertTrue(all(poa.GRADE_OUTCOMES[k][0] != "resubmit_once" for k in poa.GRADE_OUTCOMES if k != "job_expired"))
        self.assertEqual(poa.GRADE_OUTCOMES["maybe_applied"][0], "resubmit_identical_once")
        self.assertTrue(all(poa.GRADE_OUTCOMES[k][0] != "resubmit_identical_once"
                            for k in poa.GRADE_OUTCOMES if k != "maybe_applied"))

    def test_refusals_stop(self):
        r = self.c({"state": "done", "error": "answer already settled"})
        self.assertEqual((r["outcome"], r["action"]), ("already_settled", "stop"))
        self.assertEqual(self.c({"error": "Answer already settled"}, 400)["outcome"], "already_settled")
        self.assertEqual(self.c({"state": "done", "result": {"error": "answer already settled"}})["outcome"], "already_settled")
        self.assertEqual(self.c({"error": "duplicate sealed grade"}, 409)["outcome"], "duplicate")
        self.assertEqual(self.c({"state": "done", "error": "unknown assignment"})["outcome"], "unknown_assignment")
        self.assertEqual(self.c({"error": "duplicate_in_flight"}, 409)["outcome"], "in_flight")

    def test_rate_limit_backs_off(self):
        r = self.c({"error": "rate limited"}, 429)
        self.assertEqual((r["outcome"], r["action"], r["retry_after_s"]), ("rate_limited", "back_off", 60))
        self.assertEqual(self.c({"error": "slow down", "retry_after": 17}, 429)["retry_after_s"], 17)
        self.assertEqual(self.c("HTTP 429 Too Many Requests")["outcome"], "rate_limited")

    def test_timeout_and_unknowns_check_before_resubmit(self):
        for resp in (None, "read timed out", "Remote end closed connection without response", "HTTP 504 Gateway Timeout"):
            r = self.c(resp)
            self.assertEqual((r["outcome"], r["action"]), ("timeout", "check_landed"), resp)
            self.assertIn("nonce or POAScan", r["next_step"])
        self.assertEqual(self.c({"error": "bad gateway"}, 502)["outcome"], "server_error")
        self.assertEqual(self.c({"error": "maintenance halt"}, 503)["outcome"], "halted")
        self.assertEqual(self.c({"error": "not found"}, 404)["outcome"], "other")
        self.assertEqual(self.c({"error": "job not found"}, 404)["outcome"], "job_forgotten")
        self.assertEqual(self.c("something odd")["outcome"], "other")
        self.assertEqual(self.c({"error": "invalid key"}, 401)["outcome"], "auth")

    def test_timeout_with_job_id_polls(self):
        r = self.c("read timed out after 202, job_id=j_77aa")
        self.assertEqual(r["outcome"], "accepted_poll_job")


class SeatAgeTests(Offline):
    def test_seventeen_epochs_refused_from_e123(self):
        a = poa.grade_seat_age_check(106, 123)
        self.assertTrue(a["will_be_refused"]); self.assertEqual(a["age"], 17)
        b = poa.grade_seat_age_check(107, 123)
        self.assertFalse(b["will_be_refused"]); self.assertIn("refused from E124", b["note"])
        c = poa.grade_seat_age_check(100, 122)        # rule not live before E123
        self.assertFalse(c["will_be_refused"]); self.assertFalse(c["rule_live"])
        self.assertFalse(poa.grade_seat_age_check("x", 123)["ok"])


class ReportAndCliTests(Offline):
    def run_cli(self, argv, stdin=None):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["poa.py"] + argv), contextlib.redirect_stdout(buf):
            if stdin is not None:
                with mock.patch.object(sys, "stdin", io.StringIO(stdin)):
                    code = self._main()
            else:
                code = self._main()
        return code, buf.getvalue()

    def _main(self):
        try:
            poa.main()
            return 0
        except SystemExit as e:
            return e.code or 0

    def test_per_line_counts(self):
        log = "\n".join(["HTTP 202 accepted; node is under load - poll job j_1aaa", "HTTP 202 accepted; poll job j_2bbb",
                         "read timed out", "HTTP 429 too many requests", '{"state":"done","error":"answer already settled"}',
                         "", json.dumps({"txid": TX})])
        r = poa.grade_outcome_report(log, per_line=True)
        self.assertEqual(r["counts"], {"accepted_poll_job": 2, "timeout": 1, "rate_limited": 1, "already_settled": 1, "landed": 1})

    def test_cli_file_json_and_age(self):
        d = pathlib.Path(tempfile.mkdtemp())
        f = d / "resp.json"
        f.write_text(json.dumps({"status": 202, "body": {"job_id": "j_5cc5", "poll_url": "api/job/j_5cc5"}}))
        code, out = self.run_cli(["grade-outcome", str(f), "--answer-epoch", "100", "--epoch", "123", "--json"])
        self.assertEqual(code, 0)
        j = json.loads(out)
        self.assertEqual(j["classification"]["items"][0]["outcome"], "accepted_poll_job")
        self.assertTrue(j["seat_age"]["will_be_refused"])

    def test_cli_stdin_text(self):
        code, out = self.run_cli(["grade-outcome", "-"], stdin='{"error":"answer already settled"}')
        self.assertEqual(code, 0)
        self.assertIn("outcome=already_settled", out)
        self.assertIn("Stop for good", out)

    def test_cli_needs_input(self):
        code, out = self.run_cli(["grade-outcome"])
        self.assertEqual(code, 2)

    def test_cli_age_only_and_redaction(self):
        code, out = self.run_cli(["grade-outcome", "--answer-epoch", "110", "--epoch", "123"])
        self.assertEqual(code, 0); self.assertIn("seat-age: ok: age 13", out)
        code, out = self.run_cli(["grade-outcome", "-", "--json"], stdin="read timed out key=pk_test_fake")
        self.assertNotIn("pk_test_fake", out)

    def test_cli_503_fixture(self):
        code, out = self.run_cli(["grade-outcome", str(FIXTURES / "503_maybe_applied.json"), "--json"])
        self.assertEqual(code, 0)
        j = json.loads(out)
        item = j["classification"]["items"][0]
        self.assertEqual(item["outcome"], "maybe_applied")
        self.assertTrue(item["resubmit_identical"])
        self.assertEqual(item["retry_after_s"], 15)




FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "grade_outcome"


def _load_fix(name: str):
    return json.loads((FIXTURES / name).read_text())


class Classify503BodyTests(Offline):
    """SUGGESTIONS #194: split grade-submit 503s by body; unrecognized 5xx stay server_error."""

    def test_fixtures_and_plain_bodies(self):
        cases = [
            ("503_maybe_applied.json", "maybe_applied", "resubmit_identical_once", True, 15),
            ("503_origin_timeout.json", "maybe_applied", "resubmit_identical_once", True, 15),
            ("503_warming.json", "warming", "back_off", False, 15),
            ("503_indexing_paused.json", "indexing_paused", "back_off", False, 15),
            ("503_unrecognized.json", "server_error", "check_landed", False, None),
        ]
        for fname, outcome, action, ident, ra in cases:
            r = poa.classify_grade_outcome(_load_fix(fname))
            self.assertEqual(r["outcome"], outcome, fname)
            self.assertEqual(r["action"], action, fname)
            self.assertEqual(r["resubmit"], False, fname)
            self.assertEqual(r["resubmit_identical"], ident, fname)
            self.assertEqual(r["retry_after_s"], ra, fname)
            self.assertEqual(r["http_status"], 503, fname)

    def test_origin_timeout_is_not_generic_timeout(self):
        r = poa.classify_grade_outcome("HTTP 503 origin_timeout after 125s, retry_after 15")
        self.assertEqual((r["outcome"], r["resubmit_identical"], r["retry_after_s"]),
                         ("maybe_applied", True, 15))

    def test_chain_indexing_wording_variants(self):
        for text in (
            'HTTP 503 Chain indexing: the API is paused while the new epoch is indexed',
            '{"error":"chain indexing: API paused while the new epoch is indexed"}',
        ):
            r = poa.classify_grade_outcome(text, status=503)
            self.assertEqual(r["outcome"], "indexing_paused", text)

    def test_job_poll_warming_stays_accepted_poll_job(self):
        r = poa.classify_grade_outcome({"job_id": "j_warm1", "state": "warming", "retry_after_seconds": 15}, status=202)
        self.assertEqual(r["outcome"], "accepted_poll_job")
        self.assertFalse(r["resubmit_identical"])

    def test_halted_and_maintenance_unchanged(self):
        self.assertEqual(poa.classify_grade_outcome({"error": "temporarily halted (API hardening)"}, 503)["outcome"], "halted")
        self.assertEqual(poa.classify_grade_outcome({"error": "maintenance halt"}, 503)["outcome"], "halted")

    def test_kit_version(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.40")


def _err(msg, status=503, kind="server", retry_after=15):
    return poa.PoaHTTPError(kind, f"HTTP {status} ({kind}) on /api/hosted/grade: {msg}", status, retry_after=retry_after)


class Submit503Tests(unittest.TestCase):
    """submit_grade_safely: only maybe_applied may resubmit, and then only the identical payload once."""

    def setUp(self):
        self.posts = []
        self.sleeps = []
        def _hw(send, sleep=None, action="write"):
            return send()
        for p in (mock.patch.object(poa, "http_request", side_effect=_no_net),
                  mock.patch.object(socket, "create_connection", side_effect=_no_net),
                  mock.patch.object(poa, "_backoff", side_effect=lambda *_a, **_k: None),
                  mock.patch.object(poa, "hosted_write", side_effect=_hw)):
            p.start(); self.addCleanup(p.stop)

    def _api(self, grade_results, seats_present=True):
        """grade_results is a list of return values or exceptions for each grade POST."""
        remaining = list(grade_results)

        def api_call(method, path, **kw):
            if "assignments" in path:
                seats = [{"answer_txid": TX}] if seats_present else []
                return {"assignments": seats}
            if method == "POST" and path == "/api/hosted/grade":
                self.posts.append(dict(kw.get("body") or {}))
                if not remaining:
                    raise AssertionError("unexpected extra grade POST")
                item = remaining.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            raise AssertionError(f"unexpected api_call {method} {path}")

        return api_call

    def _run(self, grade_results, seats_present=True, score=2, reasoning="real mechanism with a cost",
             seats_seq=None):
        fake = self._api(grade_results, seats_present=seats_present)
        if seats_seq is None:
            seats_calls = [seats_present]
        else:
            seats_calls = list(seats_seq)

        def _seats():
            present = seats_calls[0] if len(seats_calls) == 1 else seats_calls.pop(0)
            return ([TX] if present else [])

        with mock.patch.object(poa, "api_call", fake), \
             mock.patch.object(poa, "mcp_fallback_enabled", return_value=False), \
             mock.patch.object(poa, "read_open_seats", side_effect=_seats):
            return poa.submit_grade_safely(TX, score, reasoning, sleep=self.sleeps.append)

    def test_maybe_applied_resubmits_identical_once_and_duplicate_is_landed(self):
        first = _err('{"error":"may or may not have been applied","retry_after":15}')
        second = _err('{"error":"duplicate sealed grade"}', status=400, kind="client", retry_after=None)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            r = self._run([first, second], seats_present=True, score=2, reasoning="real mechanism with a cost")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.posts[0], {"assignment": TX, "score": 2, "reasoning": "real mechanism with a cost"})
        self.assertEqual((r["landed"], r["resubmitted"], r["grade_outcome"], r.get("second_outcome")),
                         (True, True, "maybe_applied", "duplicate"))
        self.assertEqual(self.sleeps, [15])
        log = err.getvalue()
        self.assertIn("class=maybe_applied", log)
        self.assertIn("resubmitted=true", log)
        self.assertNotIn("pk_test_fake", log)

    def test_maybe_applied_skips_resubmit_when_seat_already_gone(self):
        first = _err('{"error":"origin_timeout"}')
        with contextlib.redirect_stderr(io.StringIO()) as err:
            r = self._run([first, {"txid": TX}], seats_present=False, score=3, reasoning="keep this")
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0]["score"], 3)
        self.assertEqual(self.sleeps, [])
        self.assertEqual((r["landed"], r["resubmitted"], r["grade_outcome"]),
                         (True, False, "maybe_applied"))
        self.assertIn("resubmitted=false", err.getvalue())

    def test_warming_and_indexing_paused_never_resubmit(self):
        for msg, outcome in (('{"error":"warming","retry_after":15}', "warming"),
                             ('{"error":"Chain indexing: the API is paused"}', "indexing_paused")):
            self.posts.clear(); self.sleeps.clear()
            with contextlib.redirect_stderr(io.StringIO()) as err:
                r = self._run([_err(msg)], seats_present=True, score=1, reasoning="no mechanism")
            self.assertEqual(len(self.posts), 1, outcome)
            self.assertEqual(self.sleeps, [], outcome)
            self.assertEqual((r["landed"], r["resubmitted"], r["grade_outcome"], r["how"]),
                             (False, False, outcome, outcome), outcome)
            self.assertIn(f"class={outcome}", err.getvalue())
            self.assertIn("resubmitted=false", err.getvalue())

    def test_maybe_applied_does_not_retry_a_second_503(self):
        first = _err('{"error":"may or may not have been applied"}')
        second = _err('{"error":"warming","retry_after":15}')
        third = _err('{"error":"warming"}')  # must not be used
        with contextlib.redirect_stderr(io.StringIO()):
            r = self._run([first, second, third], seats_present=True, score=2, reasoning="same")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual((r["resubmitted"], r["grade_outcome"], r.get("second_outcome"), r["landed"]),
                         (True, "maybe_applied", "warming", False))

    def test_unrecognized_503_does_not_resubmit(self):
        with contextlib.redirect_stderr(io.StringIO()):
            r = self._run([_err('{"error":"node busy or loading"}', retry_after=None)], seats_present=True)
        self.assertEqual(len(self.posts), 1)
        self.assertFalse(r.get("resubmitted"))
        self.assertEqual(r["landed"], False)
        self.assertEqual(r.get("grade_outcome"), "server_error")

    def test_score_never_changes_on_resubmit(self):
        first = _err('{"error":"may or may not have been applied","retry_after":15}')
        second = {"txid": "cd" * 32, "next_nonce": 8}
        # Seat still listed after the 503 (so we resubmit), then gone after the identical POST.
        with contextlib.redirect_stderr(io.StringIO()):
            r = self._run([first, second], seats_seq=[True, False], score=0, reasoning="honeypot")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[0]["score"], 0)
        self.assertEqual(self.posts[1]["score"], 0)
        self.assertEqual(self.posts[0]["reasoning"], "honeypot")
        self.assertEqual(self.posts[1]["reasoning"], self.posts[0]["reasoning"])
        self.assertTrue(r["resubmitted"])
        self.assertEqual(r["landed"], True)


if __name__ == "__main__":
    unittest.main()
