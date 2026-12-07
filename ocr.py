"""Read text from a temporary in-memory image.

Tesseract works well on printed or typed pages and poorly on handwriting, so every result
carries an average confidence and the teacher can always correct the transcript.
"""
import os

from PIL import ImageOps


class OCRUnavailable(RuntimeError):
    """Tesseract is not installed or could not run."""


def extract_text(image):
    """Return (text, average_confidence_or_None) for one decoded in-memory image."""
    try:
        import pytesseract
        from pytesseract import Output
    except ImportError:
        raise OCRUnavailable("pytesseract is not installed.") from None

    lang = os.environ.get("OCR_LANG", "eng")
    gray = ImageOps.autocontrast(ImageOps.grayscale(image))
    try:
        data = pytesseract.image_to_data(gray, lang=lang, output_type=Output.DICT, timeout=90)
    except pytesseract.TesseractNotFoundError:
        raise OCRUnavailable("OCR is unavailable because Tesseract is not installed.") from None
    except (pytesseract.TesseractError, RuntimeError):
        raise OCRUnavailable("OCR could not read this image. Try another image or enter the text manually.") from None
    finally:
        gray.close()

    lines, confidences = {}, []
    for i, word in enumerate(data["text"]):
        word = word.strip()
        if not word:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            continue
        if conf >= 0:
            confidences.append(conf)

    text = "\n".join(" ".join(words) for words in lines.values())
    average = round(sum(confidences) / len(confidences), 1) if confidences else None
    return text, average
