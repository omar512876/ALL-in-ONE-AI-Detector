"""Safe handling of photos uploaded from a phone or webcam."""
import os
import uuid

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_SIDE = 2000
MAX_PIXELS = 40_000_000  # refuse huge-but-small-on-disk images before decoding them
MAX_PAGES_PER_STUDENT = 15


class ImageRejected(ValueError):
    """Raised with a message that is safe to show to the teacher."""


def save_page_image(file_storage, dest_dir):
    """Validate, rotate (EXIF), shrink and store as JPEG. Returns the new file name."""
    stream = file_storage.stream
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if size == 0:
        raise ImageRejected("One of the files was empty.")
    if size > MAX_FILE_BYTES:
        raise ImageRejected("A photo is larger than 12 MB. Retake it at a lower resolution.")

    try:
        image = Image.open(stream)
        if image.format not in ALLOWED_FORMATS:
            raise ImageRejected("Only JPEG, PNG or WebP photos are supported.")
        if image.width * image.height > MAX_PIXELS:
            raise ImageRejected("That photo has too many pixels. Retake it at a lower resolution.")
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ImageRejected("A file could not be read as a photo.") from None

    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE))

    os.makedirs(dest_dir, exist_ok=True)
    name = f"{uuid.uuid4().hex}.jpg"
    image.save(os.path.join(dest_dir, name), "JPEG", quality=85)
    return name
