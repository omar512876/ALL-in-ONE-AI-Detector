import json
import os
import socket
import unittest
from collections import defaultdict, deque
from unittest.mock import patch

import api_detectors
from api_detectors import (
    ApiDetector,
    DetectorConfigurationError,
    DetectorRequestError,
    _forbidden_ip,
    _resolve_address,
    allow_teacher_call,
    decrypt_secret,
    encrypt_secret,
    parse_detector_url,
    score_from_response,
)


FERNET_KEY = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="


def detector_row(**overrides):
    row = {
        "name": "Private test detector",
        "description": "Test description",
        "url": "https://detector.example/score",
        "auth_type": "bearer",
        "auth_header_name": None,
        "secret_encrypted": encrypt_secret("hidden-token"),
        "request_format": "json",
        "text_field": "text",
        "extra_body": {"model": "sample"},
        "score_path": "result.ai_probability",
        "score_scale": "0-1",
        "invert": False,
        "max_chars": 10,
        "timeout_s": 2,
    }
    row.update(overrides)
    return row


class EncryptionTests(unittest.TestCase):
    def test_round_trip_and_wrong_key(self):
        with patch.dict(os.environ, {"DETECTOR_SECRET_KEY": FERNET_KEY}):
            token = encrypt_secret("hidden-token")
            self.assertNotEqual(token, "hidden-token")
            self.assertEqual(decrypt_secret(token), "hidden-token")
            with patch.dict(os.environ, {"DETECTOR_SECRET_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDE="}):
                with self.assertRaisesRegex(DetectorConfigurationError, "re-enter the key"):
                    decrypt_secret(token)

    def test_missing_and_invalid_keys_are_clear(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(DetectorConfigurationError, "DETECTOR_SECRET_KEY"):
                api_detectors.validate_secret_key()
        with patch.dict(os.environ, {"DETECTOR_SECRET_KEY": "not-a-fernet-key"}):
            with self.assertRaisesRegex(DetectorConfigurationError, "valid Fernet key"):
                api_detectors.validate_secret_key()


class ScoreMappingTests(unittest.TestCase):
    def test_dotted_and_index_paths(self):
        payload = {"result": {"ai_probability": 0.73}, "scores": [{"ai": 82}]}
        self.assertEqual(score_from_response(payload, "result.ai_probability"), 73.0)
        self.assertEqual(score_from_response(payload, "scores[0].ai", "0-100"), 82.0)

    def test_scale_inversion_and_bounds(self):
        self.assertEqual(score_from_response({"s": 0.2}, "s"), 20.0)
        self.assertEqual(score_from_response({"s": 20}, "s", "0-100", invert=True), 80.0)
        for value in (float("nan"), float("inf"), -0.1, 1.1, 101, 10**400):
            with self.subTest(value=value), self.assertRaises(DetectorRequestError):
                score_from_response({"s": value}, "s")
        for value in ("0.8", True, None):
            with self.subTest(value=value), self.assertRaises(DetectorRequestError):
                score_from_response({"s": value}, "s")

    def test_malformed_and_missing_paths_do_not_execute_code(self):
        for path in ("", "result..score", "scores[0].__class__", "result[abc]"):
            with self.subTest(path=path), self.assertRaisesRegex(DetectorRequestError, "score not found"):
                score_from_response({"result": {"score": 1}}, path)


class SSRFTests(unittest.TestCase):
    def test_local_and_private_ip_ranges_are_rejected(self):
        for address in ("127.0.0.1", "10.1.2.3", "192.168.1.2", "169.254.169.254",
                        "::1", "::ffff:10.1.2.3"):
            with self.subTest(address=address):
                self.assertTrue(_forbidden_ip(address))
        for url in (
            "https://127.0.0.1", "https://10.1.2.3", "https://192.168.1.2",
            "https://169.254.169.254", "https://[::1]", "https://[::ffff:10.1.2.3]",
        ):
            with self.subTest(url=url), self.assertRaises(DetectorConfigurationError):
                parse_detector_url(url)

    def test_http_localhost_requires_the_development_flag(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(DetectorConfigurationError, "HTTPS"):
                parse_detector_url("http://localhost:5000")
        with patch.dict(os.environ, {"ALLOW_INSECURE_DETECTOR_URLS": "1"}):
            parsed, host, port, local = parse_detector_url("http://localhost:5000")
            self.assertEqual((parsed.scheme, host, port, local), ("http", "localhost", 5000, True))

    def test_credentials_and_nonstandard_public_ports_are_rejected(self):
        with self.assertRaisesRegex(DetectorConfigurationError, "credentials"):
            parse_detector_url("https://user:password@detector.example")
        with self.assertRaisesRegex(DetectorConfigurationError, "port 443"):
            parse_detector_url("https://detector.example:8443")

    def test_valid_idna_host_is_normalized_and_invalid_unicode_is_rejected(self):
        _parsed, host, _port, _local = parse_detector_url("https://bücher.example")
        self.assertEqual(host, "xn--bcher-kva.example")
        with self.assertRaisesRegex(DetectorConfigurationError, "valid IDNA"):
            parse_detector_url("https://💩.example")

    def test_dns_resolution_rejects_private_results_and_allows_only_dev_localhost(self):
        private_result = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", 443))]
        with patch.object(api_detectors.socket, "getaddrinfo", return_value=private_result):
            with self.assertRaisesRegex(DetectorConfigurationError, "disallowed address"):
                _resolve_address("detector.example", 443, False)
        loopback_result = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        with patch.object(api_detectors.socket, "getaddrinfo", return_value=loopback_result):
            self.assertEqual(_resolve_address("localhost", 80, True), "127.0.0.1")

    def test_supabase_and_database_hosts_are_blocked(self):
        with patch.dict(os.environ, {
            "SUPABASE_URL": "https://project.supabase.co",
            "DATABASE_URL": "postgresql://user:pass@db.example:5432/app",
        }):
            for url in ("https://project.supabase.co", "https://db.example"):
                with self.subTest(url=url), self.assertRaises(DetectorConfigurationError):
                    parse_detector_url(url)


class MockResponse:
    def __init__(self, status=200, chunks=()):
        self.status = status
        self.chunks = iter(chunks)

    def read(self, _size):
        return next(self.chunks, b"")


class MockConnection:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.headers = []
        self.request_target = None
        self.closed = False

    def putrequest(self, method, target, **_kwargs):
        self.request_target = (method, target)

    def putheader(self, name, value):
        self.headers.append((name, value))

    def endheaders(self, body):
        self.body = body

    def getresponse(self):
        if self.error:
            raise self.error
        return self.response

    def close(self):
        self.closed = True


class MockTLSContext:
    def __init__(self, wrapped_socket):
        self.wrapped_socket = wrapped_socket

    def wrap_socket(self, _raw_socket, server_hostname):
        self.server_hostname = server_hostname
        return self.wrapped_socket


class HttpClientTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"DETECTOR_SECRET_KEY": FERNET_KEY}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def request_with(self, response=None, error=None):
        connection = MockConnection(response=response, error=error)
        with (
            patch.object(api_detectors, "_resolve_address", return_value="203.0.113.8"),
            patch.object(api_detectors, "_PinnedHTTPSConnection", return_value=connection),
        ):
            result = ApiDetector(detector_row()).safe_analyze("abcdefghijkl")
        return result, connection

    def test_sends_structured_json_to_pinned_host_and_truncates(self):
        response = MockResponse(chunks=[b'{"result":{"ai_probability":0.8}}'])
        result, connection = self.request_with(response=response)
        self.assertEqual(result["score"], 80.0)
        self.assertTrue(result["truncated"])
        self.assertEqual(connection.request_target, ("POST", "/score"))
        body = json.loads(connection.body)
        self.assertEqual(body, {"model": "sample", "text": "abcdefghij"})
        self.assertIn(("Authorization", "Bearer hidden-token"), connection.headers)
        self.assertTrue(connection.closed)

    def test_form_encoding_and_fixed_host_header(self):
        row = detector_row(
            auth_type="none",
            secret_encrypted=None,
            request_format="form",
            extra_body={"model": "v1"},
            score_path="score",
        )
        response = MockResponse(chunks=[b'{"score":0.5}'])
        conn = MockConnection(response=response)
        with (
            patch.object(api_detectors, "_resolve_address", return_value="203.0.113.8"),
            patch.object(api_detectors, "_PinnedHTTPSConnection", return_value=conn),
        ):
            result = ApiDetector(row).safe_analyze("hello")
        self.assertEqual(result["score"], 50.0)
        self.assertIn(b"text=hello", conn.body)
        self.assertIn(("Host", "detector.example"), conn.headers)

    def test_status_errors_timeout_invalid_json_and_oversized_body_are_safe(self):
        for response, error, expected in (
            (MockResponse(status=401), None, "HTTP 401"),
            (None, socket.timeout(), "timed out"),
            (MockResponse(chunks=[b"not-json"]), None, "unexpected response format"),
            (MockResponse(chunks=[b"x" * (api_detectors.MAX_RESPONSE_BYTES + 1)]), None,
             "unexpected response format"),
        ):
            with self.subTest(expected=expected):
                result, _ = self.request_with(response=response, error=error)
                self.assertEqual(result["error"], expected)
                self.assertNotIn("hidden-token", result["error"])

    def test_redirect_is_not_followed(self):
        response = MockResponse(status=302)
        response.headers = {"Location": "http://127.0.0.1/admin"}
        result, connection = self.request_with(response=response)
        self.assertEqual(result["error"], "HTTP 302")
        self.assertEqual(connection.request_target[1], "/score")

    def test_https_connection_uses_validated_ip_but_keeps_hostname_for_sni(self):
        raw_socket = object()
        tls_socket = object()
        connection = api_detectors._PinnedHTTPSConnection(
            "detector.example", 443, "8.8.8.8", 5
        )
        connection._context = MockTLSContext(tls_socket)
        with patch.object(api_detectors.socket, "create_connection", return_value=raw_socket) as connect:
            connection.connect()
        connect.assert_called_once_with(("8.8.8.8", 443), 5, None)
        self.assertEqual(connection._context.server_hostname, "detector.example")
        self.assertIs(connection.sock, tls_socket)

    def test_score_path_errors_do_not_expose_response(self):
        result, _ = self.request_with(response=MockResponse(chunks=[b'{"other":"private"}']))
        self.assertEqual(result["error"], "score not found")

    def test_bad_rotated_key_is_reported_without_crashing(self):
        row = detector_row(secret_encrypted=encrypt_secret("hidden-token"))
        with patch.dict(os.environ, {"DETECTOR_SECRET_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDE="}):
            result = ApiDetector(row).safe_analyze("text")
        self.assertEqual(result["error"], "re-enter the key")

    def test_rate_limit_is_per_teacher(self):
        with patch.object(api_detectors, "_rate_calls", defaultdict(deque)):
            for _ in range(api_detectors.RATE_LIMIT_CALLS):
                self.assertTrue(allow_teacher_call(41, now=10))
            self.assertFalse(allow_teacher_call(41, now=10))
            self.assertTrue(allow_teacher_call(42, now=10))


if __name__ == "__main__":
    unittest.main()
