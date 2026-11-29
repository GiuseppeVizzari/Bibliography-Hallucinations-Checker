"""
test_security.py

Unit tests for the SSRF guard (validate_url_for_fetch) and safe_get.
All network access (DNS + HTTP) is mocked; no live requests occur.
"""
import socket
import sys
import os
import types
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import requests
from app.checkers.backends import security
from app.checkers.backends.security import validate_url_for_fetch, safe_get


def _make_response(status_code, location=None, text=""):
    headers = {}
    if location is not None:
        headers["Location"] = location
    return types.SimpleNamespace(status_code=status_code, headers=headers, text=text)


class TestValidateUrlForFetchScheme(unittest.TestCase):
    def test_file_scheme_rejected(self):
        with self.assertRaises(ValueError):
            validate_url_for_fetch("file:///etc/passwd")

    def test_javascript_scheme_rejected(self):
        with self.assertRaises(ValueError):
            validate_url_for_fetch("javascript:alert(1)")

    def test_missing_hostname_rejected(self):
        with self.assertRaises(ValueError):
            validate_url_for_fetch("http://")


class TestValidateUrlForFetchBareIPs(unittest.TestCase):
    def test_loopback_ipv4_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            validate_url_for_fetch("http://127.0.0.1/admin")
        self.assertIn("bare IP", str(ctx.exception))

    def test_private_ipv4_rejected(self):
        with self.assertRaises(ValueError):
            validate_url_for_fetch("http://192.168.1.1/")

    def test_aws_metadata_rejected(self):
        with self.assertRaises(ValueError):
            validate_url_for_fetch("http://169.254.169.254/latest/meta-data/")

    def test_public_ipv4_also_rejected(self):
        # Policy: only DNS hostnames are allowed, even for public IPs.
        with self.assertRaises(ValueError):
            validate_url_for_fetch("http://93.184.216.34/")

    def test_ipv6_loopback_rejected(self):
        with self.assertRaises(ValueError):
            validate_url_for_fetch("http://[::1]/")


class TestValidateUrlForFetchDNS(unittest.TestCase):
    def setUp(self):
        security._resolve_and_check.cache_clear()

    def tearDown(self):
        security._resolve_and_check.cache_clear()

    def test_hostname_resolving_to_blocked_ip_rejected(self):
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 80))]
        with patch.object(security.socket, "getaddrinfo", return_value=infos):
            with self.assertRaises(ValueError) as ctx:
                validate_url_for_fetch("https://evil-resolved.example.test/")
        self.assertIn("resolved to blocked", str(ctx.exception))

    def test_hostname_resolving_to_public_ip_allowed(self):
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]
        with patch.object(security.socket, "getaddrinfo", return_value=infos):
            validate_url_for_fetch("https://public-host.example.test/")  # must not raise

    def test_dns_failure_does_not_raise(self):
        # DNS failure is deferred to the HTTP layer (will surface as a transport error).
        with patch.object(security.socket, "getaddrinfo", side_effect=socket.gaierror("no dns")):
            validate_url_for_fetch("https://no-such-host.example.test/")  # must not raise

    def test_mixed_resolution_with_one_blocked_ip_rejected(self):
        infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        ]
        with patch.object(security.socket, "getaddrinfo", return_value=infos):
            with self.assertRaises(ValueError):
                validate_url_for_fetch("https://dual-a.example.test/")


class TestSafeGet(unittest.TestCase):
    def test_non_redirect_returned_as_is_without_auto_redirects(self):
        resp = _make_response(200, text="<html></html>")
        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get", return_value=resp) as mock_get:
            out = safe_get("https://example.com/page")
        self.assertIs(out, resp)
        args, kwargs = mock_get.call_args
        self.assertEqual(args[0], "https://example.com/page")
        self.assertFalse(kwargs["allow_redirects"])

    def test_does_not_call_raise_for_status(self):
        resp = MagicMock()
        resp.status_code = 200
        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get", return_value=resp):
            out = safe_get("https://example.com/page")
        self.assertIs(out, resp)
        resp.raise_for_status.assert_not_called()

    def test_follows_redirect_revalidating_hop(self):
        first = _make_response(302, location="/new-path")
        second = _make_response(200, text="ok")
        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get", side_effect=[first, second]) as mock_get:
            out = safe_get("https://example.com/old")
        self.assertIs(out, second)
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(mock_get.call_args_list[1][0][0], "https://example.com/new-path")

    def test_redirect_to_bare_internal_ip_never_fetched(self):
        first = _make_response(302, location="http://127.0.0.1/internal")
        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get", return_value=first) as mock_get:
            with self.assertRaises(ValueError):
                safe_get("https://example.com/ok")
        self.assertEqual(mock_get.call_count, 1)  # the internal URL must never be fetched

    def test_redirect_to_dns_blocked_host_never_fetched(self):
        def fake_resolve(host):
            if host == "internal.example.test":
                raise ValueError(
                    "SSRF protection: hostname 'internal.example.test' resolved to "
                    "blocked address 10.0.0.1 (family 2)"
                )

        first = _make_response(302, location="http://internal.example.test/admin")
        with patch.object(security, "_resolve_and_check", side_effect=fake_resolve), \
             patch.object(security.requests, "get", return_value=first) as mock_get:
            with self.assertRaises(ValueError):
                safe_get("https://example.com/ok")
        self.assertEqual(mock_get.call_count, 1)

    def test_redirect_without_location_returned_as_is(self):
        first = _make_response(301)
        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get", return_value=first) as mock_get:
            out = safe_get("https://example.com/x")
        self.assertIs(out, first)
        self.assertEqual(mock_get.call_count, 1)

    def test_redirect_loop_exhausts_budget_and_returns_last(self):
        def always_redirect(url, **kwargs):
            return _make_response(302, location="/x")

        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get", side_effect=always_redirect) as mock_get:
            out = safe_get("https://example.com/")
        self.assertEqual(out.status_code, 302)
        self.assertEqual(mock_get.call_count, 3)  # origin + _MAX_REDIRECTS hops

    def test_transport_error_propagates(self):
        with patch.object(security, "_resolve_and_check", return_value=None), \
             patch.object(security.requests, "get",
                          side_effect=requests.exceptions.ConnectionError("boom")):
            with self.assertRaises(requests.exceptions.ConnectionError):
                safe_get("https://example.com/")


if __name__ == "__main__":
    unittest.main()
