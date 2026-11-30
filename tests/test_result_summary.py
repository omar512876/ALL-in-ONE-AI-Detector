import unittest

from result_summary import calculate_overall_score, pie_chart_label_positions


class ResultSummaryTests(unittest.TestCase):
    def test_averages_available_scores_and_ignores_failed_detectors(self):
        results = [
            {"score": 24.4, "error": None},
            {"score": 80.4, "error": None},
            {"score": None, "error": "text too short"},
        ]

        self.assertEqual(calculate_overall_score(results), (52.4, 2))

    def test_returns_no_overall_score_when_no_valid_scores_exist(self):
        results = [
            {"score": None, "error": "unavailable"},
            {"score": float("nan"), "error": None},
            {"score": 101, "error": None},
            {"score": True, "error": None},
        ]

        self.assertEqual(calculate_overall_score(results), (None, 0))

    def test_pie_labels_are_positioned_at_each_slice_midpoint(self):
        labels = pie_chart_label_positions(50)

        self.assertEqual(labels["ai"], {"left": 80.0, "top": 50.0})
        self.assertEqual(labels["human"], {"left": 20.0, "top": 50.0})
        self.assertIsNone(pie_chart_label_positions(float("nan")))


if __name__ == "__main__":
    unittest.main()
