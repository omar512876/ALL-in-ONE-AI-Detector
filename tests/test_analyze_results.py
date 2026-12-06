import math
import os
import re
import unittest
from unittest.mock import patch

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity


with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "test-secret-key-with-at-least-32-bytes"}, clear=False),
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
        with patch.object(project_app, "DETECTORS", detectors):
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
        html = client.get("/analyze").get_data(as_text=True)
        self.assertIn("Quick check", html)
        self.assertIn("nothing you paste is saved", html.lower())


if __name__ == "__main__":
    unittest.main()
