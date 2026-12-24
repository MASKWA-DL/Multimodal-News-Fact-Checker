"""Check links between the submitted photo, retained sources and the final verdict."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from factcheck.common import Claim, Image, Label, Report
from factcheck.common.errors import VerdictParseError
from factcheck.common.misc import ImageQuery, TextQuery, WebSource
from factcheck.modules.doc_summarizer import DocSummarizer
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.modules.judge import Judge
from factcheck.modules.planner import Planner
from factcheck.prompts.prompts import JudgePrompt
from factcheck.tools.search import remote_search_api as remote
from factcheck.tools.search.common import ImageSearch, ReverseSearch, ReverseSearchResult, SearchResult, WebSearch
from factcheck.tools.search.lens_candidate import compare_article_photos
from factcheck.tools.search.searcher import Searcher
from factcheck.tools.search.source_filter import ExcludedSource

URL = "https://example.org/news"
CAPTION = "The archive identifies the visitor centre on the north side of the park."
CLASSES = list(JudgePrompt.basis_labels.values())


class AttributionTest(unittest.TestCase):
    def setUp(self):
        self.pic = Image(Path("in/example/sahara.webp"))
        self.doc = Report(Claim(["Photo of a visitor centre", self.pic]))
        self.llm = Mock()
        self.tool = Searcher(search_engine_config={}, llm=self.llm)
        self.tool.evidence_checker = EvidenceChecker()

    def sources(self, status="pixel_equal"):
        query = ImageQuery(image=self.pic, search_type="reverse")
        one = WebSource(CAPTION, URL, title="National park archive", query=query)
        text = "Only a headline about the park visitor centre and a snowstorm"
        two = WebSource(text, URL + "/lead", title=text, query=query)
        two.image_comparison = {"status": status}
        if status == "aligned":
            two.image_comparison.update(inliers=95, matches=105, input_coverage=0.83,
                                        candidate_coverage=0.97)
        three = WebSource("short", URL + "/excluded", query=query)
        self.tool._perform = Mock(return_value=ReverseSearchResult([one, two, three]))
        self.llm.generate.return_value = CAPTION
        self.doc.add_evidence([self.tool.perform(ReverseSearch(self.pic.reference), doc=self.doc)])
        return JudgePrompt(self.doc, CLASSES)

    @staticmethod
    def answer(ids, link="matched"):
        return (f"Finding: The sign is corroborated by the park archive.\nSources: {ids}\n"
                f"Link: {link}\nBasis: confirmed\nFinal Verdict: supported")

    def test_definite_verdict_must_cite_a_retained_accepted_source(self):
        prompt = self.sources()
        self.assertEqual(set(prompt.sources), {"1:1", "1:2"})
        for ids in ("1:2", "1:1, 1:3", "3:2", "1:1, 1:1", "NONE"):
            self.assertIsNone(prompt.extract(self.answer(ids, "distinctive")))
        self.assertIsNone(prompt.extract(self.answer("1:1", "missing")))
        ok = prompt.extract(self.answer("[1:1], [1:2]"))
        self.assertEqual(ok["grounding"]["sources"], ["1:1", "1:2"])
        self.assertEqual(ok["grounding"]["link"], "matched")

    def test_similar_cannot_be_presented_as_matched(self):
        prompt = self.sources("similar")
        self.assertIsNone(prompt.extract(self.answer("1:1, 1:2")))
        self.assertTrue(prompt.extract(self.answer("1:1", "distinctive")))
        self.assertIsNone(prompt.extract(self.answer("1:1", "independent").replace(
            "confirmed", "wrong_context").replace("supported", "miscaptioned")))

    def test_weak_only_retry_lists_eligible_ids_without_changing_a_verdict(self):
        prompt = self.sources()
        original = prompt.text
        self.assertIsNone(prompt.extract(self.answer("1:2")))
        self.assertEqual(original, prompt.text)
        self.assertIn("Accepted text IDs available: 1:1.", prompt.retry_instruction)
        self.assertNotIn("1:2", prompt.retry_instruction)
        self.assertIn("unrelated", prompt.retry_instruction)
        self.assertIn("unresolved", prompt.retry_instruction)
        self.assertEqual(prompt.extract(self.answer("1:1, 1:2"))["verdict"], Label.SUPPORTED)
        self.assertIsNone(prompt.validation_error)

    def test_contradictory_image_attribution_requires_a_new_decision(self):
        prompt = self.sources("aligned")
        bad = self.answer("1:1, 1:2", "independent").replace("confirmed", "wrong_context").replace(
            "supported", "miscaptioned")
        self.assertIsNone(prompt.extract(bad))
        self.assertIn("图文错配", prompt.validation_error)
        self.assertIn("independent with wrong_context", prompt.retry_instruction)
        # A corrected response must still cite the record with measured overlap.
        self.assertIsNone(prompt.extract(bad.replace("independent", "matched").replace("1:1, 1:2", "1:1")))
        corrected = prompt.extract(bad.replace("independent", "matched"))
        self.assertEqual(corrected["verdict"], Label.MISCAPTIONED)
        self.assertEqual(corrected["grounding"]["sources"], ["1:1", "1:2"])
        self.assertIsNone(prompt.validation_error)

    def test_unresolved_reply_can_request_another_search_after_weak_only_citations(self):
        prompt = self.sources()
        del prompt.sources["1:1"]
        self.assertIsNone(prompt.extract(self.answer("1:2")))
        self.assertIn("Accepted text IDs available: NONE.", prompt.retry_instruction)
        unresolved = ("Finding: Missing date.\nSources: 1:2\nLink: missing\nBasis: unresolved\n"
                      "Evidence gap: date\nNext search: park opening date\n"
                      "Final Verdict: not enough information")
        result = prompt.extract(unresolved)
        self.assertEqual(result["verdict"], Label.NEI)
        self.assertEqual(result["feedback"]["next_search"], "park opening date")

    def test_repeated_weak_only_reply_is_still_a_failure(self):
        prompt = self.sources()
        self.llm.generate.return_value = prompt.extract(self.answer("1:2"))
        with self.assertRaisesRegex(VerdictParseError, "低权重"):
            Judge(self.llm, CLASSES)._generate_verdict(prompt)
        self.assertIsNone(prompt.extract("invalid"))
        self.assertIsNone(prompt.validation_error)

    def test_retry_feedback_does_not_bias_a_subsequent_review(self):
        prompt = self.sources()
        original = prompt.text, prompt.retry_instruction

        def retry(asked):
            self.assertIsNone(asked.extract(self.answer("1:2")))
            asked.text += "\n" + asked.retry_instruction
            return asked.extract(self.answer("1:1, 1:2"))

        self.llm.generate.side_effect = retry
        self.assertEqual(Judge(self.llm, CLASSES)._generate_verdict(prompt), Label.SUPPORTED)
        self.assertEqual((prompt.text, prompt.retry_instruction), original)

    def test_photo_decision_keeps_original_image_and_individual_records_only(self):
        self.sources()
        self.doc.add_reasoning("Erroneous earlier speculation about an unrelated island.")
        prompt = JudgePrompt(self.doc, CLASSES)
        self.assertNotIn("Erroneous earlier speculation", prompt.text)
        self.assertIn(CAPTION, prompt.text)
        self.assertIn("1:2 | low_weight | pixel_equal", prompt.text)
        self.assertIn("1:1 | accepted", prompt.text)
        self.assertNotIn(URL + "/excluded", prompt.text)
        self.assertEqual([image.reference for image in prompt.images], [self.pic.reference])

    def test_custom_definition_preserved_for_photo_tasks(self):
        from factcheck.common.label import DEFAULT_LABEL_DEFINITIONS

        self.sources()
        rules = dict(DEFAULT_LABEL_DEFINITIONS)
        rules[Label.SUPPORTED] = "Custom confirmation policy"
        self.assertIn("Custom confirmation policy", JudgePrompt(self.doc, CLASSES, rules).text)

    def test_measured_overlap_counts_independently_of_text_grade(self):
        prompt = self.sources("aligned")
        self.llm.generate.return_value = prompt.extract(self.answer("1:1, 1:2"))
        judge = Judge(self.llm, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.SUPPORTED)
        self.assertIsNone(judge.review)
        self.assertEqual(self.llm.generate.call_count, 3)
        self.assertIsNone(prompt.extract(self.answer("1:2")))

    def test_missing_fact_needs_no_bogus_citation(self):
        prompt = self.sources()
        response = ("Finding: Date unknown.\nSources: NONE\nLink: missing\nBasis: unresolved\n"
                    "Evidence gap: archive date\nNext search: dated park archive\n"
                    "Final Verdict: not enough information")
        parsed = prompt.extract(response)
        self.assertEqual(parsed["feedback"]["gap"], "archive date")
        self.assertEqual(parsed["grounding"]["sources"], [])

    def test_indirect_case_rechecked_once_without_automatic_relabel(self):
        prompt = self.sources()
        self.llm.generate.side_effect = [prompt.extract(self.answer("1:1", "distinctive"))] * 2
        judge = Judge(self.llm, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.SUPPORTED)
        self.assertEqual(judge.review["trigger"], "indirect_attribution")
        self.assertEqual(judge.review["before"], judge.review["after"])
        self.assertEqual(self.llm.generate.call_count, 4)  # two summaries, two decisions

    def test_new_text_query_can_trigger_one_visual_followup(self):
        self.doc.rounds = [{"grounding": {"link": "missing"}, "feedback": {
            "gap": "attribution", "reason": "insufficient", "next_search": "museum archive photo"}}]
        self.llm.generate.return_value = {"actions": [WebSearch('"museum archive"')], "reasoning": ""}
        planner = Planner([WebSearch, ImageSearch], self.llm, "")
        planned, _ = planner.plan_next_actions(self.doc)
        self.assertEqual([a.name for a in planned], ["web_search", "image_search"])
        self.doc.add_actions(planned)
        self.llm.generate.return_value = {"actions": [WebSearch('"other archive"')], "reasoning": ""}
        self.assertEqual([a.name for a in planner.plan_next_actions(self.doc)[0]], ["web_search"])

    def test_invalid_summary_reuses_actual_finding_and_link(self):
        self.sources()
        self.doc.verdict = Label.SUPPORTED
        self.doc.rounds = [{"grounding": {"finding": CAPTION, "sources": ["1:1"]},
                            "feedback": None, "resolved": False}]
        self.llm.generate.return_value = "Unsupported [credit](https://example.net/fake)."
        summary = DocSummarizer(self.llm).summarize(self.doc)
        self.assertIn(CAPTION, summary)
        self.assertIn(URL, summary)
        self.assertNotIn("fake", summary)

    def test_single_figure_has_own_caption_and_gallery_does_not(self):
        soup = BeautifulSoup('<meta property="og:image" content="/card.jpg">'
                             '<figure><img src="/a.jpg"><img src="/b.jpg"><figcaption>Two images</figcaption></figure>'
                             '<figure><img src="/c.jpg"><figcaption>Archive &lt;image:7&gt;</figcaption></figure>',
                             "html.parser")
        self.assertEqual(remote._article_photos(soup, URL),
                         [("https://example.org/c.jpg", "Archive"), ("https://example.org/card.jpg", "")])

    def test_comparison_preserves_only_caption_of_verified_picture(self):
        urls = [(URL + "/first", "Unrelated"), (URL + "/next", CAPTION)]
        with patch("factcheck.tools.search.lens_candidate._download",
                   side_effect=[ExcludedSource(URL, "not allowed"), self.pic.path_to_file.read_bytes()]):
            check = compare_article_photos(self.pic, urls)
        self.assertEqual(check["status"], "pixel_equal")
        self.assertEqual(check["figure_caption"], CAPTION)
        with patch("factcheck.tools.search.lens_candidate._download", return_value=b"invalid"):
            self.assertNotIn("figure_caption", compare_article_photos(self.pic, urls))

    def test_cached_web_page_never_reuses_another_claims_comparison(self):
        query = TextQuery(text="archive")
        source = WebSource(CAPTION, URL, query=query)
        source.image_comparison = {"status": "pixel_equal"}
        source.compared_input = self.pic.reference
        source.article_photos = [(URL+"/picture", CAPTION)]
        api = remote.RemoteSearchAPI.__new__(remote.RemoteSearchAPI)
        api.search_cached_first, api.cache_hit, api.cache = True, 0, {query: SearchResult([source])}
        replay = api.search(query).sources[0]
        self.assertIsNone(replay.image_comparison)
        self.assertIsNone(replay.compared_input)
        self.assertEqual(source.image_comparison["status"], "pixel_equal")
        self.assertEqual(source.article_photos, replay.article_photos)

    def test_article_checks_bounded_and_reset_per_claim(self):
        query = TextQuery(text="catalog")
        articles = [WebSource(CAPTION, URL + str(n), query=query) for n in range(8)]
        for article in articles:
            article.article_photos = [(URL+"/picture", CAPTION)]
        self.llm.generate.return_value = CAPTION
        with patch("factcheck.tools.search.searcher.compare_article_photos",
                   return_value={"status": "pixel_equal", "figure_caption": CAPTION}) as check:
            self.tool._summarize(SearchResult(articles), doc=self.doc)
            self.assertEqual(check.call_count, 6)
            self.assertIsNone(articles[-1].image_comparison)
            self.tool.reset()
            self.tool._summarize(SearchResult(articles[-1:]), doc=self.doc)
            self.assertEqual(check.call_count, 7)
            self.assertIn("原图注", articles[-1].summary.text)

    def test_gov_archives_not_removed_by_substring(self):
        for url in ["https://archives.gov/gallery", "https://museum.gov.uk/photos", URL+"?from=archives.gov"]:
            self.assertFalse(remote.is_unsupported_site(url))
        self.assertTrue(remote.is_unsupported_site("https://www.irs.gov/"))

    def test_wider_reverse_search_does_not_expand_every_text_request(self):
        tool = Searcher(search_engine_config={}, llm=self.llm, limit_per_search=4, reverse_limit=10)
        with patch.object(tool, "search") as search:
            tool._perform(ReverseSearch(self.pic.reference))
            self.assertEqual(search.call_args.args[0].limit, 10)
            tool._perform(WebSearch('"archive"'))
            self.assertEqual(search.call_args.args[0].limit, 4)
            tool._perform(ImageSearch('"archive"'))
            self.assertEqual(search.call_args.args[0].limit, 4)
