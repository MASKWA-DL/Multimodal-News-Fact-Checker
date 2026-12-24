# Copyright 2024 Google LLC


"""Class for querying the Google Serper API."""

import time
from datetime import datetime
from io import BytesIO
from typing import Any, Optional, Literal

import requests
from PIL import Image as PillowImage

from config.globals import api_keys
from factcheck.common import logger, Image
from factcheck.common.misc import Query, WebSource, TextQuery
from factcheck.utils.parsing import strip_media_refs
from factcheck.tools.search.remote_search_api import RemoteSearchAPI, scrape, is_unsupported_site
from .source_filter import ExcludedSource, check_content, check_url, checked_get
from .common import SearchResult
from .google_vision_api import get_base_domain

_SERPER_URL = 'https://google.serper.dev'
NO_RESULT_MSG = 'No good Google Search result was found'


class SerperAPI(RemoteSearchAPI):
    """Class for querying the Google Serper API."""
    name = "google"
    cache_version = "v3"  # Text and figures now come from the selected article.

    def __init__(self,
                 gl: str = 'us',
                 hl: str = 'en',
                 tbs: Optional[str] = None,
                 search_type: Literal['news', 'search', 'places', 'images'] = 'search',
                 **kwargs):
        super().__init__(**kwargs)
        self.serper_api_key = api_keys["serper_api_key"]
        self.gl = gl
        self.hl = hl
        self.tbs = tbs
        self.search_type = search_type
        self.result_key_for_type = {
            'news': 'news',
            'places': 'places',
            'images': 'images',
            'search': 'organic',
        }

    def _call_api(self, query: TextQuery) -> SearchResult:
        """Run query through GoogleSearch and parse result."""
        assert self.serper_api_key, 'Missing serper_api_key.'
        assert query, 'Searching Google with empty query'

        if query.end_date is not None:
            end_date = query.end_date.strftime('%m/%d/%Y')
            tbs = f"cdr:1,cd_min:1/1/1900,cd_max:{end_date}"
        else:
            tbs = self.tbs

        output = self._call_serper_api(
            query.text,
            gl=self.gl,
            hl=self.hl,
            tbs=tbs,
            search_type=query.search_type,
        )
        web_sources = self._parse_results(output, query)
        # An empty payload means every request attempt failed, which differs from a
        # successful search without hits.
        return SearchResult(web_sources, failed=not bool(output))

    def _call_serper_api(
            self,
            search_term: str,
            search_type: str = 'search',
            max_retries: int = 3,
            **kwargs: Any,
    ) -> dict[Any, Any]:
        """Run query through Google Serper."""
        headers = {
            'X-API-KEY': self.serper_api_key or '',
            'Content-Type': 'application/json',
        }
        params = {
            'q': search_term,
            **{key: value for key, value in kwargs.items() if value is not None},
        }
        for attempt in range(1, max_retries + 1):
            try:
                response = requests.post(
                    f'{_SERPER_URL}/{search_type}', headers=headers, params=params, timeout=(5, 15),
                )
            except requests.exceptions.Timeout:
                if attempt == max_retries:
                    raise
                logger.warning(f"Serper request timed out. Retrying ({attempt}/{max_retries}).")
                time.sleep(attempt)
                continue
            if response.status_code == 400 and response.json().get("message") == "Not enough credits":
                raise RuntimeError("No Serper API credits left anymore! Please recharge the Serper account.")
            if response.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                time.sleep(attempt)
                continue
            response.raise_for_status()
            return response.json()
        raise ValueError("At least one Serper request attempt is required.")

    def _parse_results(self, response: dict[Any, Any], query: Query) -> list[WebSource]:
        """Parse results from API response."""

        snippets = []
        if response.get('answerBox'):
            answer_box = response.get('answerBox', {})
            answer = answer_box.get('answer')
            snippet = answer_box.get('snippet')
            snippet_highlighted = answer_box.get('snippetHighlighted')

            if answer and isinstance(answer, str):
                snippets.append(answer)
            if snippet and isinstance(snippet, str):
                snippets.append(snippet.replace('\n', ' '))
            if snippet_highlighted:
                snippets.append(snippet_highlighted)

        if response.get('knowledgeGraph'):
            kg = response.get('knowledgeGraph', {})
            title = kg.get('title')
            entity_type = kg.get('type')
            description = kg.get('description')

            if entity_type:
                snippets.append(f'{title}: {entity_type}.')

            if description:
                snippets.append(description)

            for attribute, value in kg.get('attributes', {}).items():
                snippets.append(f'{title} {attribute}: {value}.')

        results = []
        result_key = self.result_key_for_type[query.search_type]
        filtered_results = filter_unique_results_by_domain(response.get(result_key) or [])
        if result_key in response:
            for i, result in enumerate(filtered_results):
                limit = query.limit or self.max_search_results
                if len(results) >= limit:  # somehow the num param does not restrict requests.post image search results
                    break
                text = strip_media_refs(result.get("snippet") or "")
                url = result.get("link", "")
                if is_unsupported_site(url):
                    logger.log(f"Skipping unsupported website: {url}")
                    continue

                image_url = result.get("imageUrl", "")
                title = strip_media_refs(result.get('title') or "")
                images = []

                try:
                    check_url(url)
                    check_content(url, f"{title}\n{text}")
                    if result_key == "images" and image_url:
                        check_url(image_url)
                    if result_key == "organic":
                        article = scrape(url=url)
                        if not article:
                            continue
                        url = getattr(article, "source_url", url)
                        images = getattr(article, "downloaded_images", [])
                        text = str(article)

                    elif result_key == "images":
                        # Serper often supplies just a title and a picture. Retrieve
                        # the publisher's text independently of the image download.
                        article = scrape(url=url)
                        if article:
                            url = getattr(article, "source_url", url)
                            text = strip_media_refs(str(article))[:4000] or text
                        if image_url:
                            try:
                                image_response = checked_get(image_url, timeout=10)
                                image_response.raise_for_status()
                                with PillowImage.open(BytesIO(image_response.content)) as picture:
                                    picture.thumbnail((1280, 1280))
                                    image = Image(pillow_image=picture.convert("RGB"))
                                images = [image]
                            except (requests.RequestException, OSError, ValueError, PillowImage.DecompressionBombError) as e:
                                logger.warning(f"Failed to download or open image: {type(e).__name__}")
                except ExcludedSource as error:
                    self.record_exclusion(result["link"], error)
                    continue

                try:
                    result_date = datetime.strptime(result['date'], "%b %d, %Y").date()
                except (ValueError, KeyError, TypeError):
                    result_date = None
                source = WebSource(url=url, title=title, content=[*images, text],
                                   query=query, rank=i, date=result_date)
                if result_key == "images" and images:
                    source.candidate_url = image_url
                if result_key == "organic":
                    source.article_photos = getattr(article, "article_photos", ())
                results.append(source)

        return results


def filter_unique_results_by_domain(results):
    """
    Filters the results to ensure only one result per website base domain is included
    (e.g., 'facebook.com' regardless of subdomain).

    Args:
        results (list): List of result dictionaries from the search result.

    Returns:
        list: Filtered list of unique results by domain.
    """
    unique_domains = set()
    filtered_results = []

    for result in results:
        url = result.get("link", "")  # Extract URL from the result dictionary
        if not url:
            continue  # Skip if no URL is found

        base_domain = get_base_domain(url)

        # Add the result if we haven't seen this domain before
        if base_domain not in unique_domains:
            unique_domains.add(base_domain)
            filtered_results.append(result)

    return filtered_results
