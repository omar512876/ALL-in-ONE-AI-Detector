import re
import unittest
from pathlib import Path

from flask import Flask, render_template

ROOT = Path(__file__).resolve().parents[1]
app = Flask(
    __name__,
    template_folder=str(ROOT / "templates"),
    static_folder=str(ROOT / "static"),
)
for endpoint, rule in (
    ("dashboard", "/"),
    ("login", "/login"),
    ("register", "/register"),
    ("logout", "/logout"),
    ("analyze", "/analyze"),
    ("add_classroom", "/classrooms/add"),
):
    app.add_url_rule(rule, endpoint=endpoint, view_func=lambda: "")
app.add_url_rule(
    "/classrooms/<int:classroom_id>/students/add",
    endpoint="add_students",
    view_func=lambda classroom_id: "",
)


class ResultsTemplateTests(unittest.TestCase):
    def test_renders_detector_pies_error_state_and_overall_pie(self):
        labels = {
            "ai": {"left": 70.0, "top": 30.0},
            "human": {"left": 30.0, "top": 70.0},
        }
        results = [
            {
                "name": "Detector A",
                "score": 75.0,
                "error": None,
                "pie_labels": labels,
            },
            {"name": "Detector B", "score": None, "error": "text too short", "pie_labels": None},
        ]

        with app.test_request_context("/"):
            html = render_template(
                "results.html",
                results=results,
                overall_score=75.0,
                overall_pie_labels=labels,
                scored_detector_count=1,
            )

        self.assertEqual(html.count('class="pie-chart"'), 2)
        self.assertIn("Detector breakdown", html)
        self.assertIn("Overall result", html)
        self.assertIn("Unavailable: text too short", html)
        self.assertIn("Average across 1 available detector", html)
        self.assertIn("--score: 75.0%;", html)
        self.assertEqual(html.count(">AI</span>"), 2)
        self.assertEqual(html.count(">Human</span>"), 2)
        self.assertRegex(
            html,
            re.compile(
                r'<div\s+class="pie-chart-wrap"[^>]*>.*?'
                r'<div class="pie-chart"[^>]*></div>.*?'
                r'<span class="pie-chart-label pie-chart-label-ai"[^>]*>AI</span>.*?'
                r'<span class="pie-chart-label pie-chart-label-human"[^>]*>Human</span>\s*</div>',
                re.DOTALL,
            ),
        )
        self.assertIn("does not confirm human authorship", html)
        self.assertLess(html.index("Detector breakdown"), html.index("Overall result"))

    def test_all_failed_detectors_show_no_overall_pie(self):
        with app.test_request_context("/"):
            html = render_template(
                "results.html",
                results=[{"name": "Detector A", "score": None, "error": "unavailable"}],
                overall_score=None,
                scored_detector_count=0,
            )

        self.assertNotIn('class="pie-chart"', html)
        self.assertIn("Overall result is unavailable.", html)


if __name__ == "__main__":
    unittest.main()
