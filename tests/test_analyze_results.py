import math
import os
import re
import unittest
from unittest.mock import Mock, patch

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity


with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "test-secret-key-with-at-least-32-bytes"}, clear=False),
    patch.dict(os.environ, {"DETECTOR_SECRET_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="}, clear=False),
):
    import app as project_app


class StubDetector:
    def __init__(self, result):
        self.result = result

    def safe_analyze(self, text):
        return self.result.copy()


class AnalyzeResultsTests(unittest.TestCase):
    def analyze(self, results):
        detectors = [StubDetector(result) for result in results]
        with patch.object(project_app, "DETECTORS", detectors), patch.object(project_app, "query", return_value=[]):
            client = project_app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = 1
            form = client.get("/analyze").get_data(as_text=True)
            csrf_token = re.search(
                r'type="hidden" name="csrf_token" value="([^"]+)"',
                form,
            ).group(1)
            response = client.post(
                "/analyze",
                data={"input_text": "text to analyze", "csrf_token": csrf_token},
            )

        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_route_averages_available_scores_and_explains_confidence(self):
        html = self.analyze(
            [
                {"name": "Detector A", "score": 40, "error": None},
                {"name": "Detector B", "score": 60, "error": None},
                {"name": "Detector C", "score": 90, "error": "unavailable"},
            ]
        )

        self.assertIn("Mixed signals", html)
        self.assertIn('<span class="verdict-number">50</span>', html)
        self.assertIn("Only 2 of 3 detectors produced a score", html)
        self.assertIn("Low confidence", html)
        self.assertIn("Unavailable: unavailable", html)
        self.assertNotIn("Human", html)  # no fake "human" share

    def test_route_ignores_invalid_scores_and_shows_no_result(self):
        html = self.analyze(
            [
                {"name": "NaN", "score": math.nan, "error": None},
                {"name": "Boolean", "score": True, "error": None},
                {"name": "Out of range", "score": 101, "error": None},
            ]
        )

        self.assertNotIn("verdict-number", html)
        self.assertIn("None of the detectors could score this text", html)

    def test_quick_check_page_says_nothing_is_saved(self):
        client = project_app.app.test_client()
        with client.session_transaction() as session:
            session["user_id"] = 1
        with patch.object(project_app, "query", return_value=[]):
            html = client.get("/analyze").get_data(as_text=True)
        self.assertIn("Quick check", html)
        self.assertIn("nothing you paste is saved", html.lower())

    def test_custom_detector_is_unchecked_and_not_called_by_default(self):
        row = {"id": 7, "name": "School API", "url": "https://detector.example/score", "enabled": True}
        with (
            patch.object(project_app, "query", return_value=[row]),
            patch.object(project_app, "ApiDetector") as api,
            patch.object(project_app, "DETECTORS", [
                StubDetector({"name": "Builtin", "source": "built-in", "score": 40, "error": None}),
            ]),
        ):
            client = project_app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = 1
            page = client.get("/analyze").get_data(as_text=True)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
            response = client.post("/analyze", data={"input_text": "text to analyze", "csrf_token": csrf})

        self.assertIn('name="custom_detector_ids" value="7"', page)
        self.assertNotIn('name="custom_detector_ids" value="7" checked', page)
        self.assertIn("Text you check with this detector is sent to detector.example", page)
        self.assertEqual(response.status_code, 200)
        api.assert_not_called()

    def test_selected_custom_result_is_separate_and_cannot_change_builtin_verdict(self):
        row = {
            "id": 7, "name": "School API", "url": "https://detector.example/score",
            "enabled": True, "description": "", "auth_type": "none",
            "auth_header_name": None, "secret_encrypted": None, "request_format": "json",
            "text_field": "text", "extra_body": {}, "score_path": "score",
            "score_scale": "0-1", "invert": False, "max_chars": 100, "timeout_s": 2,
        }
        custom = StubDetector({
            "name": "School API", "source": "Your API: detector.example", "description": "",
            "score": 99, "error": None, "truncated": False,
        })
        custom.safe_analyze = Mock(return_value=custom.result)

        def db(sql, params=None, fetch=True):
            return [row]

        with (
            patch.object(project_app, "query", side_effect=db),
            patch.object(project_app, "DETECTORS", [
                StubDetector({"name": "Builtin", "source": "built-in", "score": 40, "error": None}),
            ]),
            patch.object(project_app, "ApiDetector", return_value=custom) as api,
        ):
            client = project_app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = 1
            page = client.get("/analyze").get_data(as_text=True)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
            response = client.post("/analyze", data={
                "input_text": "text to analyze", "csrf_token": csrf, "custom_detector_ids": "7",
            })

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<span class="verdict-number">40</span>', html)
        self.assertIn("Your detectors", html)
        self.assertIn("Your API: detector.example", html)
        self.assertIn(">99<span class=\"score-unit\">/100</span>", html)
        custom.safe_analyze.assert_called_once_with("text to analyze")

    def test_custom_score_is_used_only_when_no_builtin_score_exists(self):
        row = {
            "id": 8, "name": "School API", "url": "https://detector.example/score",
            "enabled": True, "description": "", "auth_type": "none",
            "auth_header_name": None, "secret_encrypted": None, "request_format": "json",
            "text_field": "text", "extra_body": {}, "score_path": "score",
            "score_scale": "0-1", "invert": False, "max_chars": 100, "timeout_s": 2,
        }
        custom = StubDetector({
            "name": "School API", "source": "Your API: detector.example", "description": "",
            "score": 72, "error": None, "truncated": False,
        })
        with (
            patch.object(project_app, "query", return_value=[row]),
            patch.object(project_app, "DETECTORS", [
                StubDetector({"name": "Builtin", "source": "built-in", "score": None, "error": "offline"}),
            ]),
            patch.object(project_app, "ApiDetector", return_value=custom),
        ):
            client = project_app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = 1
            page = client.get("/analyze").get_data(as_text=True)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
            response = client.post("/analyze", data={
                "input_text": "text to analyze", "csrf_token": csrf, "custom_detector_ids": "8",
            })

        self.assertIn('<span class="verdict-number">72</span>', response.get_data(as_text=True))

    def test_custom_failure_does_not_break_builtin_results(self):
        row = {
            "id": 9, "name": "Unavailable API", "url": "https://detector.example/score",
            "enabled": True, "description": "", "auth_type": "none",
            "auth_header_name": None, "secret_encrypted": None, "request_format": "json",
            "text_field": "text", "extra_body": {}, "score_path": "score",
            "score_scale": "0-1", "invert": False, "max_chars": 100, "timeout_s": 2,
        }
        custom = StubDetector({
            "name": "Unavailable API", "source": "Your API: detector.example",
            "description": "", "score": None, "error": "timed out",
        })
        with (
            patch.object(project_app, "query", return_value=[row]),
            patch.object(project_app, "DETECTORS", [
                StubDetector({"name": "Builtin", "source": "built-in", "score": 55, "error": None}),
            ]),
            patch.object(project_app, "ApiDetector", return_value=custom),
        ):
            client = project_app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = 1
            page = client.get("/analyze").get_data(as_text=True)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
            response = client.post("/analyze", data={
                "input_text": "text to analyze", "csrf_token": csrf, "custom_detector_ids": "9",
            })

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<span class="verdict-number">55</span>', html)
        self.assertIn("Unavailable: timed out", html)

    def test_unowned_or_disabled_custom_detector_cannot_be_selected(self):
        row = {"id": 7, "name": "School API", "url": "https://detector.example/score", "enabled": True}

        def db(sql, params=None, fetch=True):
            return [row] if "id = ANY" not in sql else []

        with (
            patch.object(project_app, "query", side_effect=db),
            patch.object(project_app, "DETECTORS", [
                StubDetector({"name": "Builtin", "source": "built-in", "score": 40, "error": None}),
            ]),
            patch.object(project_app, "ApiDetector") as api,
        ):
            client = project_app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = 1
            page = client.get("/analyze").get_data(as_text=True)
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
            response = client.post("/analyze", data={
                "input_text": "text to analyze", "csrf_token": csrf, "custom_detector_ids": "7",
            })

        self.assertEqual(response.status_code, 400)
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
