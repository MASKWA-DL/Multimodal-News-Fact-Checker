"""Offline coverage for binary documents and pathological page sizes."""
import subprocess
import unittest
from unittest.mock import patch

import pymupdf
import requests

from factcheck.common.misc import WebSource
from factcheck.tools.search import remote_search_api as remote
from factcheck.tools.search.common import SearchResult
from factcheck.tools.search.source_filter import ExcludedSource

URL = "https://example.org/weather"
BODY = "A local weather station observed no snow at the mountain pass on Thursday."


def response(content, mime):
    page = requests.Response()
    page.status_code = 200
    page.url = URL
    page.headers["Content-Type"] = mime
    page._content = content
    page._content_consumed = True
    return page


def pdf(text):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_textbox((50, 50, 450, 700), text)
        return doc.tobytes()


class ScrapeDocumentsTest(unittest.TestCase):
    def scrape(self, data, mime):
        with patch.object(remote, "_firecrawl_is_running", return_value=False), \
                patch.object(remote, "checked_get", return_value=response(data, mime)) as fetch:
            result = remote.scrape(URL)
            self.assertTrue(fetch.call_args.kwargs["stream"])
            return result

    def test_pdf_magic_without_file_extension(self):
        for mime in ["application/pdf; charset=binary", "text/html", "application/octet-stream"]:
            with self.subTest(mime=mime):
                doc = self.scrape(pdf(BODY + " <image:42>"), mime)
                self.assertEqual(doc.source_url, URL)
                self.assertIn("weather station", doc.text)
                self.assertNotIn("%PDF", doc.text)
                self.assertNotIn("<image:", doc.text)

    def test_pdf_content_filter_applies(self):
        with self.assertRaises(ExcludedSource):
            self.scrape(pdf("Originally published by Snopes. " + BODY), "application/pdf")

    def test_reject_binary_invalid_scanned_or_timed_out(self):
        with patch.object(remote, "BeautifulSoup", side_effect=AssertionError) as parser:
            self.assertIsNone(self.scrape(b"%PDF-1.7\n" + b"-" * 2_759_223, "text/html"))
            self.assertIsNone(self.scrape(pdf(""), "application/pdf"))
            self.assertIsNone(self.scrape(b"binary" * 100, "image/png"))
            with patch.object(remote.subprocess, "run", side_effect=subprocess.TimeoutExpired("pdf", 6)):
                self.assertIsNone(self.scrape(pdf(BODY), "application/pdf"))
            parser.assert_not_called()

    def test_download_cap_applies_with_or_without_header(self):
        with patch.object(remote, "MAX_PAGE_BYTES", 64):
            page = response(b"A" * 128, "text/html")
            self.assertEqual(remote._read_page(page), b"")
            page.headers["Content-Length"] = "128"
            with patch.object(page, "iter_content") as stream:
                self.assertEqual(remote._read_page(page), b"")
                stream.assert_not_called()

    def test_skip_noise_preserve_article_and_filter_late_markers(self):
        article = "<article><script>script secret</script>" + "-" * 10000 + " " + BODY * 20 + "</article>"
        doc = self.scrape(article.encode(), "text/html")
        self.assertIn("weather station", doc.text)
        self.assertNotIn("script secret", doc.text)
        self.assertNotIn("-" * 32, doc.text)
        self.assertEqual(remote.postprocess_scraped("公路积雪。" * 700), "公路积雪。" * 700)
        with self.assertRaises(ExcludedSource):
            self.scrape((BODY * 1000 + " Originally published by Snopes.").encode(), "text/html")

    def test_old_cache_cannot_reintroduce_pdf_binary(self):
        api = remote.RemoteSearchAPI.__new__(remote.RemoteSearchAPI)
        page = WebSource(BODY * 1000, URL)
        result = api._screen(SearchResult([WebSource("%PDF-1.7\nbinary", URL), page]))
        self.assertEqual(len(result.sources), 1)
        self.assertEqual(len(result.sources[0].text), remote.MAX_PAGE_CHARS)
        self.assertEqual(page.text, BODY * 1000)
