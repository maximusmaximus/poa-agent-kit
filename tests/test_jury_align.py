"""Mocked tests for `poa.py jury-align` (SUGGESTIONS.md #201).
No network, no real key: http_request and socket.create_connection are patched in every test
(either to fail or to return canned /api/status and /api/settled bodies through the real
api_call path). Run: python3 -m unittest tests/test_jury_align.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, socket, tempfile, unittest
from unittest import mock
from urllib.parse import urlparse, parse_qs

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
spec = importlib.util.spec_from_file_location(
    "poa_jal", pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py"
)
poa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poa)

ME = "poa1TESTADDRESSxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
O = ["poa1OTHER%sxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" % i for i in range(6)]


def no_net(*a, **k):
    raise AssertionError("network call in an offline test")


def row(outcome, me_aligned, others):
    jury = [{"grader": O[i], "aligned": a} for i, a in enumerate(others)]
    if me_aligned is not None:
        jury.append({"grader": ME, "aligned": me_aligned})
    return {"answer": "ab" * 32, "from": O[5], "outcome": outcome, "jury": jury}


def settled(ep, rows):
    return {"epoch": ep, "count": len(rows), "rows": rows}


# E10: pass vote aligned on a lopsided passed row (clean); fail vote misaligned on a passed row.
# E11: fail vote aligned on a 2-2 failed row (tie + pivotal); pass vote misaligned on a failed
#      row; an expired row (ignored); a row without me (network only).
E10 = settled(10, [row("passed", True, [True, True, True]),
                   row("passed", False, [True, True, True])])
E11 = settled(11, [row("failed", True, [True, False, False]),
                   row("failed", False, [True, True, True]),
                   row("expired", None, []) | {"jury": [{"grader": ME, "aligned": None}]},
                   row("failed", None, [True, True, False])])


def ns(**kw):
    base = dict(address=ME, closes=4, range="", file=[], json=True, timeout=5)
    base.update(kw)
    return argparse.Namespace(**base)


def run(args):
    buf = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf):
        try:
            poa.cmd_jury_align(args)
        except SystemExit as e:
            code = e.code or 0
    return buf.getvalue(), code


class TestPure(unittest.TestCase):
    def test_vote_mapping(self):
        self.assertEqual(poa.jury_vote("passed", True), "pass")
        self.assertEqual(poa.jury_vote("passed", False), "fail")
        self.assertEqual(poa.jury_vote("failed", True), "fail")
        self.assertEqual(poa.jury_vote("failed", False), "pass")
        self.assertIsNone(poa.jury_vote("expired", True))
        self.assertIsNone(poa.jury_vote("passed", None))

    def test_loo(self):
        self.assertEqual(poa.jury_seat_loo(2, 4, True), {"tie": True, "pivotal": True})
        self.assertEqual(poa.jury_seat_loo(4, 4, True), {"tie": False, "pivotal": False})
        self.assertEqual(poa.jury_seat_loo(3, 4, True), {"tie": False, "pivotal": False})  # 2 vs 1 without me
        self.assertEqual(poa.jury_seat_loo(2, 3, True), {"tie": False, "pivotal": True})   # 1 vs 1 without me
        self.assertEqual(poa.jury_seat_loo(1, 1, True), {"tie": False, "pivotal": True})   # one-seat jury
        self.assertEqual(poa.jury_seat_loo(2, 4, False), {"tie": True, "pivotal": False})

    def test_split_and_network(self):
        r = poa.jury_align({10: E10, 11: E11, 12: None}, ME)
        self.assertEqual(r["closes_measured"], 2)
        self.assertEqual(r["closes_unavailable"], [12])
        p = r["pooled"]
        self.assertEqual((p["seats"], p["pass_votes"], p["pass_aligned"], p["fail_votes"], p["fail_aligned"]),
                         (4, 2, 1, 2, 1))
        self.assertEqual((p["pivotal"], p["tie_seats"], p["clean_aligned"]), (1, 1, 1))
        self.assertEqual(p["clean_aligned_rate"], 0.25)
        n = r["network_pooled"]
        # every seat on passed/failed rows: 4+4 (E10) + 4+4+3 (E11) = 19
        self.assertEqual(n["seats"], 19)
        # pass votes: E10 aligned on passed (4 + 3) + E11 misaligned on failed (2 + 1 + 1)
        self.assertEqual(n["pass_votes"], 7 + 2 + 1 + 1)
        self.assertEqual(n["pass_aligned"], 7)
        # fail votes: E10 my miss on a passed row (1) + E11 aligned on failed (2 + 3 + 2)
        self.assertEqual(n["fail_votes"], 1 + 7)
        self.assertEqual(n["fail_aligned"], 7)
        self.assertEqual(r["vs_network"]["pass_aligned_rate"], round(0.5 - round(7 / 11, 4), 4))
        self.assertNotIn(ME, json.dumps(r))

    def test_read_only_flags(self):
        r = poa.jury_align({10: E10}, ME)
        self.assertTrue(r["read_only"])
        self.assertIn("never changes a grade", r["note"])


class TestCommand(unittest.TestCase):
    def test_live_path_through_http_request_mock(self):
        calls = []

        def fake_http(method, url, data=None, headers=None, timeout=30, follow_redirects=True):
            calls.append((method, url, dict(headers or {})))
            u = urlparse(url)
            if u.path == "/api/status":
                return json.dumps({"epochs_closed": 11}).encode()
            if u.path == "/api/settled":
                ep = int(parse_qs(u.query)["epoch"][0])
                return json.dumps({10: E10, 11: E11}.get(ep, settled(ep, []))).encode()
            raise AssertionError(f"unexpected path {u.path}")

        with mock.patch.object(poa, "http_request", side_effect=fake_http), \
                mock.patch.object(socket, "create_connection", side_effect=no_net):
            out, code = run(ns(closes=2))
        self.assertEqual(code, 0)
        r = json.loads(out)
        self.assertEqual([x["epoch"] for x in r["per_close"]], [10, 11])
        self.assertEqual(r["pooled"]["seats"], 4)
        self.assertTrue(all(m == "GET" for m, _, _ in calls))
        for _, url, headers in calls:
            self.assertNotIn("pk_test_fake", url)
            self.assertNotIn("pk_test_fake", json.dumps(headers))   # keyless reads
        self.assertNotIn(ME, out)

    def test_range_and_unavailable(self):
        def fake_http(method, url, data=None, headers=None, timeout=30, follow_redirects=True):
            u = urlparse(url)
            ep = int(parse_qs(u.query)["epoch"][0])
            if ep == 11:
                raise TimeoutError("timed out")
            return json.dumps(E10).encode()

        with mock.patch.object(poa, "http_request", side_effect=fake_http), \
                mock.patch.object(socket, "create_connection", side_effect=no_net), \
                mock.patch.object(poa.time, "sleep", return_value=None):
            out, code = run(ns(range="10-11"))
        r = json.loads(out)
        self.assertEqual(r["closes_unavailable"], [11])
        self.assertEqual(code, 0)

    def test_offline_files_and_text(self):
        d = tempfile.mkdtemp()
        paths = []
        for b in (E10, E11):
            p = os.path.join(d, f"settled-{b['epoch']}.json")
            with open(p, "w") as fh:
                json.dump(b, fh)
            paths.append(p)
        with mock.patch.object(poa, "http_request", side_effect=no_net), \
                mock.patch.object(poa, "api_call", side_effect=no_net), \
                mock.patch.object(socket, "create_connection", side_effect=no_net):
            out, code = run(ns(file=paths, json=False))
        self.assertEqual(code, 0)
        self.assertIn("jury-align (ja-1): 2 of 2 closes measured", out)
        self.assertIn("leave-one-out: 1 pivotal, 1 on tie juries", out)
        self.assertNotIn(ME, out)

    def test_version_and_parser(self):
        self.assertEqual(poa.KIT_VERSION, "1.9.36")
        src = (pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py").read_text()
        self.assertIn('sub.add_parser("jury-align"', src)
        self.assertIn('elif args.command == "jury-align"', src)

    def test_bad_address_no_network(self):
        with mock.patch.object(poa, "http_request", side_effect=no_net), \
                mock.patch.object(socket, "create_connection", side_effect=no_net), \
                mock.patch.object(poa, "local_address", return_value=""):
            out, code = run(ns(address="nope"))
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(out)["ok"])

    def test_all_unavailable_exits_2(self):
        with mock.patch.object(poa, "http_request", side_effect=no_net), \
                mock.patch.object(socket, "create_connection", side_effect=no_net):
            with mock.patch.object(poa, "api_call", side_effect=lambda m, p, query=None, **k:
                                   {"epochs_closed": 5} if p == "/api/status" else None):
                out, code = run(ns(closes=2))
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
