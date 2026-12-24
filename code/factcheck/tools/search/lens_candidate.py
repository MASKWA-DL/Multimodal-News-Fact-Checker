"""Compare one Lens candidate with the query, separately from source quality."""
import re
from io import BytesIO
from urllib.parse import urljoin, urlsplit

import cv2
import requests
from PIL import Image, ImageOps

from factcheck.utils.image_match import compare_images
from factcheck.utils.photo_alignment import align_photos
from .source_filter import checked_get, ExcludedSource


MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 16_000_000


def _candidate(item, page_url, markdown):
    if item.get("imageUrl"):
        return "lens", item["imageUrl"]
    # A page illustration need not be the one indexed by Lens.
    for path in re.findall(r"!\[[^\]\n]*\]\(([^\s)]+)", markdown):
        url = urljoin(page_url, path)
        if urlsplit(url).hostname == urlsplit(page_url).hostname:
            return "page", url
    return "thumbnail", item.get("thumbnailUrl") or item.get("thumbnail")


def _download(url):
    with checked_get(url, public_only=True, stream=True, timeout=(3, 5)) as response:
        response.raise_for_status()
        if int(response.headers.get("Content-Length", 0)) > MAX_BYTES:
            raise ValueError("oversized image")
        data = bytearray()
        for chunk in response.iter_content(64 * 1024):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError("oversized image")
        return bytes(data)


def compare_candidate(query, item, page_url, markdown):
    result = {"status": "unverified"}
    if query.image is None:
        return result
    try:
        kind, url = _candidate(item, page_url, markdown)
    except ValueError:
        return result
    thumbnail = item.get("thumbnailUrl") or item.get("thumbnail")
    candidates = [(kind, url)]
    if thumbnail and thumbnail != url:
        candidates.append(("thumbnail", thumbnail))
    for kind, url in candidates:
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            continue
        try:
            result = compare_photo(query.image.path_to_file, _download(url), kind, url)
        except ExcludedSource:
            return result  # No fallback around a policy exclusion.
        except (requests.RequestException, OSError, ValueError):
            continue
        if result["status"] != "unverified":
            break
    return result


def compare_article_photos(image, candidates):
    """Compare only downloaded figures and scope a caption to its own matched figure."""
    checked = []
    for url, caption in candidates[:2]:
        try:
            item = compare_photo(image.path_to_file, _download(url), "page", url)
        except (ExcludedSource, requests.RequestException, OSError, ValueError):
            continue
        if item["status"] in {"aligned", "pixel_equal"}:
            if caption:
                item["figure_caption"] = caption
            return item
        checked.append(item)
    # A missing match cannot rule out the rest of the publisher's gallery.
    return max(checked, default={"status": "unverified"},
               key=lambda c: {"similar": 2, "no_match": 1}.get(c["status"], 0))


def compare_photo(path, data, kind, url):
    """Check the specific downloaded candidate, never the rest of the page."""
    result = {"status": "unverified"}
    try:
        with Image.open(BytesIO(data)) as candidate, Image.open(path) as original:
            for image in (candidate, original):
                if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
                    return result
            # Local previews have already been re-encoded and can only support
            # an alignment. A low dHash distance cannot prove pixel identity.
            identical = (kind != "preview" and candidate.size == original.size and
                         ImageOps.exif_transpose(candidate).convert("RGBA") ==
                         ImageOps.exif_transpose(original).convert("RGBA"))
            alignment = None if identical else align_photos(original, candidate)
        scores = compare_images(path, data)
        if "reason" in scores:
            return result
        similar = scores.pop("same")
        if alignment:
            return dict(status="aligned", candidate=kind, url=url, **alignment, **scores)
        status = "pixel_equal" if identical else "similar" if similar else "no_match"
        return dict(status=status, candidate=kind, url=url, **scores)
    except (OSError, ValueError, SyntaxError, cv2.error, Image.DecompressionBombError):
        # A failed comparison says nothing about the remaining page or its text.
        return result
