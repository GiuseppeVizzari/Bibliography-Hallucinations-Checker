"""
test_config.py

Unit tests for execute_with_retry — the shared 429 / 5xx retry helper.
time.sleep is mocked so the suite runs instantly.
"""
import sys
import os
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.checkers.config import execute_with_retry


def _status_response(code):
    resp = MagicMock()
    resp.status_code = code
    return resp


class TestExecuteWithRetrySuccess(unittest.TestCase):
    def test_success_first_try_no_sleep(self):
        calls = []

        def func():
            calls.append(1)
            return "ok"

        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func)
        self.assertEqual(result, "ok")
        self.assertEqual(len(calls), 1)
        mock_sleep.assert_not_called()

    def test_positional_args_and_kwargs_forwarded(self):
        def func(a, b=2):
            return (a, b)

        with patch("time.sleep"):
            result = execute_with_retry(func, 2, "x", b=3)
        self.assertEqual(result, ("x", 3))


class TestExecuteWithRetryExceptionTrigger(unittest.TestCase):
    def test_429_exception_retried_then_success(self):
        def func():
            if not func_called["done"]:
                func_called["done"] = True
                raise ValueError("HTTP 429 Too Many Requests")
            return "ok"

        func_called = {"done": False}
        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func)
        self.assertEqual(result, "ok")
        self.assertEqual(mock_sleep.call_count, 1)
        self.assertEqual(mock_sleep.call_args_list[0][0][0], 2)  # 2**0 + 1

    def test_too_many_requests_phrase_retried(self):
        def func():
            if not func_called["done"]:
                func_called["done"] = True
                raise RuntimeError("rate limited: too many requests")
            return "ok"

        func_called = {"done": False}
        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func)
        self.assertEqual(result, "ok")
        self.assertEqual(mock_sleep.call_count, 1)

    def test_non_retryable_exception_reraised_immediately(self):
        calls = []

        def func():
            calls.append(1)
            raise ValueError("boom")

        with patch("time.sleep") as mock_sleep:
            with self.assertRaises(ValueError) as ctx:
                execute_with_retry(func)
        self.assertIn("boom", str(ctx.exception))
        self.assertEqual(len(calls), 1)
        mock_sleep.assert_not_called()


class TestExecuteWithRetryStatusCodeTrigger(unittest.TestCase):
    def test_returned_503_retried_then_success(self):
        def func():
            if not func_called["done"]:
                func_called["done"] = True
                return _status_response(503)
            return _status_response(200)

        func_called = {"done": False}
        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(mock_sleep.call_count, 1)

    def test_returned_429_retried_then_success(self):
        def func():
            if not func_called["done"]:
                func_called["done"] = True
                return _status_response(429)
            return _status_response(200)

        func_called = {"done": False}
        with patch("time.sleep"):
            result = execute_with_retry(func)
        self.assertEqual(result.status_code, 200)

    def test_404_not_retried(self):
        calls = []

        def func():
            calls.append(1)
            return _status_response(404)

        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func)
        self.assertEqual(result.status_code, 404)
        self.assertEqual(len(calls), 1)
        mock_sleep.assert_not_called()

    def test_non_int_status_code_not_retried(self):
        # Guard: a non-int status_code (e.g. an unconfigured mock) must not
        # raise TypeError in the `>= 500` comparison.
        calls = []

        def func():
            calls.append(1)
            resp = MagicMock()
            resp.status_code = MagicMock()
            return resp

        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func)
        self.assertEqual(len(calls), 1)
        mock_sleep.assert_not_called()
        self.assertIsInstance(result, MagicMock)


class TestExecuteWithRetryExhaustion(unittest.TestCase):
    def test_budget_exhausted_returns_final_call(self):
        calls = []

        def func():
            calls.append(1)
            return _status_response(503)

        with patch("time.sleep") as mock_sleep:
            result = execute_with_retry(func, 2)
        self.assertEqual(result.status_code, 503)
        self.assertEqual(len(calls), 3)  # 2 retried attempts + 1 final
        # Exponential backoff waits: 2**0+1, 2**1+1
        self.assertEqual([c[0][0] for c in mock_sleep.call_args_list], [2, 3])


if __name__ == "__main__":
    unittest.main()
