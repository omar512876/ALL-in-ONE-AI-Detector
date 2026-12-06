"""Turn raw detector output into something a teacher can read.

Detectors return one 0-100 number each. This module
  * scores long text in chunks (the models only read ~512 tokens at a time),
  * groups scores into bands (low / mid / high) instead of a fake probability,
  * works out how much to trust the result (length, agreement, language, OCR).
"""
import math
import re

LOW_MAX = 35          # score below this  -> "low"
HIGH_MIN = 65         # score from this   -> "high"; in between -> "mid"
MIN_WORDS_RELIABLE = 150
DISAGREE_SPREAD = 30  # detectors further apart than this are "disagreeing"
LOW_OCR_CONFIDENCE = 60

CHUNK_CHARS = 1500
MIN_TAIL_CHARS = 300
MAX_CHUNKS = 8

_SENTENCE_END = re.compile(r"(?<=[.!?\u061f])\s+")
_WORD = re.compile(r"[^\W\d_]+(?:['\u2019][^\W\d_]+)?", re.UNICODE)

# Words that are very common in English but rare in French/Arabic/etc.
_ENGLISH_MARKERS = frozenset(
    "the and of to is that it was for with as are this be have not but they you he she "
    "we his her their which from by at an or will would there been were what when".split()
)

BAND_LABELS = {
    "low": "Few AI-like signals",
    "mid": "Mixed signals",
    "high": "Strong AI-like signals",
}
BAND_ACTIONS = {
    "low": "Nothing stood out. No action suggested.",
    "mid": "The result is inconclusive. Compare with this student's other work before drawing any conclusion.",
    "high": "Worth a closer look. Talk with the student and compare with their other work; do not treat this as proof.",
}


def usable(score):
    return (
        not isinstance(score, bool)
        and isinstance(score, (int, float))
        and math.isfinite(score)
        and 0 <= score <= 100
    )


def band(score):
    if not usable(score):
        return None
    if score < LOW_MAX:
        return "low"
    if score < HIGH_MIN:
        return "mid"
    return "high"


def clean_text(text):
    return " ".join((text or "").split())


def count_words(text):
    return len(_WORD.findall(text or ""))


def looks_english(text):
    """Rough check. Both detectors were trained on English only."""
    letters = [ch for ch in (text or "") if ch.isalpha()]
    if len(letters) < 40:
        return True  # too little to judge; length warning already covers it
    non_latin = sum(1 for ch in letters if ord(ch) > 0x024F)
    if non_latin / len(letters) > 0.2:
        return False
    words = [w.lower() for w in _WORD.findall(text)]
    if len(words) < 20:
        return True
    hits = sum(1 for w in words if w in _ENGLISH_MARKERS)
    return hits / len(words) >= 0.12


def split_chunks(text, size=CHUNK_CHARS, max_chunks=MAX_CHUNKS):
    """Split on sentence boundaries into chunks of roughly `size` characters.

    Returns (chunks, truncated) where truncated says text beyond max_chunks was dropped.
    """
    text = clean_text(text)
    if not text:
        return [], False

    pieces = []
    for sentence in _SENTENCE_END.split(text):
        while len(sentence) > size:  # one huge "sentence": cut it
            pieces.append(sentence[:size])
            sentence = sentence[size:]
        if sentence:
            pieces.append(sentence)

    chunks, current = [], ""
    for piece in pieces:
        if current and len(current) + 1 + len(piece) > size:
            chunks.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        if chunks and len(current) < MIN_TAIL_CHARS:
            chunks[-1] = f"{chunks[-1]} {current}"
        else:
            chunks.append(current)

    truncated = len(chunks) > max_chunks
    return chunks[:max_chunks], truncated


def run_detector(detector, chunks):
    """Run one detector over every chunk; combine into a single result dict."""
    scored, first_error, last = [], None, None
    for chunk in chunks:
        result = detector.safe_analyze(chunk)
        last = result
        score = result.get("score")
        if not result.get("error") and usable(score):
            scored.append((float(score), len(chunk)))
        elif first_error is None:
            first_error = result.get("error") or "no usable score"

    base = dict(last) if last else {"name": getattr(detector, "name", "Detector"), "source": ""}
    base.setdefault("name", getattr(detector, "name", "Detector"))
    base["description"] = getattr(detector, "description", "")
    if scored:
        total = sum(weight for _, weight in scored)
        base["score"] = round(sum(s * w for s, w in scored) / total, 1)
        base["error"] = None
        base["chunks_scored"] = len(scored)
    else:
        base["score"] = None
        base["error"] = first_error or "no text to analyze"
        base["chunks_scored"] = 0
    return base


def run_detectors(detectors, text):
    chunks, truncated = split_chunks(text)
    return [run_detector(d, chunks) for d in detectors], truncated


def summarize(results, text, from_ocr=False, ocr_confidence=None, truncated=False):
    """Overall verdict + how far to trust it."""
    scores = [float(r["score"]) for r in results if not r.get("error") and usable(r.get("score"))]
    words = count_words(text)
    english = looks_english(text)
    spread = round(max(scores) - min(scores), 1) if len(scores) > 1 else 0.0
    average = round(sum(scores) / len(scores), 1) if scores else None

    reasons = []
    if not scores:
        reasons.append("No detector returned a usable score.")
    elif len(scores) < len(results):
        reasons.append(f"Only {len(scores)} of {len(results)} detectors produced a score.")
    if scores and words < MIN_WORDS_RELIABLE:
        reasons.append(f"Short text ({words} words). {MIN_WORDS_RELIABLE}+ words give a steadier reading.")
    if len(scores) > 1 and spread > DISAGREE_SPREAD:
        reasons.append(f"The detectors disagree by {spread:.0f} points.")
    if scores and not english:
        reasons.append("The text does not look like English. Both detectors were trained on English and are unreliable here.")
    if from_ocr and ocr_confidence is not None and ocr_confidence < LOW_OCR_CONFIDENCE:
        reasons.append("The photo text was hard to read (handwriting or image quality). Check and correct the transcript.")
    if truncated:
        reasons.append("Very long text: only the first part was analyzed.")

    level = band(average)
    if level is None:
        confidence = None
    else:
        confidence = "low" if reasons else "moderate"

    return {
        "average": average,
        "band": level,
        "headline": BAND_LABELS.get(level),
        "action": BAND_ACTIONS.get(level),
        "confidence": confidence,
        "reasons": reasons,
        "detector_count": len(scores),
        "spread": spread,
        "agree": spread <= DISAGREE_SPREAD,
        "words": words,
    }
