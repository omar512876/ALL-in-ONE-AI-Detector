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


def register_assignment_endpoints(flask_app):
    flask_app.add_url_rule("/assignments", endpoint="assignments.index", view_func=lambda: "")
    flask_app.add_url_rule("/assignments/new", endpoint="assignments.new", view_func=lambda: "")


register_assignment_endpoints(app)


def summary(**overrides):
    base = {
        "average": 75.0, "band": "high", "headline": "Strong AI-like signals",
        "action": "Worth a closer look.", "confidence": "moderate", "reasons": [],
        "detector_count": 2, "spread": 5.0, "agree": True, "words": 300,
    }
    base.update(overrides)
    return base


class ResultsTemplateTests(unittest.TestCase):
    def render(self, **context):
        with app.test_request_context("/"):
            return render_template("results.html", **context)

    def test_renders_verdict_detector_rows_and_unavailable_state(self):
        results = [
            {"name": "Detector A", "description": "Explains A.", "score": 75.0, "error": None},
            {"name": "Detector B", "description": "", "score": None, "error": "text too short"},
        ]
        html = self.render(results=results, summary=summary())

        self.assertIn("Strong AI-like signals", html)
        self.assertIn('<span class="verdict-number">75</span>', html)
        self.assertIn("Moderate confidence", html)
        self.assertIn("Explains A.", html)
        self.assertIn("Unavailable: text too short", html)
        self.assertIn("not proof", html.lower())
        self.assertNotIn("pie-chart", html)
        self.assertNotIn("Human", html)

    def test_low_confidence_lists_the_reasons(self):
        html = self.render(
            results=[],
            summary=summary(confidence="low", reasons=["Short text (12 words).", "The detectors disagree by 40 points."]),
        )
        self.assertIn("Low confidence", html)
        self.assertIn("Short text (12 words).", html)
        self.assertIn("The detectors disagree by 40 points.", html)

    def test_no_usable_score_shows_a_clear_message(self):
        html = self.render(
            results=[{"name": "A", "description": "", "score": None, "error": "boom"}],
            summary=summary(average=None, band=None, headline=None, action=None, confidence=None),
        )
        self.assertIn("None of the detectors could score this text", html)
        self.assertNotIn("verdict-number", html)

    def test_score_bar_is_labelled_for_screen_readers(self):
        html = self.render(
            results=[{"name": "Detector A", "description": "", "score": 20.0, "error": None}],
            summary=summary(average=20.0, band="low"),
        )
        self.assertIn('aria-label="Detector A: 20 out of 100"', html)
        self.assertIn("score-bar-fill--low", html)


if __name__ == "__main__":
    unittest.main()
