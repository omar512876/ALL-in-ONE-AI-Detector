import math
import unittest

import scoring


class Stub:
    name = "Stub"
    description = "A stub."

    def __init__(self, fn):
        self.fn = fn

    def safe_analyze(self, text):
        score, error = self.fn(text)
        return {"name": self.name, "source": "t", "score": score, "error": error}


ENGLISH = (
    "The weather was cold and the students were waiting for the bus that was late again this morning, "
    "and they were not happy about it because they had a test at the start of the day. "
) * 6


class BandTests(unittest.TestCase):
    def test_band_thresholds(self):
        self.assertEqual(scoring.band(0), "low")
        self.assertEqual(scoring.band(34.9), "low")
        self.assertEqual(scoring.band(35), "mid")
        self.assertEqual(scoring.band(64.9), "mid")
        self.assertEqual(scoring.band(65), "high")
        self.assertEqual(scoring.band(100), "high")

    def test_unusable_scores_have_no_band(self):
        for bad in (None, True, math.nan, math.inf, -1, 101, "50"):
            self.assertIsNone(scoring.band(bad), bad)


class ChunkTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        chunks, truncated = scoring.split_chunks("One sentence. Two sentences.")
        self.assertEqual(chunks, ["One sentence. Two sentences."])
        self.assertFalse(truncated)

    def test_long_text_is_split_on_sentences_within_the_limit(self):
        text = "This is a sentence of moderate length. " * 200
        chunks, truncated = scoring.split_chunks(text)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= scoring.CHUNK_CHARS + scoring.MIN_TAIL_CHARS for c in chunks))
        self.assertTrue(all(c.endswith(".") for c in chunks))

    def test_text_beyond_the_chunk_cap_is_flagged_as_truncated(self):
        text = "Another reasonably sized sentence here. " * 1000
        chunks, truncated = scoring.split_chunks(text)
        self.assertEqual(len(chunks), scoring.MAX_CHUNKS)
        self.assertTrue(truncated)

    def test_one_giant_unpunctuated_blob_is_still_cut(self):
        chunks, _ = scoring.split_chunks("a" * 4000)
        self.assertGreater(len(chunks), 1)

    def test_empty_text_has_no_chunks(self):
        self.assertEqual(scoring.split_chunks("   "), ([], False))


class RunDetectorTests(unittest.TestCase):
    def test_chunk_scores_are_averaged_by_length(self):
        # first chunk scores 100, the other chunks 0
        calls = []

        def fn(text):
            calls.append(text)
            return (100.0 if len(calls) == 1 else 0.0), None

        text = "This is a sentence of moderate length. " * 120
        results, _ = scoring.run_detectors([Stub(fn)], text)
        self.assertGreater(len(calls), 1)
        self.assertLess(results[0]["score"], 100)
        self.assertGreater(results[0]["score"], 0)
        self.assertEqual(results[0]["description"], "A stub.")

    def test_error_on_some_chunks_is_ignored_when_others_scored(self):
        n = {"i": 0}

        def fn(text):
            n["i"] += 1
            return (None, "text too short") if n["i"] == 1 else (40.0, None)

        text = "This is a sentence of moderate length. " * 120
        results, _ = scoring.run_detectors([Stub(fn)], text)
        self.assertEqual(results[0]["score"], 40.0)
        self.assertIsNone(results[0]["error"])

    def test_all_chunks_failing_reports_the_error(self):
        results, _ = scoring.run_detectors([Stub(lambda t: (None, "text too short"))], "Hi there.")
        self.assertIsNone(results[0]["score"])
        self.assertEqual(results[0]["error"], "text too short")


class SummaryTests(unittest.TestCase):
    def results(self, *scores):
        return [{"name": f"D{i}", "score": s, "error": None if s is not None else "x"} for i, s in enumerate(scores)]

    def test_long_agreeing_english_text_has_moderate_confidence_never_high(self):
        s = scoring.summarize(self.results(70, 80), ENGLISH)
        self.assertEqual(s["band"], "high")
        self.assertEqual(s["confidence"], "moderate")
        self.assertEqual(s["average"], 75.0)
        self.assertEqual(s["reasons"], [])

    def test_short_text_lowers_confidence(self):
        s = scoring.summarize(self.results(70, 80), "Just a few words here.")
        self.assertEqual(s["confidence"], "low")
        self.assertTrue(any("Short text" in r for r in s["reasons"]))

    def test_disagreement_lowers_confidence(self):
        s = scoring.summarize(self.results(10, 90), ENGLISH)
        self.assertEqual(s["confidence"], "low")
        self.assertFalse(s["agree"])
        self.assertTrue(any("disagree" in r for r in s["reasons"]))

    def test_non_english_text_is_flagged(self):
        french = ("Bonjour tout le monde, ceci est un texte écrit en français pour tester la détection de langue "
                  "avec assez de mots pour que le test soit fiable et utile à tous. ") * 4
        s = scoring.summarize(self.results(70, 80), french)
        self.assertEqual(s["confidence"], "low")
        self.assertTrue(any("English" in r for r in s["reasons"]))

    def test_hard_to_read_photo_is_flagged(self):
        s = scoring.summarize(self.results(70, 80), ENGLISH, from_ocr=True, ocr_confidence=40)
        self.assertTrue(any("photo" in r.lower() for r in s["reasons"]))

    def test_one_detector_missing_is_flagged(self):
        s = scoring.summarize(self.results(70, None), ENGLISH)
        self.assertEqual(s["confidence"], "low")

    def test_no_scores_means_no_verdict(self):
        s = scoring.summarize(self.results(None, None), ENGLISH)
        self.assertIsNone(s["band"])
        self.assertIsNone(s["average"])
        self.assertIsNone(s["confidence"])

    def test_language_check(self):
        self.assertTrue(scoring.looks_english(ENGLISH))
        self.assertFalse(scoring.looks_english("هذا نص باللغة العربية لاختبار الكشف عن اللغة وهو طويل بما يكفي لإجراء الفحص"))


if __name__ == "__main__":
    unittest.main()
