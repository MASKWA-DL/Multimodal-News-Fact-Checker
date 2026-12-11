"""Perceptual comparison of two images (independent of file name, size and format).

A single difference hash is not enough: images with a flat colour (e.g. a solid red
and a solid blue square) produce the same hash, because no neighbouring pixel pair
differs. The comparison therefore combines structure (dHash) with colour and aspect
ratio, which keeps re-encoded copies of one picture similar while separating pictures
that merely share a layout.
"""
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image as PillowImage

# Tolerant enough for re-encoding, strict enough that unrelated pictures differ.
MAX_HASH_DISTANCE = 8
MAX_MEAN_COLOR_DIFF = 24.0   # average absolute difference per RGB channel (0-255)
MAX_ASPECT_RATIO_DIFF = 0.12


def _open(source):
    if isinstance(source, (bytes, bytearray)):
        source = BytesIO(source)
    elif isinstance(source, (str, Path)):
        source = Path(source)
    return PillowImage.open(source)


def _gray_array(source) -> np.ndarray | None:
    try:
        with _open(source) as image:
            image = image.convert("L").resize((9, 8), PillowImage.Resampling.LANCZOS)
            return np.asarray(image, dtype=np.int16)
    except Exception:
        return None


def _rgb_array(source) -> np.ndarray | None:
    try:
        with _open(source) as image:
            image = image.convert("RGB").resize((8, 8), PillowImage.Resampling.LANCZOS)
            return np.asarray(image, dtype=np.float32)
    except Exception:
        return None


def _aspect_ratio(source) -> float | None:
    try:
        with _open(source) as image:
            width, height = image.size
            return width / height if height else None
    except Exception:
        return None


def dhash(source) -> int | None:
    """Returns a 64-bit difference hash of the given image, or None if unreadable."""
    array = _gray_array(source)
    if array is None:
        return None
    bits = (array[:, 1:] > array[:, :-1]).flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return value


def hamming_distance(left: int, right: int) -> int:
    """Number of differing bits between two hashes."""
    return bin(left ^ right).count("1")


def compare_images(source_a, source_b) -> dict:
    """Compares two images and explains the verdict.

    Returns a dict with ``same`` plus the individual measurements, so callers can log
    why a published image was accepted or rejected.
    """
    hash_a, hash_b = dhash(source_a), dhash(source_b)
    if hash_a is None or hash_b is None:
        return {"same": False, "reason": "unreadable_image"}

    distance = hamming_distance(hash_a, hash_b)

    rgb_a, rgb_b = _rgb_array(source_a), _rgb_array(source_b)
    if rgb_a is None or rgb_b is None:
        return {"same": False, "reason": "unreadable_image"}

    color_diff = float(np.abs(rgb_a - rgb_b).mean())

    ratio_a, ratio_b = _aspect_ratio(source_a), _aspect_ratio(source_b)
    aspect_diff = abs(ratio_a - ratio_b) / max(ratio_a, ratio_b) if ratio_a and ratio_b else 1.0

    same = (distance <= MAX_HASH_DISTANCE
            and color_diff <= MAX_MEAN_COLOR_DIFF
            and aspect_diff <= MAX_ASPECT_RATIO_DIFF)

    return {
        "same": same,
        "hash_distance": distance,
        "mean_color_diff": round(color_diff, 1),
        "aspect_ratio_diff": round(aspect_diff, 3),
    }


def is_same_image(source_a, source_b) -> bool:
    """True if both images look like the same picture (tolerates re-encoding)."""
    return compare_images(source_a, source_b)["same"]
