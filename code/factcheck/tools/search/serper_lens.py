"""Reverse image search through Serper's Google Lens endpoint."""
import hashlib
import os
import time
from pathlib import Path

import requests
import yaml

from config.globals import api_keys
from factcheck.common import logger
from factcheck.common.events import emit
from factcheck.common.misc import ImageQuery, WebSource
from factcheck.temporary_host import HostingError, cleanup_pending, temporary_url
from factcheck.tools.search.common import ReverseSearchResult
from factcheck.tools.search.remote_search_api import RemoteSearchAPI, scrape
from factcheck.utils.image_match import compare_images
from .lens_candidate import compare_candidate
from .source_filter import ExcludedSource, check_content, check_url

IMAGE_HOST_CONFIG_PATH = Path("config/image_host.yaml")
SERPER_LENS_ENDPOINT = "https://google.serper.dev/lens"


class SerperLensAPI(RemoteSearchAPI):
    """Reverse image search via Google Lens, served by Serper.

    Use a verified existing repository image by default. Only the explicitly
    selected local image may be published as a temporary Release attachment.
    """
    name = "serper_lens"
    cache_version = "v4"  # Do not reuse pages reduced to a recommendation card.
    last_error: str | None = None
    last_kind: str | None = None   # "missing" | "mismatch" | "error"

    def __init__(self, activate_cache: bool = True, timeout: int = 90, temporary_image=None, **kwargs):
        super().__init__(activate_cache=activate_cache, **kwargs)
        cleanup_pending()
        self.temporary_image = temporary_image or os.environ.get("FACTCHECK_TEMP_IMAGE_PATH")
        if not api_keys.get("serper_api_key"):
            raise ValueError("No Serper API key provided. Add it to config/api_keys.yaml")
        self.api_key = api_keys["serper_api_key"]
        self.timeout = timeout
        self.public_base_url = self._load_public_base_url()
        self._verified: dict[tuple, bool] = {}
        self.last_error = None
        self.last_kind = None

    # ------------------------------------------------------------------ hosting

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

    @staticmethod
    def _content_digest(path) -> str | None:
        """SHA-256 of the file content, or None if it cannot be read."""
        try:
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except OSError:
            return None

    def _fail(self, kind: str, reason: str) -> bool:
        """Records why a candidate URL cannot be used and returns False.

        ``kind`` is one of "missing" (not published), "mismatch" (a different picture)
        or "error" (the host is unusable right now)."""
        self.last_kind = kind
        self.last_error = reason
        return False

    def _is_verified(self, local_path, url: str) -> bool:
        """True if the URL is reachable and shows the same picture as the local file.

        Only *positive* results are cached. Network errors, empty responses and decoding
        failures are transient, so caching them would keep a recovered host unusable for
        the rest of the run. The cache key includes the local file's content digest, so a
        replaced file is re-checked as well."""
        local_path = Path(local_path)
        key = (str(local_path), self._content_digest(local_path), url)
        if self._verified.get(key):
            return True

        try:
            head = requests.head(url, timeout=20, allow_redirects=True)
        except requests.RequestException as e:
            logger.warning(f"Could not reach the image host: {e}")
            return self._fail("error", f"图片仓库不可访问：{type(e).__name__}")

        if head.status_code != 200:
            if head.status_code == 404:
                return self._fail("missing", "图片未发布到图片仓库")
            # 403 / 429 / 5xx and any other status mean the host is not usable now.
            return self._fail("error", f"图片仓库返回 HTTP {head.status_code}")

        try:
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            published = response.content
        except requests.RequestException as e:
            logger.warning(f"Could not download the published image: {e}")
            return self._fail("error", f"图片仓库下载失败：{type(e).__name__}")

        if not published:
            return self._fail("error", "图片仓库返回空内容")

        comparison = compare_images(local_path, published)
        if comparison.get("reason") == "unreadable_image":
            # One of the two files cannot be decoded: a host-side problem, not a mismatch.
            return self._fail("error", "图片仓库返回的图片无法解码")
        if not comparison["same"]:
            logger.warning(f"The published file does not match the local image and is ignored: {url} "
                           f"({comparison})")
            return self._fail("mismatch", "已发布图片与本地图片不一致")

        self._verified[key] = True
        return True

    def _resolve_public_url(self, image) -> str | None:
        """Returns the public URL of the given image, or None if it cannot be used.

        All candidate extensions are probed and their outcomes kept, so the verdict does
        not depend on the order of the attempts: a real host error anywhere outranks a
        picture mismatch, which outranks "not published at all"."""
        self.last_error = None
        self.last_kind = None
        if not self.public_base_url:
            self._fail("error", "未配置图片仓库")
            return None

        candidates = [image.path_to_file.name]
        for suffix in (".jpg", ".jpeg", ".png"):
            alternative = image.path_to_file.with_suffix(suffix).name
            if alternative not in candidates:
                candidates.append(alternative)

        outcomes: list[tuple[str, str]] = []
        for name in candidates:
            url = self.public_base_url + name
            if self._is_verified(image.path_to_file, url):
                self.last_error, self.last_kind = None, None
                return url
            outcomes.append((self.last_kind or "missing", self.last_error or ""))

        for kind in ("error", "mismatch"):
            for outcome_kind, reason in outcomes:
                if outcome_kind == kind:
                    self.last_kind, self.last_error = kind, reason
                    logger.warning(f"Image not usable from the image host: {reason}")
                    return None

        self.last_kind = "missing"
        self.last_error = "图片未发布到图片仓库"
        logger.warning(f"Image not published to the image host: {candidates}")
        return None

    # ------------------------------------------------------------------- search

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
            logger.warning(f"Serper Lens request failed: {type(e).__name__}")
            return None

    def _call_api(self, query: ImageQuery) -> ReverseSearchResult:
        assert query.image, "An image is required for reverse image search."

        if self.temporary_image:
            if Path(self.temporary_image).resolve() != Path(query.image.path_to_file).resolve():
                result = self._empty_result(query)
                result.skip_reason = "仅允许临时托管本次指定的原始配图"
                return result
            try:
                with temporary_url(query.image, self._hosting_event) as url:
                    payload = self._lens_payload(url, query)
            except (HostingError, OSError) as exc:
                reason = str(exc) if isinstance(exc, HostingError) else "无法写入临时托管或清理记录"
                self._hosting_event("error", reason)
                return self._failed(query, reason)
            return self._finish(payload, query)

        public_url = self._resolve_public_url(query.image)
        if public_url is None:
            result = self._empty_result(query)
            reason = self.last_error or "图片未发布到图片仓库"
            # Failure and skip are mutually exclusive: a host problem is a tool failure,
            # an unpublished or mismatching image is a deliberate skip.
            if self.last_kind in ("missing", "mismatch"):
                result.skip_reason = reason
            else:
                result.failed = True
                result.host_error = reason
            logger.warning(f"Reverse image search skipped: {reason}")
            return result

        return self._finish(self._lens_payload(public_url, query), query)

    @staticmethod
    def _hosting_event(stage, message):
        emit("tool", "hosting", stage=stage, message=message)
        log = logger.warning if stage in ("error", "pending") else logger.log
        log(message)

    def _failed(self, query, reason):
        result = self._empty_result(query)
        result.failed = True
        result.host_error = reason
        return result

    def _lens_payload(self, public_url, query):
        payload = self._request(public_url, query)
        if not isinstance(payload, dict):
            return None

        # The endpoint occasionally answers with an empty match set for a valid image;
        # one retry recovers most of those cases at the cost of a single extra call.
        if not (payload.get("organic") or []):
            logger.log("Reverse image search returned no matches; retrying once.")
            time.sleep(2)
            retry_payload = self._request(public_url, query)
            if isinstance(retry_payload, dict):
                payload = retry_payload
        return payload

    def _finish(self, payload, query):
        if payload is None:
            return self._failed(query, "Serper Lens 请求失败")
        return self._parse_results(payload, query)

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
            title = item.get("title") or "Possible visual match"
            summary_text = item.get("snippet") or item.get("description") or ""
            try:
                check_url(url)
                check_content(url, f"{title}\n{summary_text}")
                scraped = scrape(url)
            except ExcludedSource as error:
                self.record_exclusion(url, error)
                continue
            url = getattr(scraped, "source_url", url)
            content = str(scraped) if scraped else summary_text or title
            source = WebSource(url=url, title=title,
                               content=[*getattr(scraped, "downloaded_images", []), content],
                               query=query, rank=len(sources) + 1)
            markdown = getattr(scraped, "page_markdown", str(scraped or ""))
            source.image_comparison = compare_candidate(query, item, url, markdown)
            sources.append(source)

        logger.log(f"Reverse image search returned {len(sources)} source(s).")
        return ReverseSearchResult(sources=sources, entities={}, best_guess_labels=[])
