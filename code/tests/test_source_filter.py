"""No paid services. Regression coverage for redirect and snippet leakage."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from config.globals import api_keys
from factcheck.common import Label
from factcheck.fact_checker import FactChecker
from factcheck.common.misc import ImageQuery, TextQuery, WebSource
from factcheck.tools.search import remote_search_api as remote
from factcheck.tools.search.common import SearchResult, WebSearch
from factcheck.tools.search.searcher import Searcher
from factcheck.tools.search.query_serper import SerperAPI
from factcheck.tools.search.serper_lens import SerperLensAPI
from factcheck.tools.search.source_filter import (
    ExcludedSource, check_url, checked_get, is_fact_checking_site, is_redirector,
)

WRAPPER = "https://www.google.com/goto?url=opaque&gsessionid=private"
BLOCKED = "https://www.snopes.com/fact-check/snow/"
NEWS = "https://news.example.org/weather"
ARTICLE = "The snow covered the sand dunes near the town of Ain Sefra. " * 12


def response(url, location=None, html=ARTICLE):
    r = requests.Response()
    r.url = url
    r.status_code = 302 if location else 200
    if location:
        r.headers["Location"] = location
    r._content = html.encode()
    r._content_consumed = True
    return r


class SourceFilterTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.log = self.root / "events.jsonl"
        for override in (patch.object(remote, "temp_dir", self.root),
                         patch.object(remote, "_firecrawl_is_running", return_value=False),
                         patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(self.log))):
            override.start()
            self.addCleanup(override.stop)
        self.api = SerperAPI()
        self.query = TextQuery(text="snow", limit=3)

    def test_regional_google_redirects_are_checked_before_fetch_and_on_cache_hits(self):
        for host in ("www.google.co.uk", "google.de", "www.google.com.hk", "google.co.jp",
                     "google.cat", "WWW.GOOGLE.CAT."):
            with self.subTest(host=host):
                wrapper = f"https://{host}/url?q=https%3A%2F%2Fwww.snopes.com%2Ffact-check%2Fx"
                with self.assertRaises(ExcludedSource) as caught:
                    check_url(wrapper)
                self.assertEqual(caught.exception.url, "https://www.snopes.com/fact-check/x")
                cached = SearchResult([WebSource(ARTICLE, wrapper, "cached"), WebSource(ARTICLE, NEWS, "news")])
                self.assertEqual([s.url for s in self.api._screen(cached).sources], [NEWS])
                with self.assertRaises(ExcludedSource):
                    check_url(f"https://{host}/imgres?url=opaque", final=True)
        for host in ("notgoogle.co.uk", "google.co.uk.example.org", "google.example.com",
                     "google.io", "www.google.io", "google.cat.example.org"):
            url = f"https://{host}/url?q=test"
            self.assertFalse(is_redirector(url), host)
            check_url(url, final=True)

    def test_domain_and_news_section_boundaries(self):
        for url in (BLOCKED, "https://Sub.SNoPes.com.:443/abc", "https://FACTCHECK.AFP.COM/news",
                    "https://www.reuters.com/%66act-check/snow", "https://apnews.com/apfactcheck"):
            self.assertTrue(is_fact_checking_site(url), url)
        for url in (NEWS, "https://notsnopes.com/story", "https://snopes.com.example.org/",
                    "https://www.reuters.com/world/article", NEWS + "?ref=snopes.com"):
            self.assertFalse(is_fact_checking_site(url), url)

    @patch.object(requests, "get")
    def test_google_redirect_never_fetches_checker_or_uses_snippet(self, get):
        get.return_value = response(WRAPPER, BLOCKED)
        items = [{"link": WRAPPER, "snippet": "A prewritten answer", "imageUrl": NEWS + ".jpg"}]
        for key, kind in (("organic", "search"), ("images", "images")):
            result = self.api._parse_results({key: items}, TextQuery(text="snow", search_type=kind))
            self.assertEqual(result, [])
        with patch.dict(api_keys, serper_api_key="offline"):
            lens = SerperLensAPI()
        self.assertFalse(lens._parse_results({"organic": items}, ImageQuery()).sources)
        self.assertEqual(get.call_count, 3)
        for call in get.call_args_list:
            self.assertEqual(call.args[0], WRAPPER)
            self.assertFalse(call.kwargs["allow_redirects"])
        events = self.log.read_text("utf8")
        self.assertNotIn("private", events)
        self.assertNotIn("prewritten", events)
        self.assertEqual([json.loads(e)["target"] for e in events.splitlines()], [BLOCKED] * 3)

    @patch.object(requests, "get")
    def test_normal_redirect_records_landing_page(self, get):
        get.side_effect = [response(WRAPPER, "/next"), response("https://www.google.com/next", NEWS),
                           response(NEWS)]
        result = self.api._parse_results({"organic": [{"link": WRAPPER}]}, self.query)
        self.assertEqual([s.url for s in result], [NEWS])
        self.assertIn("Ain Sefra", result[0].text)

    @patch.object(requests, "get")
    def test_direct_nested_and_looping_redirects(self, get):
        with self.assertRaises(ExcludedSource):
            checked_get(BLOCKED)
        with self.assertRaises(ExcludedSource):
            checked_get("https://www.google.com/url?q=https%3A%2F%2Fsnopes.com%2Fanswer")
        get.assert_not_called()
        get.side_effect = [response(NEWS, "/next"), response(NEWS + "/next", "//snopes.com/answer")]
        with self.assertRaises(ExcludedSource):
            checked_get(NEWS)
        self.assertEqual(get.call_count, 2)
        get.side_effect = None
        get.return_value = response(NEWS, NEWS)
        with self.assertRaises(ExcludedSource):
            checked_get(NEWS)
        self.assertLessEqual(get.call_count, 8)

    @patch.object(requests, "get")
    def test_image_url_redirect_cannot_reintroduce_review(self, get):
        get.side_effect = [response(NEWS), response(NEWS + ".jpg", BLOCKED)]
        items = [{"link": NEWS, "imageUrl": NEWS + ".jpg", "snippet": ARTICLE}]
        result = self.api._parse_results({"images": items}, TextQuery(text="snow", search_type="images"))
        self.assertFalse(result)
        self.assertEqual(get.call_count, 2)

    @patch.object(requests, "get")
    def test_canonical_structured_and_syndicated_reviews(self, get):
        for marker in (f'<link rel="canonical" href="{BLOCKED}">',
                       '<script type="application/ld+json">{"@type":"ClaimReview"}</script>',
                       'Originally published by Snopes.'):
            get.return_value = response(NEWS, html=marker + ARTICLE)
            self.assertFalse(self.api._parse_results({"organic": [{"link": NEWS}]}, self.query))
        get.return_value = response(NEWS, html="A reference to Snopes in a discussion. " + ARTICLE)
        self.assertTrue(self.api._parse_results({"organic": [{"link": NEWS}]}, self.query))

    @patch.object(remote, "_firecrawl_is_running", return_value=True)
    @patch.object(requests, "post")
    def test_firecrawl_metadata_and_unconfirmed_destination(self, post, running):
        post.return_value = Mock(status_code=200)
        data = {"metadata": {"sourceURL": NEWS, "url": BLOCKED}, "markdown": ARTICLE}
        post.return_value.json.return_value = {"success": True, "data": data}
        with self.assertRaises(ExcludedSource):
            remote.scrape(NEWS)
        del data["metadata"]["url"]
        with patch.object(requests, "get", return_value=response(NEWS, BLOCKED)):
            with self.assertRaises(ExcludedSource):
                remote.scrape(NEWS)

    def test_cached_and_snippet_only_sources_are_checked(self):
        self.assertNotEqual(self.api.cache_file_name, "google_cache.pckl")
        self.api.cache[self.query] = SearchResult([WebSource(ARTICLE, WRAPPER),
                                                   WebSource(ARTICLE, BLOCKED),
                                                   WebSource("Snopes rated this claim false.", NEWS)])
        fresh = SearchResult([WebSource(ARTICLE, BLOCKED), WebSource(ARTICLE, NEWS)])
        with patch.object(self.api, "_call_api", return_value=fresh) as call:
            result = self.api.search(self.query)
            call.assert_called_once()
            self.assertEqual([s.url for s in result.sources], [NEWS])
            self.assertEqual(len(self.api.exclusions), 4)
            self.assertEqual([s.url for s in self.api.search(self.query).sources], [NEWS])
            self.assertEqual(call.call_count, 1)

    @patch.object(requests, "get")
    def test_filtered_answer_never_enters_model_or_report(self, get):
        prompts = []

        def answer(prompt, **kwargs):
            prompts.append(str(prompt))
            return {
                "PlanPrompt": {"actions": [WebSearch('"snow"')], "reasoning": ""},
                "SummarizeResultPrompt": "Snow fell near the town.",
                "DevelopPrompt": {"summary": "The article reports snow.", "scope": {
                    "level": "general", "predicate": "Snow fell", "pages": [
                        {"id": "1:1", "relation": "original", "shows": "direct", "ref": "1:1#1"}]}},
                "JudgePrompt": {"verdict": Label.SUPPORTED, "response": "Supported by the news report.",
                                "grounding": {"sources": ["1:1"], "finding": "The article reports snow.",
                                              "link": "independent"}},
                "SummarizeDocPrompt": "Snow fell near the town.",
            }[prompt.name]

        model = Mock(generate=Mock(side_effect=answer))
        searcher = Searcher(search_engine_config={"google": {}}, llm=model)
        checker = FactChecker(llm=model, tools=[searcher], max_iterations=1)
        items = [{"link": WRAPPER, "title": "FORBIDDEN_TITLE", "snippet": "FORBIDDEN_SNIPPET"},
                 {"link": NEWS, "title": "Weather report"}]
        get.side_effect = [response(WRAPPER, BLOCKED, "FORBIDDEN_BODY"), response(NEWS)]
        with patch.object(SerperAPI, "_call_serper_api", return_value={"organic": items}):
            searcher.search_apis["google"].serper_api_key = "offline"
            report, meta = checker.verify_claim(["Snow fell near the town."])
        self.assertEqual(report.verdict, Label.SUPPORTED)
        self.assertEqual([s["url"] for s in report.to_result()["evidence"]], [NEWS])
        self.assertIn(NEWS, "\n".join(prompts))
        for text in [*prompts, str(report)]:
            self.assertNotIn("FORBIDDEN", text)
            self.assertNotIn("snopes.com", text)
            self.assertNotIn("google.com/goto", text)
        filtered = meta["Statistics"]["Tools"]["searcher"]["Filtered sources"]
        self.assertEqual([entry["target"] for entry in filtered], [BLOCKED])
