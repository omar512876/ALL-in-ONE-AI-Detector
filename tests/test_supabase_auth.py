import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from supabase_auth import (
    SupabaseAuthError,
    auth_request,
    delete_auth_user,
    update_auth_user,
)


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
        redirect_url = "https://app.example.com/login"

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
    @patch("supabase_auth.urlopen")
    def test_recovery_request_uses_public_auth_endpoint(self, urlopen):
        response = unittest.mock.Mock()
        response.__enter__ = unittest.mock.Mock(return_value=response)
        response.__exit__ = unittest.mock.Mock(return_value=False)
        response.read.return_value = b'{"message_id":"test-id"}'
        urlopen.return_value = response

        result = auth_request("recover", {"email": "teacher@example.com"})

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.supabase.co/auth/v1/recover")
        self.assertEqual(json.loads(request.data), {"email": "teacher@example.com"})
        self.assertEqual(result, {"message_id": "test-id"})

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_recovery_request_targets_the_password_reset_callback(self, urlopen):
        response = unittest.mock.Mock()
        response.__enter__ = unittest.mock.Mock(return_value=response)
        response.__exit__ = unittest.mock.Mock(return_value=False)
        response.read.return_value = b"{}"
        urlopen.return_value = response

        auth_request(
            "recover",
            {"email": "teacher@example.com"},
            redirect_to="https://app.example.com/password-reset",
        )

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://example.supabase.co/auth/v1/recover"
            "?redirect_to=https%3A%2F%2Fapp.example.com%2Fpassword-reset",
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

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_ANON_KEY": "public-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_update_auth_user_uses_verified_access_token(self, urlopen):
        response = unittest.mock.Mock()
        response.__enter__ = unittest.mock.Mock(return_value=response)
        response.__exit__ = unittest.mock.Mock(return_value=False)
        response.read.return_value = b'{"user":{"id":"test-id"}}'
        urlopen.return_value = response

        update_auth_user("temporary-user-token", {"password": "new-password"})

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.supabase.co/auth/v1/user")
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.get_header("Apikey"), "public-test-key")
        self.assertEqual(
            request.get_header("Authorization"),
            "Bearer temporary-user-token",
        )
        self.assertEqual(json.loads(request.data), {"password": "new-password"})

    @patch.dict(
        os.environ,
        {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "server-only-test-key",
        },
    )
    @patch("supabase_auth.urlopen")
    def test_delete_auth_user_uses_server_admin_endpoint(self, urlopen):
        response = unittest.mock.Mock()
        response.__enter__ = unittest.mock.Mock(return_value=response)
        response.__exit__ = unittest.mock.Mock(return_value=False)
        response.read.return_value = b""
        urlopen.return_value = response
        user_id = "de305d54-75b4-431b-adb2-eb6b9e546014"

        self.assertEqual(delete_auth_user(user_id), {})

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            f"https://example.supabase.co/auth/v1/admin/users/{user_id}",
        )
        self.assertEqual(request.get_method(), "DELETE")
        self.assertEqual(request.get_header("Apikey"), "server-only-test-key")
        self.assertEqual(
            request.get_header("Authorization"),
            "Bearer server-only-test-key",
        )
        self.assertIsNone(request.data)

    @patch("supabase_auth.urlopen")
    def test_delete_auth_user_requires_server_key(self, urlopen):
        with patch.dict(
            os.environ,
            {"SUPABASE_URL": "https://example.supabase.co"},
            clear=True,
        ):
            with self.assertRaises(SupabaseAuthError) as raised:
                delete_auth_user("de305d54-75b4-431b-adb2-eb6b9e546014")

        self.assertEqual(raised.exception.code, "service_key_not_configured")
        urlopen.assert_not_called()

    @patch("supabase_auth.urlopen")
    def test_delete_auth_user_rejects_non_uuid(self, urlopen):
        with self.assertRaises(ValueError):
            delete_auth_user("not-a-user-id")
        urlopen.assert_not_called()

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
