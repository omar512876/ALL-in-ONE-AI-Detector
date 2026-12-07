import os
import re
import unittest
from unittest.mock import patch

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity
from werkzeug.exceptions import NotFound


with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "security-test-secret-key-at-least-32-bytes"}, clear=False),
    patch.dict(os.environ, {"DETECTOR_SECRET_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="}, clear=False),
):
    import app as project_app


class SecurityControlTests(unittest.TestCase):
    def test_application_disables_debug_and_uses_a_strong_secret(self):
        self.assertFalse(project_app.app.config["DEBUG"])
        self.assertGreaterEqual(len(project_app.app.secret_key.encode("utf-8")), 32)

    def test_teacher_profile_is_looked_up_by_supabase_uuid(self):
        user = {
            "id": "de305d54-75b4-431b-adb2-eb6b9e546014",
            "email": "teacher@example.com",
            "user_metadata": {"name": "Teacher"},
        }
        with patch.object(project_app, "query", return_value=[{"id": 12}]) as query:
            teacher_id = project_app.get_or_create_teacher_id(user)

        self.assertEqual(teacher_id, 12)
        sql, params = query.call_args.args
        self.assertIn("supabase_user_id", sql)
        self.assertNotIn("ON CONFLICT (email)", sql)
        self.assertEqual(params[0], user["id"])

    def test_teacher_profile_is_not_created_without_a_supabase_uuid(self):
        with patch.object(project_app, "query") as query:
            self.assertIsNone(
                project_app.get_or_create_teacher_id({"email": "teacher@example.com"})
            )
        query.assert_not_called()

    def test_unconfirmed_supabase_login_does_not_create_a_session(self):
        client = project_app.app.test_client()
        login_html = client.get("/login").get_data(as_text=True)
        csrf_token = re.search(
            r'type="hidden" name="csrf_token" value="([^"]+)"',
            login_html,
        ).group(1)
        with (
            patch.object(
                project_app,
                "auth_request",
                return_value={
                    "access_token": "token",
                    "user": {
                        "id": "de305d54-75b4-431b-adb2-eb6b9e546014",
                        "email": "teacher@example.com",
                    },
                },
            ),
            patch.object(project_app, "query") as query,
        ):
            response = client.post(
                "/login",
                data={
                    "email": "teacher@example.com",
                    "password": "password",
                    "csrf_token": csrf_token,
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "confirm your email address",
            response.get_data(as_text=True).lower(),
        )
        self.assertNotIn("Something went wrong", response.get_data(as_text=True))
        query.assert_not_called()
        with client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_login_post_requires_csrf_token(self):
        with patch.object(project_app, "auth_request") as auth_request:
            response = project_app.app.test_client().post(
                "/login",
                data={"email": "teacher@example.com", "password": "password"},
            )

        self.assertEqual(response.status_code, 400)
        auth_request.assert_not_called()

    def test_profile_page_requires_login(self):
        response = project_app.app.test_client().get("/profile")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")

    def test_registration_passes_configured_email_confirmation_redirect(self):
        client = project_app.app.test_client()
        register_html = client.get("/register").get_data(as_text=True)
        csrf_token = re.search(
            r'type="hidden" name="csrf_token" value="([^"]+)"',
            register_html,
        ).group(1)
        redirect_url = "https://app.example.com/login"

        with (
            patch.dict(os.environ, {"SUPABASE_AUTH_REDIRECT_URL": redirect_url}),
            patch.object(project_app, "auth_request", return_value={"user": {}}) as auth_request,
        ):
            response = client.post(
                "/register",
                data={
                    "username": "Teacher",
                    "email": "teacher@example.com",
                    "password": "valid-password",
                    "confirmation": "valid-password",
                    "csrf_token": csrf_token,
                },
            )

        self.assertEqual(response.status_code, 302)
        auth_request.assert_called_once_with(
            "signup",
            {
                "email": "teacher@example.com",
                "password": "valid-password",
                "data": {"name": "Teacher"},
            },
            redirect_to=redirect_url,
        )

    def test_registration_requires_email_confirmation_redirect_configuration(self):
        client = project_app.app.test_client()
        register_html = client.get("/register").get_data(as_text=True)
        csrf_token = re.search(
            r'type="hidden" name="csrf_token" value="([^"]+)"',
            register_html,
        ).group(1)

        with (
            patch.dict(os.environ, {"SUPABASE_AUTH_REDIRECT_URL": ""}),
            patch.object(project_app, "auth_request") as auth_request,
        ):
            response = client.post(
                "/register",
                data={
                    "username": "Teacher",
                    "email": "teacher@example.com",
                    "password": "valid-password",
                    "confirmation": "valid-password",
                    "csrf_token": csrf_token,
                },
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("SUPABASE_AUTH_REDIRECT_URL", response.get_data(as_text=True))
        auth_request.assert_not_called()

    def test_classroom_helper_scopes_lookup_to_signed_in_teacher(self):
        with project_app.app.test_request_context("/classrooms/9/students/add"):
            project_app.session["user_id"] = 4
            with patch.object(project_app, "query", return_value=[]) as query:
                with self.assertRaises(NotFound):
                    project_app.get_owned_classroom_or_404(9)

        self.assertEqual(query.call_args.args[1], (9, 4))


if __name__ == "__main__":
    unittest.main()
