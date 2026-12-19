"""Offline coverage for image evidence and bounded Serper retries."""
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from PIL import Image as PillowImage

from factcheck.common import medium
from factcheck.common.misc import TextQuery
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.tools.search.common import SearchResult
from factcheck.tools.search.query_serper import SerperAPI
from factcheck.utils.parsing import strip_media_refs


class ImageSearchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for target, value in [
            ("factcheck.common.medium.temp_dir", root),
            ("factcheck.tools.search.remote_search_api.temp_dir", root),
            ("factcheck.common.medium.MediaRegistry.db_location", root / "registry.db"),
        ]:
            override = patch(target, value)
            override.start()
            self.addCleanup(override.stop)
        registry = medium.MediaRegistry()
        self.addCleanup(registry.conn.close)
        local = patch.object(medium, "media_registry", registry)
        local.start()
        self.addCleanup(local.stop)
        self.api = SerperAPI()
        self.api.serper_api_key = "offline-test"
        self.query = TextQuery(text="snow", search_type="images", limit=1)
        self.result = {"images": [{"link": "https://example.org/photo", "title": "Snow in the desert",
                                   "imageUrl": "https://example.org/photo.png"}]}
        self.article = "The photographer published this photograph of snow in the desert on 19 December 2016."

    def parse(self, article, image):
        with patch("factcheck.tools.search.query_serper.scrape", return_value=article), \
                patch("factcheck.tools.search.query_serper.requests.get", return_value=image):
            return self.api._parse_results(self.result, self.query)[0]

    def test_windows_filename_and_article_survive_image_search(self):
        buffer = BytesIO()
        PillowImage.new("RGBA", (64, 32)).save(buffer, "PNG")
        source = self.parse(self.article, Mock(content=buffer.getvalue()))
        self.assertEqual(strip_media_refs(source.text), self.article)
        self.assertEqual(source.title, "Snow in the desert")
        image, = source.images
        self.assertRegex(image.path_to_file.name, r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d-\d{6}\.jpg$")
        with PillowImage.open(image.path_to_file) as saved:
            self.assertEqual(saved.size, (64, 32))
        self.assertIsNone(EvidenceChecker._traceability_problem(source))

    def test_image_and_title_cannot_replace_body(self):
        self.result["images"][0].update(title="a" * 100, snippet="s" * 35)
        buffer = BytesIO()
        PillowImage.new("RGB", (8, 8)).save(buffer, "PNG")
        source = self.parse(None, Mock(content=buffer.getvalue()))
        self.assertGreater(len(source.text), 40)
        self.assertIsNotNone(EvidenceChecker._traceability_problem(source))

    def test_bad_image_preserves_article_and_empty_cache_refetches(self):
        source = self.parse(self.article, Mock(content=b"not an image"))
        self.assertEqual(source.text, self.article)
        self.assertFalse(source.images)
        old = self.parse(None, Mock(content=b"bad image"))
        self.api.cache[self.query] = SearchResult([old])
        with patch.object(self.api, "_call_api", return_value=SearchResult([source])) as call:
            self.assertEqual(self.api.search(self.query).sources[0].text, self.article)
            call.assert_called_once()
            self.assertEqual(self.api.search(self.query).sources[0].text, self.article)
            self.assertEqual(self.api.cache_hit, 1)

    @patch("factcheck.tools.search.query_serper.time.sleep")
    @patch("factcheck.tools.search.query_serper.requests.post", side_effect=requests.Timeout)
    def test_timeout_does_not_retry_indefinitely(self, post, sleep):
        with self.assertRaises(requests.Timeout):
            self.api._call_serper_api("test")
        self.assertEqual(post.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    @patch("factcheck.tools.search.query_serper.requests.post")
    def test_no_retries_for_authorization_error(self, post):
        post.return_value.status_code = 403
        post.return_value.raise_for_status.side_effect = requests.HTTPError
        with self.assertRaises(requests.HTTPError):
            self.api._call_serper_api("test")
        post.assert_called_once()
