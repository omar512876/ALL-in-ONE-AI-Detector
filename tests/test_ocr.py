import unittest
from unittest.mock import patch

from PIL import Image

import ocr


class OCRTests(unittest.TestCase):
    def test_extract_text_preserves_line_order_and_engine_confidence(self):
        image = Image.new("RGB", (20, 20), "white")
        data = {
            "text": ["Printed", "assignment", "second", "line", ""],
            "conf": ["90", "80", "70", "-1", "-1"],
            "block_num": [1, 1, 1, 1, 1],
            "par_num": [1, 1, 1, 1, 1],
            "line_num": [1, 1, 2, 2, 2],
        }
        with patch("pytesseract.image_to_data", return_value=data):
            text, confidence = ocr.extract_text(image)
        self.assertEqual(text, "Printed assignment\nsecond line")
        self.assertEqual(confidence, 80.0)
        image.close()

    def test_empty_ocr_output_has_no_fabricated_confidence(self):
        image = Image.new("RGB", (20, 20), "white")
        data = {
            "text": ["", " "],
            "conf": ["-1", "-1"],
            "block_num": [1, 1],
            "par_num": [1, 1],
            "line_num": [1, 1],
        }
        with patch("pytesseract.image_to_data", return_value=data):
            text, confidence = ocr.extract_text(image)
        self.assertEqual(text, "")
        self.assertIsNone(confidence)
        image.close()

    def test_tesseract_errors_are_safe_to_show(self):
        import pytesseract

        image = Image.new("RGB", (20, 20), "white")
        with patch("pytesseract.image_to_data", side_effect=pytesseract.TesseractError(1, "private detail")):
            with self.assertRaisesRegex(ocr.OCRUnavailable, "Try another image"):
                ocr.extract_text(image)
        image.close()


if __name__ == "__main__":
    unittest.main()
