"""Reverse image search through Serper's Google Lens endpoint."""
import hashlib
import time
from pathlib import Path

import requests
import yaml

from config.globals import api_keys
from factcheck.common import logger
from factcheck.common.misc import ImageQuery, WebSource
from factcheck.tools.search.common import ReverseSearchResult
from factcheck.tools.search.remote_search_api import RemoteSearchAPI, scrape
from factcheck.utils.image_match import compare_images

IMAGE_HOST_CONFIG_PATH = Path("config/image_host.yaml")
SERPER_LENS_ENDPOINT = "https://google.serper.dev/lens"


class SerperLensAPI(RemoteSearchAPI):
    """Reverse image search via Google Lens, served by Serper.

    Serper only accepts publicly reachable image URLs, so a local image is mapped to
    its copy in the image host repository configured in ``config/image_host.yaml``.
    When the image is not published there, the search is skipped with a warning
    instead of breaking the fact-check.
    """
    name = "serper_lens"

    def __init__(self, activate_cache: bool = True, timeout: int = 90, **kwargs):
        super().__init__(activate_cache=activate_cache, **kwargs)
        if not api_keys.get("serper_api_key"):
            raise ValueError("No Serper API key provided. Add it to config/api_keys.yaml")
        self.api_key = api_keys["serper_api_key"]
        self.timeout = timeout
        self.public_base_url = self._load_public_base_url()
        self._verified: dict[tuple[str, str], bool] = {}

    @staticmethod
    def _load_public_base_url() -> str | None:
        if not IMAGE_HOST_CONFIG_PATH.exists():
            logger.warning(f"{IMAGE_HOST_CONFIG_PATH} not found. Reverse image search will be skipped.")
            return None
        try:
            config = yaml.safe_load(IMAGE_HOST_CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except Exception as e:
            logger.warning(f"Could not read {IMAGE_HOST_CONFIG_PATH}: {e}")
            return None
        base = str(config.get("base_url") or "").strip()
        if not base:
            return None
        return base if base.endswith("/") else base + "/"

    def _resolve_public_url(self, image) -> str | None:
        """Returns the public URL of the given image, or None if it is not published.

        The published copy may use a different but equivalent extension (e.g. the
        local file is a .webp while the repository holds a .jpg), so alternatives
        are probed as well.

        A reachable URL only proves that *a* file exists there, not that it is the
        image being checked. The published copy is therefore downloaded once and
        compared visually with the local file; a same-named but different picture is
        rejected instead of silently used."""
        if not self.public_base_url:
            return None

        candidates = [image.path_to_file.name]
        for suffix in (".jpg", ".jpeg", ".png"):
            alternative = image.path_to_file.with_suffix(suffix).name
            if alternative not in candidates:
                candidates.append(alternative)

        for name in candidates:
            url = self.public_base_url + name
            if self._is_verified(image.path_to_file, url):
                return url

        logger.warning(f"Image not published to the image host: {candidates}")
        return None

    @staticmethod
    def _content_digest(path) -> str | None:
        """SHA-256 of the file content, or None if it cannot be read."""
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return None

    def _is_verified(self, local_path, url: str) -> bool:
        """True if the URL is reachable and shows the same picture as the local file.

        The cache key is the local file's *content digest* plus the URL, so a replaced
        file is re-checked even when its path, size and modification time stay identical.
        The cache only lives as long as this search API instance, i.e. one run."""
        local_path = Path(local_path)
        key = (str(local_path), self._content_digest(local_path), url)
        cached = self._verified.get(key)
        if cached is not None:
            return cached

        try:
            head = requests.head(url, timeout=20, allow_redirects=True)
        except requests.RequestException as e:
            logger.warning(f"Could not reach the image host: {e}")
            return False
        if head.status_code != 200:
            return False

        try:
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            published = response.content
        except requests.RequestException as e:
            logger.warning(f"Could not download the published image: {e}")
            return False

        comparison = compare_images(local_path, published)
        if not comparison["same"]:
            logger.warning(f"The published file does not match the local image and is ignored: {url} "
                           f"({comparison})")
            self._verified[key] = False
            return False

        self._verified[key] = True
        return True

    def _call_api(self, query: ImageQuery) -> ReverseSearchResult:
        assert query.image, "An image is required for reverse image search."

        public_url = self._resolve_public_url(query.image)
        if public_url is None:
            logger.warning("Reverse image search skipped: no public URL available for this image.")
            return self._empty_result(query)

        payload = self._request(public_url, query)
        if payload is None:
            return self._empty_result(query)

        # The endpoint occasionally answers with an empty match set for a valid image;
        # one retry recovers most of those cases at the cost of a single extra call.
        if not (payload.get("organic") or []):
            logger.log("Reverse image search returned no matches; retrying once.")
            time.sleep(2)
            retry_payload = self._request(public_url, query)
            if retry_payload is not None:
                payload = retry_payload

        return self._parse_results(payload, query)

    def _request(self, public_url: str, query: ImageQuery) -> dict | None:
        header = {"X-API-KEY": self.api_key, "Content-Type": "application/json"}
        try:
            response = requests.post(SERPER_LENS_ENDPOINT,
                                     headers=header,
                                     json={"url": public_url, "num": query.limit},
                                     timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.warning(f"Serper Lens request failed: {e}")
            return None

    @staticmethod
    def _empty_result(query: ImageQuery) -> ReverseSearchResult:
        return ReverseSearchResult(sources=[], entities={}, best_guess_labels=[])

    def _parse_results(self, payload: dict, query: ImageQuery) -> ReverseSearchResult:
        limit = query.limit or 10
        items = (payload.get("organic", []) or [])[:limit]

        sources = []
        for item in items:
            url = item.get("link") or item.get("url")
            if not url:
                continue
            title = item.get("title") or "Image match"
            summary_text = item.get("snippet") or item.get("description") or ""
            scraped = scrape(url)
            content = str(scraped) if scraped else summary_text or title
            sources.append(WebSource(url=url,
                                     title=title,
                                     content=content,
                                     query=query,
                                     rank=len(sources) + 1))

        logger.log(f"Reverse image search returned {len(sources)} source(s).")
        return ReverseSearchResult(sources=sources, entities={}, best_guess_labels=[])
