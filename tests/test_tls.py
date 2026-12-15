"""HTTPS trust: the context every request uses, and the --check-tls entry point.

The network is stubbed; no test reaches GitHub.

Run from the repository root: python -m unittest discover -s tests
"""

import importlib.util
import io
import os
import ssl
import sys
import types
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
UPDATER_PATH = os.path.join(HERE, "..", "src", "updater.py")

_spec = importlib.util.spec_from_file_location("updater", UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)


def fake_certifi(path="/bundle/cacert.pem"):
    module = types.ModuleType("certifi")
    module.where = lambda: path
    module.__version__ = "test"
    return module


class FakeContext:
    def __init__(self):
        self.loaded = []

    def load_verify_locations(self, cafile=None, capath=None, cadata=None):
        self.loaded.append(cafile)

    def cert_store_stats(self):
        return {"x509_ca": 7 * len(self.loaded)}


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class BuildContextTest(unittest.TestCase):
    def build(self, certifi_module):
        ctx = FakeContext()
        with mock.patch.object(updater.ssl, "create_default_context", return_value=ctx) as create, \
                mock.patch.dict(sys.modules, {"certifi": certifi_module}):
            built, note = updater.build_tls_context()
        self.assertIs(built, ctx)
        # The system's certificates stay: the default context is built without a cafile of ours.
        create.assert_called_once_with()
        return ctx, note

    def test_certifi_bundle_is_added_to_the_system_certificates(self):
        ctx, note = self.build(fake_certifi("/bundle/cacert.pem"))
        self.assertEqual(ctx.loaded, ["/bundle/cacert.pem"])
        self.assertIn("system certificates + certifi test", note)
        self.assertIn("7 CA certificates loaded", note)

    def test_without_certifi_the_system_certificates_still_serve(self):
        ctx, note = self.build(None)  # None in sys.modules makes the import fail
        self.assertEqual(ctx.loaded, [])
        self.assertIn("certifi not installed", note)

    def test_an_unreadable_bundle_is_reported_not_raised(self):
        ctx = FakeContext()

        def refuse(cafile=None, capath=None, cadata=None):
            raise OSError("no such file")

        ctx.load_verify_locations = refuse
        with mock.patch.object(updater.ssl, "create_default_context", return_value=ctx), \
                mock.patch.dict(sys.modules, {"certifi": fake_certifi()}):
            _, note = updater.build_tls_context()
        self.assertIn("certifi bundle not loaded: no such file", note)

    def test_the_real_context_verifies_certificates_and_host_names(self):
        for certifi_module in (fake_certifi(os.path.join(HERE, "no-such-bundle.pem")), None):
            with mock.patch.dict(sys.modules, {"certifi": certifi_module}):
                ctx, _ = updater.build_tls_context()
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)

    @unittest.skipIf(importlib.util.find_spec("certifi") is None, "certifi not installed")
    def test_real_bundle_loads_where_the_system_offers_none(self):
        # SSL_CERT_FILE/SSL_CERT_DIR pointing nowhere stand for a machine whose OpenSSL finds no
        # certificates, as a packaged build's does on macOS. Windows adds its own store on top.
        missing = os.path.join(HERE, "no-such-dir", "cert.pem")
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": missing, "SSL_CERT_DIR": missing}):
            ctx, _ = updater.build_tls_context()
            self.assertGreater(ctx.cert_store_stats()["x509_ca"], 50)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)
            with mock.patch.dict(sys.modules, {"certifi": None}):
                bare, _ = updater.build_tls_context()
        if sys.platform != "win32":
            self.assertEqual(bare.cert_store_stats()["x509_ca"], 0)


class InstallContextTest(unittest.TestCase):
    def tearDown(self):
        urllib.request.install_opener(None)

    def test_urlopen_uses_the_built_context(self):
        ctx = ssl.create_default_context()
        with mock.patch.object(updater, "build_tls_context", return_value=(ctx, "TLS: note")), \
                mock.patch.dict(os.environ, {"https_proxy": "http://proxy.invalid:3128"}):
            note = updater.install_tls_context()
        self.assertEqual(note, "TLS: note")
        opener = urllib.request._opener
        self.assertIsNotNone(opener)
        https = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https), 1)
        self.assertIs(https[0]._context, ctx)
        self.assertEqual(https[0]._context.verify_mode, ssl.CERT_REQUIRED)
        # A proxy from the environment is still used, as by urllib's default opener.
        self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers))


class CheckTlsTest(unittest.TestCase):
    def run_check(self, urlopen):
        out = io.StringIO()
        with mock.patch.object(updater, "install_tls_context", return_value="TLS: note"), \
                mock.patch.object(updater.urllib.request, "urlopen", urlopen), redirect_stdout(out):
            code = updater.check_tls()
        return code, out.getvalue()

    def test_a_verified_answer_passes(self):
        code, out = self.run_check(lambda req, timeout=None: Response(b"{}"))
        self.assertEqual(code, 0)
        self.assertIn("TLS: note", out)
        self.assertIn("TLS check OK for https://api.github.com/: HTTP 200", out)

    def test_an_http_error_still_passes(self):
        # A rate limit answers 403 -- after the certificate verified.
        def refuse(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 403, "rate limited", {}, None)

        code, out = self.run_check(refuse)
        self.assertEqual(code, 0)
        self.assertIn("HTTP 403", out)

    def test_a_certificate_failure_fails(self):
        def unverified(req, timeout=None):
            raise urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))

        code, out = self.run_check(unverified)
        self.assertEqual(code, 1)
        self.assertIn("TLS check FAILED", out)
        self.assertIn("certificate verify failed", out)

    def test_main_exits_with_the_check_result(self):
        with mock.patch.object(updater, "check_tls", return_value=1), \
                mock.patch.object(updater.sys, "argv", ["updater", "--check-tls"]), \
                mock.patch.object(updater.tk, "Tk", side_effect=AssertionError("no window for --check-tls")):
            with self.assertRaises(SystemExit) as stop:
                updater.main()
        self.assertEqual(stop.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
