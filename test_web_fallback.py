"""
test_web_fallback.py

Unit tests for the web-fallback backend:
- _verify_page (page-title / h1 verification with safe_get)
- lookup_by_title honest-similarity behaviour (found results report the
  actually-verified page text, not the search-engine title).

All network and search access is mocked; no live requests occur.
"""
import sys
import os
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import requests
from app.checkers.backends import web_fallback
from app.checkers.backends.web_fallback import _verify_page
from app.checkers.normalizer import calculate_similarity


TARGET = "Deep Learning for Stance Detection"


def _resp(status_code, text):
    return types.SimpleNamespace(status_code=status_code, headers={}, text=text)


class TestVerifyPage(unittest.TestCase):
    def test_strong_title_match_returns_page_title(self):
        text = f"<html><head><title>{TARGET}</title></head><body>x</body></html>"
        with patch.object(web_fallback, "safe_get", return_value=_resp(200, text)) as mock_get:
            out = _verify_page("https://example.com/paper", TARGET)
        self.assertEqual(out, TARGET)
        mock_get.assert_called_once()

    def test_h1_match_used_when_title_tag_is_weak(self):
        text = (
            "<html><head><title>Conference Home</title></head>"
            f"<body><h1>{TARGET}</h1></body></html>"
        )
        with patch.object(web_fallback, "safe_get", return_value=_resp(200, text)):
            out = _verify_page("https://example.com/paper", TARGET)
        self.assertEqual(out, TARGET)

    def test_weak_matches_return_none(self):
        text = (
            "<html><head><title>Completely Unrelated Topic About Elephants</title></head>"
            "<body><h1>Elephants in the Wild</h1></body></html>"
        )
        with patch.object(web_fallback, "safe_get", return_value=_resp(200, text)):
            out = _verify_page("https://example.com/paper", TARGET)
        self.assertIsNone(out)

    def test_non_200_returns_none(self):
        text = f"<html><head><title>{TARGET}</title></head></html>"
        with patch.object(web_fallback, "safe_get", return_value=_resp(404, text)):
            out = _verify_page("https://example.com/paper", TARGET)
        self.assertIsNone(out)

    def test_fetch_exception_returns_none(self):
        with patch.object(web_fallback, "safe_get",
                          side_effect=requests.exceptions.ConnectionError("boom")):
            out = _verify_page("https://example.com/paper", TARGET)
        self.assertIsNone(out)

    def test_nested_title_markup_does_not_crash(self):
        # <title> containing child tags yields soup.title.string is None;
        # the helper must swallow the error and return None.
        text = "<html><head><title>My Page <span>-</span></title></head></html>"
        with patch.object(web_fallback, "safe_get", return_value=_resp(200, text)):
            out = _verify_page("https://example.com/paper", TARGET)
        self.assertIsNone(out)


class _FakeDDGS:
    """Minimal stand-in for ddgs.DDGS usable in a ``with`` block."""

    def __init__(self, results):
        self._results = results

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def text(self, query, max_results=None):
        yield from self._results


class TestLookupByTitleHonestSimilarity(unittest.TestCase):
    SEARCH_TITLE = "Deep Learning for Stance Detection - Venue Proceedings 2024"

    def _search_results(self):
        return [
            {
                "href": "https://papers.example.org/dl-stance",
                "title": self.SEARCH_TITLE,
                "body": "excerpt",
            }
        ]

    def test_found_reports_verified_text_not_search_title(self):
        verified = "Deep Learning for Stance Detection: A Survey"
        with patch.object(web_fallback, "DDGS", lambda: _FakeDDGS(self._search_results())), \
             patch.object(web_fallback, "_verify_page", return_value=verified) as mock_verify:
            result = web_fallback.WebFallbackBackend().lookup_by_title(TARGET)
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["title"], verified)
        self.assertNotEqual(result["title"], self.SEARCH_TITLE)
        self.assertEqual(result["similarity"], calculate_similarity(TARGET, verified))
        mock_verify.assert_called_once()

    def test_verification_failure_downgrades_to_candidate(self):
        with patch.object(web_fallback, "DDGS", lambda: _FakeDDGS(self._search_results())), \
             patch.object(web_fallback, "_verify_page", return_value=None):
            result = web_fallback.WebFallbackBackend().lookup_by_title(TARGET)
        self.assertEqual(result["status"], "candidate")
        self.assertEqual(result["title"], self.SEARCH_TITLE)
        self.assertGreaterEqual(result["similarity"], 0.8)


if __name__ == "__main__":
    unittest.main()
