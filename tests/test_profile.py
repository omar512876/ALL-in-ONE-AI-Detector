import os
import re
import unittest
from unittest.mock import patch

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity
from supabase_auth import SupabaseAuthError


with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "profile-test-secret-key-at-least-32-bytes"}, clear=False),
):
    import app as project_app

project_app.app.config["APP_BASE_URL"] = "https://example.test"


class ProfileRouteTests(unittest.TestCase):
    teacher = {
        "name": "Test Teacher",
        "email": "teacher@example.com",
        "supabase_user_id": "de305d54-75b4-431b-adb2-eb6b9e546014",
    }

    def setUp(self):
        self.client = project_app.app.test_client()
        with self.client.session_transaction() as session:
            session["user_id"] = 17

    def csrf_token(self):
        with patch.object(project_app, "query", return_value=[self.teacher]):
            response = self.client.get("/profile")
        match = re.search(
            r'type="hidden" name="csrf_token" value="([^"]+)"',
            response.get_data(as_text=True),
        )
        return match.group(1)

    def test_profile_requires_login(self):
        response = project_app.app.test_client().get("/profile")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login")

    def test_account_actions_require_csrf_tokens(self):
        with (
            patch.object(project_app, "auth_request") as auth_request,
            patch.object(project_app, "delete_auth_user") as delete_auth_user,
        ):
            reset_response = self.client.post("/profile/password-reset")
            delete_response = self.client.post(
                "/profile/delete",
                data={"confirm_delete": "yes"},
            )

        self.assertEqual(reset_response.status_code, 400)
        self.assertEqual(delete_response.status_code, 400)
        auth_request.assert_not_called()
        delete_auth_user.assert_not_called()

    def test_password_reset_uses_signed_in_teachers_email(self):
        token = self.csrf_token()
        with (
            patch.object(project_app, "query", return_value=[self.teacher]),
            patch.object(project_app, "auth_request", return_value={}) as auth_request,
        ):
            response = self.client.post(
                "/profile/password-reset",
                data={"csrf_token": token},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/profile")
        auth_request.assert_called_once_with(
            "recover",
            {"email": "teacher@example.com"},
            redirect_to="https://example.test/password-reset",
        )

    def test_password_reset_callback_updates_password_with_verified_token(self):
        response = self.client.get(
            "/password-reset?token_hash=one-time-token&type=recovery"
        )
        html = response.get_data(as_text=True)
        token = re.search(
            r'type="hidden" name="csrf_token" value="([^"]+)"',
            html,
        ).group(1)

        with (
            patch.object(
                project_app,
                "auth_request",
                return_value={"access_token": "temporary-access-token"},
            ) as auth_request,
            patch.object(project_app, "update_auth_user", return_value={}) as update_user,
        ):
            response = self.client.post(
                "/password-reset",
                data={
                    "csrf_token": token,
                    "token_hash": "one-time-token",
                    "password": "new-strong-password",
                    "confirmation": "new-strong-password",
                },
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login?password_reset=complete")
        auth_request.assert_called_once_with(
            "verify",
            {"token_hash": "one-time-token", "type": "recovery"},
        )
        update_user.assert_called_once_with(
            "temporary-access-token",
            {"password": "new-strong-password"},
        )
        login_page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("Your password has been updated.", login_page)
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_password_reset_callback_rejects_mismatched_passwords(self):
        response = self.client.get(
            "/password-reset?token_hash=one-time-token&type=recovery"
        )
        token = re.search(
            r'type="hidden" name="csrf_token" value="([^"]+)"',
            response.get_data(as_text=True),
        ).group(1)

        with patch.object(project_app, "auth_request") as auth_request:
            response = self.client.post(
                "/password-reset",
                data={
                    "csrf_token": token,
                    "token_hash": "one-time-token",
                    "password": "new-password",
                    "confirmation": "different-password",
                },
            )

        self.assertEqual(response.status_code, 400)
        auth_request.assert_not_called()

    def test_delete_requires_explicit_checkbox_confirmation(self):
        token = self.csrf_token()
        with (
            patch.object(project_app, "query") as query,
            patch.object(project_app, "delete_auth_user") as delete_auth_user,
            patch.object(project_app, "execute_many") as execute_many,
        ):
            response = self.client.post(
                "/profile/delete",
                data={"csrf_token": token},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/profile")
        query.assert_not_called()
        delete_auth_user.assert_not_called()
        execute_many.assert_not_called()

    def test_delete_removes_supabase_user_then_local_account_data(self):
        token = self.csrf_token()
        operations = []

        def delete_user(user_id):
            operations.append(("auth", user_id))

        def delete_local_data(statements):
            operations.append(("database", statements))

        with (
            patch.object(project_app, "query", return_value=[self.teacher]),
            patch.object(project_app, "delete_auth_user", side_effect=delete_user),
            patch.object(project_app, "execute_many", side_effect=delete_local_data),
        ):
            response = self.client.post(
                "/profile/delete",
                data={"csrf_token": token, "confirm_delete": "yes"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login?account_deleted=complete")
        self.assertEqual(
            operations[0],
            ("auth", self.teacher["supabase_user_id"]),
        )
        self.assertEqual(
            [statement[0].strip().split()[2] for statement in operations[1][1]],
            ["students", "classrooms", "teachers"],
        )
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_delete_cleans_local_data_if_supabase_user_is_already_gone(self):
        token = self.csrf_token()
        with (
            patch.object(project_app, "query", return_value=[self.teacher]),
            patch.object(
                project_app,
                "delete_auth_user",
                side_effect=SupabaseAuthError("user_not_found", 404),
            ),
            patch.object(project_app, "execute_many") as execute_many,
        ):
            response = self.client.post(
                "/profile/delete",
                data={"csrf_token": token, "confirm_delete": "yes"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login?account_deleted=complete")
        execute_many.assert_called_once()

    def test_supabase_delete_failure_keeps_local_data_and_session(self):
        token = self.csrf_token()
        with (
            patch.object(project_app, "query", return_value=[self.teacher]),
            patch.object(
                project_app,
                "delete_auth_user",
                side_effect=SupabaseAuthError("connection_error"),
            ),
            patch.object(project_app, "execute_many") as execute_many,
        ):
            response = self.client.post(
                "/profile/delete",
                data={"csrf_token": token, "confirm_delete": "yes"},
            )

        self.assertEqual(response.status_code, 503)
        execute_many.assert_not_called()
        with self.client.session_transaction() as session:
            self.assertEqual(session["user_id"], 17)


if __name__ == "__main__":
    unittest.main()
