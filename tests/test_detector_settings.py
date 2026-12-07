import os
import re
import unittest
from unittest.mock import patch

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity

FERNET_KEY = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="
with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "settings-test-secret-key-at-least-32-bytes"}, clear=False),
    patch.dict(os.environ, {"DETECTOR_SECRET_KEY": FERNET_KEY}, clear=False),
):
    import app as project_app
    import detector_settings

from api_detectors import decrypt_secret, encrypt_secret


class FakeDB:
    def __init__(self, handler=None):
        self.handler = handler or (lambda sql, params, fetch: [])
        self.calls = []

    def __call__(self, sql, params=None, fetch=True):
        normalized = " ".join(sql.split())
        self.calls.append((normalized, params, fetch))
        return self.handler(normalized, params, fetch)

    def ran(self, fragment):
        return [call for call in self.calls if fragment in call[0]]


def saved_detector(**overrides):
    row = {
        "id": 13,
        "teacher_id": 1,
        "name": "School API",
        "description": "A test endpoint",
        "url": "https://detector.example/v1/score",
        "auth_type": "bearer",
        "auth_header_name": None,
        "secret_encrypted": encrypt_secret("hidden-token-123"),
        "request_format": "json",
        "text_field": "text",
        "extra_body": {"model": "small"},
        "score_path": "result.score",
        "score_scale": "0-1",
        "invert": False,
        "max_chars": 5000,
        "timeout_s": 20,
        "enabled": True,
    }
    row.update(overrides)
    return row


class DetectorSettingsTests(unittest.TestCase):
    def setUp(self):
        key_patch = patch.dict(os.environ, {"DETECTOR_SECRET_KEY": FERNET_KEY}, clear=False)
        key_patch.start()
        self.addCleanup(key_patch.stop)
        self.client = project_app.app.test_client()
        with self.client.session_transaction() as session:
            session["user_id"] = 1
        self.db = FakeDB()
        self.db_patch = patch.object(detector_settings, "query", self.db)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        html = self.client.get("/settings/detectors/new").get_data(as_text=True)
        self.csrf = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def post(self, url, data=None, **kwargs):
        data = dict(data or {})
        data["csrf_token"] = self.csrf
        return self.client.post(url, data=data, **kwargs)

    def test_list_renders_detector_host_and_privacy_notice(self):
        self.db.handler = lambda sql, params, fetch: [
            {"id": 13, "name": "School API", "description": "Test API",
             "url": "https://detector.example/v1", "auth_type": "bearer",
             "request_format": "json", "enabled": True, "max_chars": 5000,
             "timeout_s": 20, "created_at": None}
        ] if "FROM custom_detectors" in sql else []
        html = self.client.get("/settings/detectors").get_data(as_text=True)
        self.assertIn("School API", html)
        self.assertIn("detector.example", html)
        self.assertIn("Do not use it for student work unless your school allows it.", html)

    def test_edit_page_never_renders_plaintext_or_encrypted_secret(self):
        row = saved_detector()
        self.db.handler = lambda sql, params, fetch: [row] if "SELECT * FROM custom_detectors" in sql else []
        html = self.client.get("/settings/detectors/13/edit").get_data(as_text=True)
        self.assertIn("saved - leave blank to keep", html)
        self.assertNotIn("hidden-token-123", html)
        self.assertNotIn(row["secret_encrypted"], html)
        self.assertIn('value=""', html)

    def test_rotated_key_shows_reenter_message_and_rejects_blank_secret(self):
        row = saved_detector()
        self.db.handler = lambda sql, params, fetch: [row] if "SELECT * FROM custom_detectors" in sql else []
        wrong_key = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDE="
        with patch.dict(os.environ, {"DETECTOR_SECRET_KEY": wrong_key}):
            page = self.client.get("/settings/detectors/13/edit").get_data(as_text=True)
            self.assertIn("re-enter the key", page)
            response = self.post("/settings/detectors/13/edit", {
                "name": "School API", "description": "A test endpoint",
                "url": "https://detector.example/v1/score", "auth_type": "bearer",
                "request_format": "json", "text_field": "text", "extra_body": "{}",
                "score_path": "result.score", "score_scale": "0-1",
                "max_chars": "5000", "timeout_s": "20",
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("re-enter the key", response.get_data(as_text=True))
        self.assertEqual(self.db.ran("UPDATE custom_detectors"), [])

    def test_get_and_write_routes_hide_other_teachers_detectors(self):
        self.db.handler = lambda sql, params, fetch: []
        for path in (
            "/settings/detectors/13/edit",
            "/settings/detectors/13/delete",
            "/settings/detectors/13/toggle",
            "/settings/detectors/13/test",
        ):
            with self.subTest(path=path):
                response = self.client.get(path) if path.endswith("/edit") else self.post(path)
                self.assertEqual(response.status_code, 404)
        self.assertTrue(all(call[1] == (13, 1) for call in self.db.calls if "SELECT * FROM custom_detectors" in call[0]))

    def test_posts_without_csrf_are_rejected(self):
        for path in (
            "/settings/detectors/new",
            "/settings/detectors/13/edit",
            "/settings/detectors/13/delete",
            "/settings/detectors/13/toggle",
            "/settings/detectors/13/test",
        ):
            with self.subTest(path=path):
                response = self.client.post(path)
                self.assertEqual(response.status_code, 400)

    def test_five_detector_limit_is_enforced_before_insert(self):
        self.db.handler = lambda sql, params, fetch: [{"detector_count": 5}] if "count(*)" in sql else []
        response = self.post("/settings/detectors/new", {"name": "Sixth"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("up to five", response.get_data(as_text=True))
        self.assertEqual(self.db.ran("INSERT INTO custom_detectors"), [])

    def test_valid_save_encrypts_secret_and_limits_fields(self):
        self.db.handler = lambda sql, params, fetch: (
            [{"detector_count": 0}] if "count(*)" in sql
            else [{"id": 22}] if "INSERT INTO custom_detectors" in sql
            else []
        )
        response = self.post("/settings/detectors/new", {
            "name": "School API",
            "description": "Safe service",
            "url": "https://detector.example/v1/score",
            "auth_type": "bearer",
            "secret": "hidden-token-123",
            "request_format": "json",
            "text_field": "text",
            "extra_body": '{"model":"small"}',
            "score_path": "result.score",
            "score_scale": "0-1",
            "max_chars": "20000",
            "timeout_s": "30",
            "enabled": "on",
        })
        self.assertEqual(response.status_code, 302)
        insert = self.db.ran("INSERT INTO custom_detectors")[0]
        self.assertNotIn("hidden-token-123", insert[1])
        token = insert[1][6]
        self.assertEqual(decrypt_secret(token), "hidden-token-123")

    def test_edit_with_blank_secret_keeps_the_encrypted_value(self):
        row = saved_detector()
        self.db.handler = lambda sql, params, fetch: [row] if "SELECT * FROM custom_detectors" in sql else []
        response = self.post("/settings/detectors/13/edit", {
            "name": "School API", "description": "A test endpoint",
            "url": "https://detector.example/v1/score", "auth_type": "bearer",
            "request_format": "json", "text_field": "text", "extra_body": '{"model":"small"}',
            "score_path": "result.score", "score_scale": "0-1",
            "max_chars": "5000", "timeout_s": "20", "enabled": "on",
        })
        self.assertEqual(response.status_code, 302)
        update = self.db.ran("UPDATE custom_detectors")[0]
        self.assertEqual(update[1][5], row["secret_encrypted"])
        self.assertEqual(decrypt_secret(update[1][5]), "hidden-token-123")

    def test_invalid_score_path_and_out_of_range_fields_are_rejected(self):
        response = self.post("/settings/detectors/new", {
            "name": "School API",
            "url": "https://detector.example/v1",
            "auth_type": "none",
            "request_format": "json",
            "text_field": "text",
            "extra_body": "{}",
            "score_path": "__import__('os')",
            "score_scale": "0-1",
            "max_chars": "20001",
            "timeout_s": "31",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("Score path", response.get_data(as_text=True))
        self.assertEqual(self.db.ran("INSERT INTO custom_detectors"), [])

    def test_test_connection_sends_only_fixed_200_word_sample(self):
        row = saved_detector()
        self.db.handler = lambda sql, params, fetch: [row] if "SELECT * FROM custom_detectors" in sql else []
        with (
            patch.object(detector_settings, "allow_teacher_call", return_value=True),
            patch.object(detector_settings.ApiDetector, "safe_analyze", return_value={
                "name": "School API", "score": 64.0, "error": None,
            }) as analyze,
        ):
            response = self.post("/settings/detectors/13/test", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Connection successful. Score: 64.0/100.", response.get_data(as_text=True))
        sample = analyze.call_args.args[0]
        self.assertEqual(len(sample.split()), 200)

    def test_rate_limited_test_does_not_send_text(self):
        row = saved_detector()
        self.db.handler = lambda sql, params, fetch: [row] if "SELECT * FROM custom_detectors" in sql else []
        with (
            patch.object(detector_settings, "allow_teacher_call", return_value=False),
            patch.object(detector_settings, "ApiDetector") as api,
        ):
            response = self.post("/settings/detectors/13/test")
        self.assertEqual(response.status_code, 429)
        api.assert_not_called()

    def test_delete_and_toggle_are_teacher_scoped(self):
        row = saved_detector()
        self.db.handler = lambda sql, params, fetch: [row] if "SELECT * FROM custom_detectors" in sql else []
        self.assertEqual(self.post("/settings/detectors/13/toggle").status_code, 302)
        self.assertEqual(self.post("/settings/detectors/13/delete").status_code, 302)
        for sql, params, _fetch in self.db.ran("UPDATE custom_detectors") + self.db.ran("DELETE FROM custom_detectors"):
            self.assertIn("teacher_id = %s", sql)
            self.assertEqual(params[-1], 1)


if __name__ == "__main__":
    unittest.main()
