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

    def test_route_averages_available_scores_and_places_pie_labels(self):
        html = self.analyze(
            [
                {"name": "Detector A", "score": 40, "error": None},
                {"name": "Detector B", "score": 60, "error": None},
                {"name": "Detector C", "score": 90, "error": "unavailable"},
            ]
        )

        self.assertIn("Average across 2 available detectors", html)
        self.assertIn("--score: 50.0%;", html)
        self.assertIn('style="left: 80.0%; top: 50.0%;"', html)
        self.assertIn('style="left: 20.0%; top: 50.0%;"', html)
        self.assertIn("Unavailable: unavailable", html)

    def test_route_ignores_invalid_scores_and_shows_unavailable_overall(self):
        html = self.analyze(
            [
                {"name": "NaN", "score": math.nan, "error": None},
                {"name": "Boolean", "score": True, "error": None},
                {"name": "Out of range", "score": 101, "error": None},
            ]
        )

        self.assertNotIn('class="pie-chart"', html)
        self.assertIn("Overall result is unavailable.", html)


if __name__ == "__main__":
    unittest.main()
