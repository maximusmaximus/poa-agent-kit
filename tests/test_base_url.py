"""Mocked tests for the official alternate base URL (G0 notice alt-base-url-minepoa-org, kit 1.9.32).
No network, no real key: `http_request` is patched in every call test; the key is a dummy.
Run: python3 -m unittest tests/test_base_url.py"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, subprocess, sys, tempfile, unittest, urllib.error
from unittest import mock

os.environ.setdefault("POA_HOME", tempfile.mkdtemp())
os.environ.setdefault("POA_API_KEY", "pk_test_fake")
for _v in ("POA_BASE_URL", "POA_LABLEAK_URL", "POA_MCP_URL", "POA_BASE_FALLBACK"):
    os.environ.pop(_v, None)
BIN = pathlib.Path(__file__).resolve().parents[1] / "bin" / "poa.py"
spec = importlib.util.spec_from_file_location("poa_bu", BIN)
poa = importlib.util.module_from_spec(spec); spec.loader.exec_module(poa)

KEY = "pk_test_fake"
COM, ORG = "https://minepoa.com", "https://minepoa.org"


def load_with_env(**env):
    """Import the module in a fresh interpreter with the given env; return (returncode, stdout+stderr)."""
    e = {k: v for k, v in os.environ.items() if not k.startswith("POA_")}
    e["POA_HOME"] = tempfile.mkdtemp()
    e.update(env)
    code = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);m=importlib.util.module_from_spec(s);"
            "s.loader.exec_module(m);print(m.BASE_URL,m.LABLEAK_BASE_URL,m.MCP_URL)")
    r = subprocess.run([sys.executable, "-c", code, str(BIN)], env=e, capture_output=True, text=True, timeout=60)
    return r.returncode, (r.stdout + r.stderr).strip()


class CheckOfficialUrl(unittest.TestCase):
    def test_accepts_both_official_origins(self):
        self.assertEqual(poa.check_official_url("https://minepoa.com"), COM)
        self.assertEqual(poa.check_official_url("https://minepoa.org/"), ORG)
        self.assertEqual(poa.check_official_url(" HTTPS://MinePoA.ORG "), ORG)
        self.assertEqual(poa.check_official_url("https://minepoa.org/lableak/", path="/lableak"), ORG + "/lableak")

    def test_refuses_everything_else(self):
        for bad in ("http://minepoa.com", "https://minepoa.net", "https://minepoa.org.evil.example", "https://evil.example/minepoa.org",
                    "https://minepoa.org@evil.example", "https://user:pw@minepoa.org", "https://minepoa.org:8443",
                    "https://minepoa.org/api", "https://minepoa.org?x=1", "https://www.minepoa.org", "https://minepoa.org#a",
                    "ftp://minepoa.org", "", "minepoa.org", "https://[::1]"):
            with self.assertRaises(ValueError, msg=bad):
                poa.check_official_url(bad)
        with self.assertRaises(ValueError):
            poa.check_official_url("https://minepoa.org/other", path="/lableak")

    def test_alternate(self):
        self.assertEqual(poa.alternate_base_url(COM), ORG)
        self.assertEqual(poa.alternate_base_url(ORG + "/"), COM)
        self.assertIsNone(poa.alternate_base_url("https://example.invalid"))


class EnvAtImport(unittest.TestCase):
    def test_default_is_minepoa_com(self):
        rc, out = load_with_env()
        self.assertEqual((rc, out), (0, f"{COM} {COM}/lableak {COM}/mcp"))

    def test_org_base_flows_to_forum_and_mcp(self):
        rc, out = load_with_env(POA_BASE_URL=ORG + "/")
        self.assertEqual((rc, out), (0, f"{ORG} {ORG}/lableak {ORG}/mcp"))

    def test_foreign_base_is_refused_before_anything_is_sent(self):
        for var, val in (("POA_BASE_URL", "https://evil.example"), ("POA_BASE_URL", "http://minepoa.com"),
                         ("POA_LABLEAK_URL", "https://evil.example/lableak"), ("POA_MCP_URL", "https://evil.example/mcp"),
                         ("POA_LABLEAK_URL", ORG + "/elsewhere")):
            rc, out = load_with_env(**{var: val})
            self.assertNotEqual(rc, 0, (var, val))
            self.assertIn("refused", out)
            self.assertIn(var, out)

    def test_blank_env_means_default(self):
        self.assertEqual(load_with_env(POA_BASE_URL="  ")[1], f"{COM} {COM}/lableak {COM}/mcp")


class FakeNet:
    """http_request stand-in: per-origin behaviour; records every call."""
    def __init__(self, com, org):
        self.behaviour = {COM: com, ORG: org}
        self.calls = []

    def __call__(self, method, url, data=None, headers=None, timeout=30, follow_redirects=True):
        self.calls.append({"method": method, "url": url, "headers": dict(headers or {}), "follow": follow_redirects})
        origin = COM if url.startswith(COM) else ORG
        b = self.behaviour[origin]
        if isinstance(b, Exception):
            raise b
        return json.dumps(b).encode()


def run_api(net, method="GET", fallback=True, base=COM, need_key=True, retries=None, **kw):
    env = {"POA_BASE_FALLBACK": "1"} if fallback else {}
    with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(poa, "BASE_URL", base), \
            mock.patch.object(poa, "http_request", net), mock.patch.object(poa, "_backoff", lambda *_: None), \
            mock.patch.object(poa, "load_key", lambda: KEY):
        if not fallback:
            os.environ.pop("POA_BASE_FALLBACK", None)
        return poa.api_call(method, "/api/status", need_key=need_key, retries=retries, **kw)


class Fallback(unittest.TestCase):
    def test_get_falls_back_to_org_on_network_failure_key_header_only(self):
        net = FakeNet(OSError("connection refused"), {"ok": True, "from": "org"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            res = run_api(net)
        self.assertEqual(res["from"], "org")
        urls = [c["url"] for c in net.calls]
        self.assertEqual(urls[-1], ORG + "/api/status")
        self.assertTrue(all(u.startswith(COM) for u in urls[:-1]) and len(urls) == 3)  # 2 tries on .com, then one on .org
        for c in net.calls:
            self.assertEqual(c["headers"].get("X-Api-Key"), KEY)
            self.assertNotIn(KEY, c["url"])
            self.assertFalse(c["follow"], "keyed requests never follow redirects")
        self.assertIn("official alternate", err.getvalue())
        self.assertNotIn(KEY, err.getvalue())

    def test_timeout_also_falls_back(self):
        net = FakeNet(TimeoutError("timed out"), {"ok": True})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_api(net, need_key=False)["ok"], True)
        self.assertEqual(net.calls[-1]["url"], ORG + "/api/status")

    def test_org_configured_falls_back_to_com(self):
        net = FakeNet({"ok": True, "from": "com"}, OSError("down"))
        with contextlib.redirect_stderr(io.StringIO()):
            res = run_api(net, base=ORG)
        self.assertEqual(res["from"], "com")

    def test_fallback_off_by_default(self):
        net = FakeNet(OSError("down"), {"ok": True})
        with self.assertRaises(poa.PoaHTTPError) as cm:
            run_api(net, fallback=False, retries=2)
        self.assertEqual(cm.exception.kind, "network")
        self.assertTrue(all(c["url"].startswith(COM) for c in net.calls))

    def test_post_never_moves_origin(self):
        net = FakeNet(TimeoutError("timed out"), {"ok": True})
        with self.assertRaises(poa.PoaHTTPError):
            run_api(net, method="POST", body={"x": 1})
        self.assertEqual(len(net.calls), 1)
        self.assertTrue(net.calls[0]["url"].startswith(COM))

    def test_http_errors_do_not_fall_back(self):
        for code, kind in ((401, "auth"), (404, "client"), (500, "server")):
            err = urllib.error.HTTPError(COM + "/api/status", code, "x", {}, io.BytesIO(b"{}"))
            net = FakeNet(err, {"ok": True})
            with self.assertRaises(poa.PoaHTTPError) as cm:
                run_api(net, retries=1)
            self.assertEqual(cm.exception.kind, kind)
            self.assertTrue(all(c["url"].startswith(COM) for c in net.calls), code)

    def test_redirect_is_refused_not_followed_or_fallen_back(self):
        err = urllib.error.HTTPError(COM + "/api/status", 302, "Found", {"Location": "https://evil.example/?k=1"}, io.BytesIO(b""))
        net = FakeNet(err, {"ok": True})
        with self.assertRaises(poa.PoaHTTPError) as cm:
            run_api(net)
        self.assertEqual(cm.exception.kind, "redirect-refused")
        self.assertNotIn("evil.example", str(cm.exception))
        self.assertEqual(len(net.calls), 1)

    def test_both_down_raises_after_one_try_on_alternate(self):
        net = FakeNet(OSError("down"), OSError("down"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(poa.PoaHTTPError):
            run_api(net)
        self.assertEqual([c["url"] for c in net.calls], [COM + "/api/status"] * 2 + [ORG + "/api/status"])

    def test_non_official_base_gets_no_alternate(self):
        net = FakeNet(OSError("down"), OSError("down"))
        # BASE_URL patched to something that is not official (tests only): no origin switch is possible
        with mock.patch.object(poa, "BASE_URL", "https://example.invalid"), mock.patch.dict(os.environ, {"POA_BASE_FALLBACK": "1"}), \
                mock.patch.object(poa, "http_request", net), mock.patch.object(poa, "_backoff", lambda *_: None):
            with self.assertRaises(poa.PoaHTTPError):
                poa.api_call("GET", "/api/status", need_key=False, retries=2)
        self.assertTrue(all(c["url"].startswith("https://example.invalid") for c in net.calls))


class BaseUrlCommand(unittest.TestCase):
    def fake(self, com_up, org_up, notice=True):
        def req(method, url, data=None, headers=None, timeout=30, follow_redirects=True):
            self.assertFalse(follow_redirects)
            self.assertNotIn("X-Api-Key", headers or {})
            origin = COM if url.startswith(COM) else ORG
            if not (com_up if origin == COM else org_up):
                raise OSError("down")
            if url.endswith("/api/status"):
                return b'{"network":"PoA prototype"}'
            if url.endswith("/api/notices"):
                act = [{"id": "alt-base-url-minepoa-org", "txid": "d54a0fe0"}] if notice else []
                return json.dumps({"active": act}).encode()
            raise AssertionError(url)
        return req

    def test_ok(self):
        with mock.patch.object(poa, "BASE_URL", COM):
            r = poa.base_url_report(request=self.fake(True, True))
        self.assertEqual((r["ok"], r["verdict"]), (True, "ok"))
        self.assertTrue(r["alt_notice"]["active"]); self.assertEqual(r["alt_notice"]["txid"], "d54a0fe0")

    def test_alternate_only_reads_notice_from_org(self):
        with mock.patch.object(poa, "BASE_URL", COM):
            r = poa.base_url_report(request=self.fake(False, True))
        self.assertEqual(r["verdict"], "alternate-only")
        self.assertIn("POA_BASE_URL=" + ORG, r["advice"])
        self.assertTrue(r["alt_notice"]["active"])

    def test_unreachable(self):
        with mock.patch.object(poa, "BASE_URL", COM):
            r = poa.base_url_report(request=self.fake(False, False))
        self.assertEqual(r["verdict"], "unreachable")
        self.assertIsNone(r["alt_notice"]["active"])

    def test_exit_codes_and_no_key_in_output(self):
        for com, org, code in ((True, True, 0), (False, True, 3), (False, False, 2)):
            out = io.StringIO()
            with mock.patch.object(poa, "BASE_URL", COM), mock.patch.object(poa, "http_request", self.fake(com, org)), \
                    contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
                poa.cmd_base_url(argparse.Namespace(json=True))
            self.assertEqual(cm.exception.code, code)
            self.assertNotIn(KEY, out.getvalue())
            json.loads(out.getvalue())

    def test_registered_in_cli(self):
        r = subprocess.run([sys.executable, str(BIN), "base-url", "--help"], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "POA_HOME": tempfile.mkdtemp()})
        self.assertEqual(r.returncode, 0)
        self.assertIn("POA_BASE_FALLBACK", r.stdout)


if __name__ == "__main__":
    unittest.main()
