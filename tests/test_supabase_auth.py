import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from supabase_auth import SupabaseAuthError, auth_request


class SupabaseAuthTests(unittest.TestCase):
    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_auth_request_sends_public_key_and_parses_json(self, urlopen):
        response = unittest.mock.Mock()
        response.__enter__ = unittest.mock.Mock(return_value=response)
        response.__exit__ = unittest.mock.Mock(return_value=False)
        response.read.return_value = b'{"user": {"id": "test-id"}}'
        urlopen.return_value = response

        result = auth_request("signup", {"email": "teacher@example.com"})

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.supabase.co/auth/v1/signup")
        self.assertEqual(request.get_header("Apikey"), "public-test-key")
        self.assertEqual(json.loads(request.data), {"email": "teacher@example.com"})
        self.assertEqual(result, {"user": {"id": "test-id"}})

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_signup_sets_configured_email_confirmation_redirect(self, urlopen):
        response = unittest.mock.Mock()
        response.__enter__ = unittest.mock.Mock(return_value=response)
        response.__exit__ = unittest.mock.Mock(return_value=False)
        response.read.return_value = b'{"user": {"id": "test-id"}}'
        urlopen.return_value = response
        redirect_url = "https://app.example.com/login?confirmed=yes"

        auth_request("signup", {"email": "teacher@example.com"}, redirect_to=redirect_url)

        request = urlopen.call_args.args[0]
        self.assertEqual(
            parse_qs(urlsplit(request.full_url).query),
            {"redirect_to": [redirect_url]},
        )

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    def test_signup_rejects_non_https_redirect_urls(self):
        with self.assertRaises(SupabaseAuthError) as raised:
            auth_request("signup", {}, redirect_to="http://attacker.example")

        self.assertEqual(raised.exception.code, "invalid_configuration")

    @patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co"}, clear=False)
    def test_auth_request_requires_public_configuration(self):
        with patch.dict(os.environ, {"SUPABASE_ANON_KEY": ""}):
            with self.assertRaises(SupabaseAuthError) as raised:
                auth_request("signup", {})
        self.assertEqual(raised.exception.code, "not_configured")

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_auth_http_error_exposes_only_error_code(self, urlopen):
        urlopen.side_effect = HTTPError(
            "https://example.supabase.co/auth/v1/token",
            400,
            "Bad Request",
            None,
            io.BytesIO(b'{"code":"invalid_credentials","message":"not shown"}'),
        )

        with self.assertRaises(SupabaseAuthError) as raised:
            auth_request("token?grant_type=password", {"password": "do-not-log"})

        self.assertEqual(raised.exception.code, "invalid_credentials")
        self.assertNotIn("do-not-log", str(raised.exception))

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_auth_http_error_maps_message_only_email_confirmation(self, urlopen):
        urlopen.side_effect = HTTPError(
            "https://example.supabase.co/auth/v1/token",
            400,
            "Bad Request",
            None,
            io.BytesIO(b'{"msg":"Email not confirmed"}'),
        )

        with self.assertRaises(SupabaseAuthError) as raised:
            auth_request("token?grant_type=password", {"email": "teacher@example.com"})

        self.assertEqual(raised.exception.code, "email_not_confirmed")
        self.assertEqual(raised.exception.status, 400)

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_auth_http_error_maps_message_only_invalid_credentials(self, urlopen):
        urlopen.side_effect = HTTPError(
            "https://example.supabase.co/auth/v1/token",
            400,
            "Bad Request",
            None,
            io.BytesIO(b'{"message":"Invalid login credentials"}'),
        )

        with self.assertRaises(SupabaseAuthError) as raised:
            auth_request("token?grant_type=password", {"email": "teacher@example.com"})

        self.assertEqual(raised.exception.code, "invalid_credentials")


if __name__ == "__main__":
    unittest.main()
