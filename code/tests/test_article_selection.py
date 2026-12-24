"""News page selection is based on the document structure, independent of the claim."""
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
import requests

from factcheck.tools.search import remote_search_api as remote
from factcheck.common.misc import WebSource
from factcheck.modules.evidence_checker import EvidenceChecker, is_link_card
from factcheck.tools.search.common import SearchResult
from factcheck.tools.search.source_filter import ExcludedSource

LINK = "https://example.org/report"
STORY = "The museum describes the recovery of the statue and the later restoration. " * 10
PROMO = ('<article><a href="/other"><img src="/old.jpg" alt="Unrelated"></a>'
         '<h2><a href="/other">A different story with a long title about unrelated events</a></h2>'
         'By <a href="/authors">Reporter</a> June 3, 2017 <a href="/comments">23</a></article>')
FIGURE = ('<figure><img src="/statue.jpg">'
          '<figcaption>A photograph of the statue after it was returned to the museum.</figcaption></figure>')
CARD = ('[![photo](https://example.org/news.jpg)](https://example.org/other)\n\n'
        '[A headline for another story](https://example.org/other)\n'
        'By [Reporter](https://example.org/author) June 3, 2017')


def scrape(data):
    page = requests.Response()
    page.url = LINK
    page.status_code = 200
    page.headers["Content-Type"] = "text/html"
    page._content_consumed = True
    page._content = data.encode()
    with patch.object(remote, "_firecrawl_is_running", return_value=False), \
            patch.object(remote, "checked_get", return_value=page):
        return remote.scrape(LINK)


class ArticleSelectionTests(unittest.TestCase):
    def test_markdown_card_is_only_a_lead_but_keeps_its_visual_match(self):
        source = WebSource(CARD, LINK, title="An unrelated news result")
        source.image_comparison = {"status": "aligned"}
        result = SearchResult([source])
        quality = EvidenceChecker().check_result(result)
        self.assertEqual(quality.status, "low_weight")
        self.assertFalse(quality.source_verdicts[0].checks["article_body"])
        self.assertEqual(result.sources[0].image_comparison["status"], "aligned")
        self.assertTrue(result.sources[0].quality_low_weight)

    def test_linked_thumbnail_with_reporting_is_not_a_link_card(self):
        self.assertFalse(is_link_card(CARD + "\n\n" + STORY))
        self.assertFalse(is_link_card(CARD + "\n\n" + "博物馆修复人员已经确认文物的展出日期。" * 4))
        self.assertTrue(is_link_card("<image:10> " + CARD))
        self.assertFalse(is_link_card("![caption](https://example.org/story.jpg)\nAn archive caption."))

    def test_story_and_figure_are_selected_together(self):
        page = ('<meta property="og:image" content="/preview.jpg">'
                + PROMO + '<main><article><h1>Restoration</h1>' + STORY + FIGURE + '</article></main>')
        parsed = scrape(page)
        self.assertIn("recovery of the statue", parsed.text)
        self.assertNotIn("different story", parsed.text)
        self.assertNotIn("/old.jpg", parsed.text)
        self.assertEqual(parsed.article_photos, [
            ("https://example.org/statue.jpg", "A photograph of the statue after it was returned to the museum."),
            ("https://example.org/preview.jpg", "")])

    def test_short_captioned_story_survives_a_long_sidebar(self):
        aside = "<aside><article>" + STORY * 4 + FIGURE.replace("statue.jpg", "old.jpg") + "</article></aside>"
        parsed = scrape(aside + "<main><article>" + FIGURE + "</article></main>")
        self.assertEqual(len(parsed.article_photos), 1)
        self.assertIn("statue.jpg", parsed.article_photos[0][0])
        self.assertNotIn("later restoration", parsed.text)

    def test_link_card_alone_cannot_supply_a_body(self):
        self.assertIsNone(scrape(PROMO.replace("/other", "/" + "ab" * 250)))
        self.assertIsNone(scrape(PROMO * 7))

    def test_nested_links_do_not_count_as_reporting(self):
        html = '<article>' + '<a href="/about">An unrelated headline</a> ' * 70 + '</article>'
        self.assertIsNone(remote._story_root(BeautifulSoup(html, "html.parser")))

    def test_main_without_its_own_article_excludes_recommendations(self):
        parsed = scrape("<main>" + PROMO + "<p>" + STORY + "</p>" + FIGURE + "</main>")
        self.assertIn("later restoration", parsed.text)
        self.assertNotIn("different story", parsed.text)
        self.assertTrue(parsed.has_caption)

    def test_nested_sidebar_does_not_supply_the_current_caption(self):
        nested = '<aside><article>' + FIGURE.replace("statue.jpg", "other.jpg") + '</article></aside>'
        main = '<main><article><h1>Opening</h1>' + nested + FIGURE + STORY + '</article></main>'
        parsed = scrape(main)
        self.assertNotIn("other.jpg", parsed.text)
        self.assertEqual([photo[0] for photo in parsed.article_photos], ["https://example.org/statue.jpg"])

    def test_prefer_article_body_over_multiple_shorter_news_items(self):
        html = ('<article><h1>Latest headlines</h1>' + STORY * 2 + '</article>'
                '<article><div itemprop="articleBody">Documented event. ' + STORY + '</div></article>')
        parsed = scrape(html)
        self.assertNotIn("Latest headlines", parsed.text)
        self.assertIn("Documented event", parsed.text)

    def test_selected_article_is_still_filtered(self):
        with self.assertRaises(ExcludedSource):
            scrape(PROMO + "<main><article>Originally published by Snopes. " + STORY + "</article></main>")
        with self.assertRaises(ExcludedSource):
            scrape('<script type="application/ld+json">{"@type":"ClaimReview"}</script>'
                   + PROMO + "<article>" + STORY + "</article>")
