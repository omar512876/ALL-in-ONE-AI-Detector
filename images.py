"""Validate uploaded assignment photos without writing them to persistent storage."""
import os
import re
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_SIDE = 2000
MAX_DIMENSION = 10_000
MAX_PIXELS = 25_000_000
MAX_PAGES_PER_STUDENT = 15
LEGACY_UPLOAD_NAME = re.compile(r"[0-9a-f]{32}\.jpg\Z")


class ImageRejected(ValueError):
    """Raised with a message that is safe to show to the teacher."""


def decode_uploaded_image(file_storage):
    """Validate and decode an upload into a small in-memory RGB image."""
    stream = file_storage.stream
    try:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(0)
    except (OSError, ValueError):
        raise ImageRejected("That image could not be read. Choose it again and retry.") from None

    if size == 0:
        raise ImageRejected("One of the selected files was empty.")
    if size > MAX_FILE_BYTES:
        raise ImageRejected("Each image must be 5 MB or smaller.")

    try:
        with Image.open(stream) as source:
            if source.format not in ALLOWED_FORMATS:
                raise ImageRejected("Only JPEG, PNG, or WebP images are supported.")
            if (
                source.width <= 0
                or source.height <= 0
                or max(source.width, source.height) > MAX_DIMENSION
                or source.width * source.height > MAX_PIXELS
            ):
                raise ImageRejected("That image has too many pixels. Choose a lower-resolution image.")
            source.load()
            image = ImageOps.exif_transpose(source).convert("RGB")
    except ImageRejected:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageRejected("A selected file could not be read as a supported image.") from None

    image.thumbnail((MAX_SIDE, MAX_SIDE))
    return image


def cleanup_legacy_uploads(directory):
    """Remove old app-generated JPEG uploads left by releases before temporary OCR."""
    root = Path(directory)
    if not root.is_dir():
        return

    for current, dirs, files in os.walk(root, topdown=False):
        for name in files:
            if LEGACY_UPLOAD_NAME.fullmatch(name):
                try:
                    (Path(current) / name).unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    raise RuntimeError(
                        "Could not remove a legacy assignment image; refusing to start."
                    ) from None
        for name in dirs:
            try:
                (Path(current) / name).rmdir()
            except OSError:
                pass

    try:
        root.rmdir()
    except OSError:
        pass
