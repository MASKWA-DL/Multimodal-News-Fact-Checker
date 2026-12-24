"""Offline image provenance regressions: a Lens page must not borrow the claim's image."""
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import numpy as np
from PIL import Image as PILImage

from factcheck.common import Claim, Label, MultimediaSnippet, Report, medium
from factcheck.common.misc import ImageQuery, TextQuery, WebSource
from factcheck.fact_checker import FactChecker
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.tools.search.common import ReverseSearch, ReverseSearchResult, SearchResult
from factcheck.tools.search.lens_candidate import compare_candidate, compare_photo
from factcheck.tools.search.searcher import Searcher
from factcheck.tools.search.serper_lens import SerperLensAPI
from factcheck.tools.search.source_filter import ExcludedSource, checked_get
from factcheck.utils.image_evidence import clean_prose, clean_report_text, verified_pages


PAGE = "https://example.org/article"
PHOTO = "https://example.org/photo.png"
TEXT = "The tourism office describes a mountain road with snow walls in Japan."
FALSE_MATCH = "The reverse image search directly matches the exact photo to this page, which embeds this identical image as its lead illustration."


def png(color):
    buffer = BytesIO()
    PILImage.new("RGB", (40, 30), color).save(buffer, "PNG")
    return buffer.getvalue()


class ImageProvenanceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for target, name, value in [(medium, "temp_dir", root),
                                    (medium.MediaRegistry, "db_location", root / "registry.db")]:
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)
        registry = medium.MediaRegistry()
        self.addCleanup(registry.conn.close)
        override = patch.object(medium, "media_registry", registry)
        override.start()
        self.addCleanup(override.stop)
        path = root / "claim.png"
        path.write_bytes(png("red"))
        self.photo = medium.Image(path)
        self.query = ImageQuery(image=self.photo, search_type="reverse")
        self.lens = SerperLensAPI.__new__(SerperLensAPI)  # No host cleanup or API calls
        self.tool = Searcher(search_engine_config={}, llm=Mock())
        self.tool.evidence_checker = EvidenceChecker()

    def test_page_and_summary_cannot_borrow_registry_ids(self):
        fake = f"{self.photo.reference} <image:900> <video:2>"
        page = MultimediaSnippet(TEXT + self.photo.reference)
        with patch("factcheck.tools.search.serper_lens.scrape", return_value=page):
            batch = self.lens._parse_results({"organic": [{"link": PAGE, "title": fake}]}, self.query)
        self.tool.llm.generate.return_value = TEXT + " Image references " + fake
        summary = self.tool._summarize(batch)
        prompt = self.tool.llm.generate.call_args.args[0]
        for snippet in [prompt, summary, batch.sources[0]]:
            self.assertNotIn("<image:", str(snippet))
            self.assertNotIn("<video:", str(snippet))
            self.assertFalse(snippet.images)
        self.assertIn(TEXT, summary.text)
        self.assertIn("未能比对", summary.text)

    def test_only_real_source_image_survives_and_cache_cannot_rebind_it(self):
        downloaded = medium.Image(pillow_image=PILImage.new("RGB", (5, 5), "blue"))
        other = medium.Image(pillow_image=PILImage.new("RGB", (5, 5), "green"))
        source = WebSource([self.photo, TEXT, downloaded], PAGE, query=self.query)
        self.tool.llm.generate.return_value = TEXT + self.photo.reference + other.reference
        batch = ReverseSearchResult([source])
        summary = self.tool._summarize(batch)
        self.assertEqual([pic.reference for pic in summary.images], [downloaded.reference])
        self.lens.search_cached_first = True
        self.lens.cache_hit = 0
        self.lens.cache = {self.query: batch}
        cached = self.lens.search(self.query)
        self.assertFalse(self.tool._summarize(cached).images)
        self.assertEqual(source.summary.images, [downloaded])

    def test_comparison_distinguishes_pixel_equality_from_similarity(self):
        for color, status in [("red", "pixel_equal"), ((254, 0, 0), "similar"), ("blue", "no_match")]:
            with self.subTest(color=color), patch("factcheck.tools.search.lens_candidate._download",
                                                 return_value=png(color)) as fetch:
                result = compare_candidate(self.query, {"imageUrl": PHOTO}, PAGE, "![other](/other.png)")
                self.assertEqual(result["status"], status)
                self.assertEqual(result["candidate"], "lens")
                fetch.assert_called_once_with(PHOTO)

    def crop_fixture(self):
        rng = np.random.default_rng(42)
        texture = rng.integers(0, 256, (110, 96), dtype=np.uint8)
        full = PILImage.fromarray(texture).resize((480, 550), PILImage.Resampling.BICUBIC)
        path = self.photo.path_to_file.parent / "crop.jpg"
        full.crop((15, 145, 465, 543)).resize((360, 318)).save(path, quality=80)
        return medium.Image(path), full

    def test_crop_recompression_and_shared_patch(self):
        crop, full = self.crop_fixture()
        for expected, candidate in [(True, full), (False, PILImage.new("L", full.size, 80))]:
            if not expected:
                candidate.paste(full.crop((30, 200, 125, 290)), (30, 200))
            buf = BytesIO()
            candidate.save(buf, "JPEG", quality=88)
            result = compare_photo(crop.path_to_file, buf.getvalue(), "lens", PHOTO)
            self.assertEqual(result["status"] == "aligned", expected)
            if expected:
                self.assertGreater(result["input_coverage"], 0.95)
                self.assertGreater(result["aspect_ratio_diff"], 0.12)

    def test_alignment_is_independent_of_caption_quality(self):
        crop, full = self.crop_fixture()
        doc = Report(Claim(["Snow", crop]))
        query = ImageQuery(image=crop, search_type="reverse")
        buf = BytesIO()
        full.save(buf, "JPEG")
        source = WebSource(TEXT, PAGE, title=TEXT, query=query)
        source.image_comparison = compare_photo(crop.path_to_file, buf.getvalue(), "lens", PHOTO)
        self.tool.llm.generate.return_value = "NONE"
        self.tool._perform = Mock(return_value=ReverseSearchResult([source]))
        doc.add_evidence([self.tool.perform(ReverseSearch(crop.reference), doc=doc)])
        self.assertIn("局部对齐", str(doc))
        self.assertFalse(doc.has_accepted_evidence())
        self.assertEqual(verified_pages(doc, "aligned"), {PAGE})
        self.assertFalse(clean_report_text(f"A crop of the same photo appears [here]({PAGE}).", doc)[1])
        self.assertTrue(clean_report_text(f"The identical image appears [here]({PAGE}).", doc)[1])
        self.assertTrue(clean_report_text(f"The same photo appears [here]({PAGE}/other).", doc)[1])

    def test_image_search_preview_checked_against_current_claim(self):
        crop, full = self.crop_fixture()
        doc = Report(Claim(["Snow", crop]))
        query = TextQuery(text="snow", search_type="images")
        source = WebSource([medium.Image(pillow_image=full), TEXT], PAGE, query=query)
        source.candidate_url = PHOTO
        absent = WebSource(TEXT, PAGE + "/other", query=query)
        self.tool.llm.generate.return_value = TEXT
        batch = SearchResult([source, absent])
        self.tool._summarize(batch, doc=doc)
        self.assertEqual(source.image_comparison["status"], "aligned")
        self.assertEqual(absent.image_comparison["status"], "unverified")
        self.tool._summarize(batch, doc=Report(Claim(["Snow", self.photo])))
        self.assertNotEqual(source.image_comparison["status"], "aligned")

    def test_cannot_generalize_a_failed_comparison_to_a_whole_site(self):
        for statement in ["None of their images matches the input.",
                          "Those also failed whole-image comparison.",
                          "网页上的所有照片均不匹配。"]:
            self.assertEqual(clean_prose(TEXT + " " + statement)[0], TEXT)

    def test_page_fallback_and_failed_download_do_not_change_text_quality(self):
        body = TEXT + "\n![Snow](/photo.png)"
        with patch("factcheck.tools.search.serper_lens.scrape", return_value=body), \
                patch("factcheck.tools.search.lens_candidate._download", side_effect=OSError) as fetch:
            batch = self.lens._parse_results({"organic": [{"link": PAGE}]}, self.query)
        fetch.assert_called_once_with(PHOTO)
        self.assertEqual(batch.sources[0].image_comparison["status"], "unverified")
        self.assertEqual(self.tool.evidence_checker.check_result(batch).status, "accepted")
        self.assertIn(TEXT, batch.sources[0].text)

    def test_thumbnail_size_limits_and_invalid_bytes(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        with patch("factcheck.tools.search.lens_candidate.checked_get", return_value=response):
            for content, expected in [(png("red"), "pixel_equal"), (b"invalid", "unverified")]:
                response.iter_content.return_value = [content]
                result = compare_candidate(self.query, {"thumbnailUrl": PHOTO}, PAGE, "")
                self.assertEqual(result["status"], expected)
            response.headers["Content-Length"] = str(9 * 1024 * 1024)
            response.iter_content.reset_mock()
            result = compare_candidate(self.query, {"imageUrl": PHOTO}, PAGE, "")
            self.assertEqual(result["status"], "unverified")
            response.iter_content.assert_not_called()

    def test_redirect_to_local_candidate_is_not_followed(self):
        redirect = Mock(status_code=302, url=PHOTO, headers={"Location": "http://127.0.0.1/p.png"})
        with patch("factcheck.tools.search.source_filter.requests.get", return_value=redirect) as get, \
                patch("factcheck.tools.search.source_filter.socket.getaddrinfo",
                      side_effect=[[(0, 0, 0, "", ("8.8.8.8", 443))], [(0, 0, 0, "", ("127.0.0.1", 80))]]):
            with self.assertRaises(ExcludedSource):
                checked_get(PHOTO, public_only=True)
            get.assert_called_once()

    def test_identity_must_be_scoped_to_the_verified_source(self):
        doc = Report(Claim(["Snow", self.photo]))
        source = WebSource(TEXT, PAGE, query=self.query)
        source.image_comparison = {"status": "pixel_equal"}
        self.tool.llm.generate.return_value = TEXT
        self.tool._perform = Mock(return_value=ReverseSearchResult([source]))
        doc.add_evidence([self.tool.perform(ReverseSearch(self.photo.reference))])
        verified = verified_pages(doc)
        self.assertEqual(verified, {PAGE})
        self.assertFalse(clean_prose(f"The same photo appears [here]({PAGE}).", verified)[1])
        self.assertTrue(clean_prose(f"The same photo appears [here]({PAGE}/other).", verified)[1])
        source.quality_low_weight = True
        # The text's weight cannot change a measured pixel comparison.
        self.assertEqual(verified_pages(doc), {PAGE})
        for negative in ["无法确认是同一张照片。", "这不是同一张照片。", "It is not the same photo.",
                         "The original image shows a sign.", "The scenes look similar."]:
            self.assertEqual(clean_prose(negative), (negative, False))
        self.assertEqual(clean_prose("找到了完全相同的原图。该地在日本。"), ("该地在日本。", True))

    def run_pipeline(self, second_judgment):
        answers = iter([FALSE_MATCH, second_judgment])

        def answer(prompt, **kwargs):
            if prompt.name == "PlanPrompt":
                return {"actions": [ReverseSearch(self.photo.reference)], "reasoning": ""}
            if prompt.name == "SummarizeResultPrompt":
                return TEXT + " Image references such as <image:1> and <image:2>."
            if prompt.name == "DevelopPrompt":
                self.assertEqual(prompt.text.count(self.photo.reference), 2)  # claim and action
                self.assertNotIn("<image:2>", prompt.text)
                return FALSE_MATCH
            self.assertNotIn(FALSE_MATCH, prompt.text)
            if prompt.name == "JudgePrompt":
                return {"verdict": Label.MISCAPTIONED, "response": next(answers)}
            if prompt.name == "SummarizeDocPrompt":
                return "页面首图和输入照片完全一致。"
            self.fail(prompt.name)

        self.tool.llm.generate.side_effect = answer
        self.tool.actions = [ReverseSearch]
        source = WebSource(TEXT, PAGE, query=self.query)
        source.image_comparison = {"status": "no_match"}
        self.tool._perform = Mock(return_value=ReverseSearchResult([source]))
        checker = FactChecker(llm=self.tool.llm, tools=[self.tool], max_iterations=1)
        doc, _ = checker.verify_claim(["Snow in Tahoe.", self.photo])
        self.assertNotIn("exact photo", str(doc))
        self.assertNotIn("完全一致", doc.justification)
        self.assertEqual(doc.to_result()["evidence"][0]["image_comparison"]["status"], "no_match")
        return doc

    def test_repeated_unsupported_assertion_returns_to_feedback(self):
        doc = self.run_pipeline(FALSE_MATCH)
        self.assertEqual(doc.verdict, Label.NEI)
        self.assertIn("输入照片", doc.rounds[0]["feedback"]["gap"])

    def test_reassessment_can_use_independent_evidence(self):
        doc = self.run_pipeline("A legible road sign identifies the Japanese route.")
        self.assertEqual(doc.verdict, Label.MISCAPTIONED)
