"""Stable identifier for a fact-check sample."""
import hashlib
import re
from pathlib import Path

MEDIA_REF_PATTERN = re.compile(r"<(?:image|video|audio):[0-9]+>")


def normalize_media_refs(text: str) -> str:
    """Replaces internal media ids with position-based placeholders.

    The registry assigns ids in insertion order, so the same input can carry
    ``<image:1>`` in one run and ``<image:2>`` in another. The position of a
    reference inside the input is stable, its id is not.
    """
    counter = 0

    def _replace(match):
        nonlocal counter
        counter += 1
        return f"<media:{counter}>"

    return MEDIA_REF_PATTERN.sub(_replace, text or "")


def compute_sample_id(text: str, image_paths=()) -> str:
    """Returns a short, stable identifier for one sample.

    The identifier depends only on the claim text (with media ids normalized to their
    position) and the bytes of the referenced images, so the same input keeps the same
    id across runs, directories, machines and registry ordering.
    """
    digest = hashlib.sha256()
    digest.update(normalize_media_refs(text).strip().encode("utf-8"))
    for path in image_paths:
        try:
            digest.update(Path(path).read_bytes())
        except OSError:
            digest.update(Path(path).name.encode("utf-8"))
    return digest.hexdigest()[:12]
