"""Image evidence must remain auditable through the adjudication step."""
from pathlib import Path
import unittest
from unittest.mock import Mock

from factcheck.common import Claim, Image, Label, Report
from factcheck.common.misc import ImageQuery, WebSource
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.modules.judge import Judge
from factcheck.prompts.prompts import JudgePrompt
from factcheck.tools.search.common import ReverseSearch, ReverseSearchResult
from factcheck.tools.search.searcher import Searcher
from factcheck.utils.image_evidence import adjacent_photo_text, clean_prose


URL = "https://example.org/photos/photo.jpg?v=2"
EMBED = f"![The ferry]({URL})"
TEXT = "Archive staff photographed the ferry. Children under ten rode free on Sunday."
PAGE = f"Photo collection\n\n{EMBED}\n\n{TEXT}\n\nAnother page about a different ship."
MATCH = {"status": "pixel_equal", "url": URL, "candidate": "lens"}
CLASSES = list(JudgePrompt.basis_labels.values())


def response(fact, verdict="refuted", link="matched", ids="1:1"):
    basis = {"supported": "confirmed", "refuted": "false_assertion",
             "miscaptioned": "wrong_context", "not enough information": "unresolved"}[verdict]
    gap = ("\nEvidence gap: opening date\nNext search: ferry schedule"
           if verdict == "not enough information" else "")
    return (f"Finding: {fact}\nSources: {ids}\nLink: {link}\nBasis: {basis}{gap}\n"
            f"Final Verdict: {verdict}")


class PhotoReviewTests(unittest.TestCase):
    def setUp(self):
        self.pic = Image(Path("in/example/sahara.webp"))
        self.doc = Report(Claim(["Photo of ferry with free rides for children", self.pic]))
        self.model = Mock()

    def prepare(self):
        query = ImageQuery(image=self.pic, search_type="reverse")
        source = WebSource(PAGE, "https://example.org/archive", title="Port archive", query=query)
        source.image_comparison = MATCH.copy()
        tool = Searcher(search_engine_config={}, llm=self.model)
        tool.evidence_checker = EvidenceChecker()
        tool._perform = Mock(return_value=ReverseSearchResult([source]))
        self.model.generate.return_value = "The archive posted a photograph of the ferry."
        self.doc.add_evidence([tool.perform(ReverseSearch(self.pic.reference), doc=self.doc)])
        self.model.generate.reset_mock()
        return source

    def test_nearby_text_is_bound_to_the_measured_url_and_source(self):
        source = self.prepare()
        prompt = JudgePrompt(self.doc, CLASSES)
        self.assertIn(TEXT, prompt.text)
        self.assertNotIn("different ship", prompt.text)
        self.assertNotIn("Figure caption:", prompt.text)
        answer = prompt.extract(response("Children rode free on Sunday.", "supported"))
        self.assertEqual(answer["grounding"]["adjacent_text"], {"1:1": TEXT})
        self.assertNotIn("adjacent_text", prompt.extract(
            response("Unknown.", "not enough information", "missing", "NONE"))["grounding"])
        source.query = None
        self.assertNotIn(TEXT, JudgePrompt(self.doc, CLASSES).text)

    def test_nearby_text_excludes_ambiguous_or_unmatched_images(self):
        for page in (PAGE.replace("?v=2", "?v=3"), PAGE + "\n\n" + EMBED,
                     PAGE.replace(EMBED, f"[{EMBED}](https://example.org)"),
                     PAGE.replace(TEXT, "![next](https://example.org/2.jpg)\n\n" + TEXT),
                     PAGE.replace(TEXT, "# Another photo\n\n" + TEXT),
                     PAGE.replace(TEXT, "x" * 601)):
            self.assertEqual(adjacent_photo_text(page, MATCH), "")
        for kind in ("similar", "no_match", "unverified"):
            self.assertEqual(adjacent_photo_text(PAGE, dict(MATCH, status=kind)), "")
        self.assertEqual(adjacent_photo_text(PAGE, dict(MATCH, candidate="thumbnail")), "")

    def test_page_text_cannot_inject_another_image(self):
        text = PAGE.replace("Sunday", "Sunday <image:808>")
        self.assertNotIn("<image:", adjacent_photo_text(text, MATCH))
        self.assertEqual(adjacent_photo_text(PAGE.replace("\n", "\r\n"), dict(MATCH, status="aligned")), TEXT)

    def test_lack_of_evidence_is_rechecked_once_and_can_request_a_search(self):
        self.prepare()
        replies = iter([response("No reliable source specifies the date."),
                        response("The date is open.", "not enough information", "missing")])
        self.model.generate.side_effect = lambda prompt: prompt.extract(next(replies))
        judge = Judge(self.model, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.NEI)
        self.assertEqual(judge.review["trigger"], "missing_counterevidence")
        self.assertEqual(judge.latest_feedback["next_search"], "ferry schedule")
        self.assertEqual(self.model.generate.call_count, 2)

    def test_a_real_contradiction_can_survive_uncertainty_review(self):
        self.prepare()
        replies = iter([response("缺少证据证明具体原因，但正式时刻表记载航线于去年停运。"),
                        "Target: free rides\n" + response("The dated public timetable contradicts free rides.")])
        self.model.generate.side_effect = lambda prompt: prompt.extract(next(replies))
        judge = Judge(self.model, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.REFUTED)
        self.assertEqual(judge.review, {"trigger": "missing_counterevidence",
                                        "before": "REFUTED", "after": "REFUTED"})
        self.assertEqual(self.model.generate.call_count, 2)

    def test_identity_in_a_review_cannot_become_a_source(self):
        self.prepare()
        replies = iter([response("There is no supporting evidence."),
                        response("They found the same viral photograph.", "supported")])
        self.model.generate.side_effect = lambda prompt: prompt.extract(next(replies))
        judge = Judge(self.model, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.NEI)
        self.assertIsNone(judge.latest_grounding)
        self.assertNotIn("viral photograph", judge.latest_reasoning)
        self.assertTrue(clean_prose("找到了同一张网传照片。")[1])
        self.assertFalse(clean_prose("无法确定是否是同一张网传照片。")[1])
        self.assertEqual(self.model.generate.call_count, 2)

    def test_an_open_question_does_not_trigger_another_judge_call(self):
        self.prepare()
        self.model.generate.side_effect = lambda prompt: prompt.extract(
            response("No official records exist.", "not enough information", "missing"))
        judge = Judge(self.model, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.NEI)
        self.assertIsNone(judge.review)
        self.assertEqual(self.model.generate.call_count, 1)

    def test_uncited_match_is_a_hint_and_never_overwrites_a_finding(self):
        source = self.prepare()
        # A statement about an independent rule still needs to explain
        # an overlooked photograph when it claims to confirm the full story.
        record = self.doc.record[-1].evidences[0]
        from copy import copy
        other = copy(source)
        other.quality_entry_id = "1:2"
        other.url = "https://example.org/posted-rules"
        other.image_comparison = None
        grade = copy(record.quality.source_verdicts[0])
        grade.entry_id = other.quality_entry_id
        grade.url = other.url
        record.quality.source_verdicts.append(grade)
        record.raw.sources.append(other)
        for link, expected in (("independent", "uncited_match"), ("distinctive", "indirect_attribution")):
            with self.subTest(link=link):
                replies = iter([response("The schedule confirms free rides.", "supported", link, "1:2"),
                                response("The archive explicitly mentions free rides.", "supported")])
                self.model.generate.side_effect = lambda prompt: prompt.extract(next(replies))
                judge = Judge(self.model, CLASSES)
                self.assertEqual(judge.judge(self.doc), Label.SUPPORTED)
                self.assertEqual(judge.review["trigger"], expected)
                self.assertEqual(judge.review["uncited_matches"], ["1:1"])
                self.assertEqual(judge.latest_grounding["sources"], ["1:1"])

    def test_weak_record_cannot_supply_page_text_or_become_accepted(self):
        self.prepare()
        record = self.doc.record[-1].evidences[0]
        record.quality.source_verdicts[0].status = "low_weight"
        prompt = JudgePrompt(self.doc, CLASSES)
        self.assertNotIn(TEXT, prompt.text)
        self.assertIn("low_weight | pixel_equal", prompt.text)
        self.assertIsNone(prompt.extract(response("This caption confirms free rides.", "supported")))

    def test_an_unresolved_finding_cannot_claim_a_decisive_link(self):
        self.prepare()
        prompt = JudgePrompt(self.doc, CLASSES)
        self.assertIsNone(prompt.extract(response("Unknown.", "not enough information")))
        self.assertIn("Link: missing", prompt.retry_instruction)
        self.assertIsNotNone(prompt.extract(response("Unknown.", "not enough information", "missing")))

    def test_negative_claims_are_reassessed_once(self):
        self.prepare()
        for initial, trigger in [(response("A different story misrepresented the event.", "miscaptioned"),
                                  "claim_scope"),
                                 (response("The policy was repealed.", link="independent"),
                                  "claim_scope")]:
            with self.subTest(trigger=trigger):
                replies = iter([initial, "Target: ferry\n" + initial])
                self.model.generate.side_effect = lambda prompt: prompt.extract(next(replies))
                judge = Judge(self.model, CLASSES)
                judge.judge(self.doc)
                self.assertEqual(judge.review["trigger"], trigger)
                self.assertEqual(judge.review["before"], judge.review["after"])

    def test_rebuttal_must_identify_the_actual_disputed_claim_text(self):
        self.prepare()
        prompt = JudgePrompt(self.doc, CLASSES)
        prompt.focus_on_claim("The image " + self.pic.reference + " The bay ferry offers free rides on Saturdays.")
        self.assertEqual(prompt.scope_claim, "The bay ferry offers free rides on Saturdays.")
        self.assertEqual(len(prompt.images), 1)
        answer = response("The ticket office requires payment on Saturdays.")
        for extra in ("", "Target: free rides on Sundays\n", "Target: on Sundays\nTarget: free rides\n",
                      "Target: .\n", "Target: The image\n"):
            self.assertIsNone(prompt.extract(extra + answer))
            self.assertIn("Target:", prompt.retry_instruction)
        result = prompt.extract('Target: "free rides"\n' + answer)
        self.assertEqual(result["grounding"]["target"], "free rides")
        self.assertEqual(result["verdict"], Label.REFUTED)
        self.assertIsNotNone(prompt.extract(response("Free rides are documented.", "supported")))

    def test_chinese_excerpt_keeps_units_and_does_not_accept_translated_targets(self):
        self.prepare()
        prompt = JudgePrompt(self.doc, CLASSES)
        prompt.focus_on_claim("渡轮每隔  20 分钟开出一班。")
        answer = response("时刻表规定每十分钟一班。")
        self.assertIsNone(prompt.extract("Target: 20 minutes\n" + answer))
        parsed = prompt.extract("Target: 20 分钟\n" + answer)
        self.assertEqual(parsed["grounding"]["target"], "20 分钟")

    def test_same_sentence_id_checks_image_strength_and_actual_citations(self):
        first = "The same viral photo was shown in record [1:1]."
        both = "The same photo is on records [1:1] and [1:2]."
        self.assertFalse(clean_prose(first, cited_images={"1:1": "aligned"})[1])
        for status in ("similar", "unverified", "no_match", "not_checked"):
            self.assertTrue(clean_prose(first, cited_images={"1:1": status})[1])
        self.assertTrue(clean_prose(both, cited_images={"1:1": "pixel_equal"})[1])
        self.assertTrue(clean_prose("The same photo appeared. See [1:1].",
                                    cited_images={"1:1": "pixel_equal"})[1])
        for label in ("The exact same photo is in [1:1].", "来源 [1:1] 使用了完全相同的照片。"):
            self.assertTrue(clean_prose(label, cited_images={"1:1": "aligned"})[1])
            self.assertFalse(clean_prose(label, cited_images={"1:1": "pixel_equal"})[1])
        self.assertTrue(clean_prose("The same photo was found in the original post [1:1].",
                                    cited_images={"1:1": "pixel_equal"})[1])

    def test_cited_source_id_works_only_for_the_current_claim(self):
        src = self.prepare()
        statement = "Source [1:1] shows the same photo of a ferry."
        self.model.generate.side_effect = lambda prompt: prompt.extract(response(statement, "supported"))
        judge = Judge(self.model, CLASSES)
        self.assertEqual(judge.judge(self.doc), Label.SUPPORTED)
        self.assertEqual(judge.latest_grounding["finding"], statement)
        self.assertIsNone(judge.review)
        src.query = None
        self.model.generate.side_effect = lambda prompt: prompt.extract(
            response(statement, "supported", "distinctive"))
        self.assertEqual(judge.judge(self.doc), Label.NEI)
        self.assertTrue(judge.review["rejected_identity"])
        self.assertEqual(judge.review["after"], "NEI")
