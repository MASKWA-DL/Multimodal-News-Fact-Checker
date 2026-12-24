"""Offline regressions for image attribution, planning and source budgets."""
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from factcheck.common import Claim, Image, Label, Report
from factcheck.common.misc import ImageQuery, TextQuery, WebSource
from factcheck.modules.planner import Planner
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.prompts.prompts import JudgePrompt, PlanPrompt
from factcheck.tools.search.common import ReverseSearch, ReverseSearchResult, WebSearch
from factcheck.tools.search.lens_candidate import compare_candidate
from factcheck.tools.search.searcher import Searcher


class VerificationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.image = Image(Path("in/example/sahara.webp"))
        self.doc = Report(Claim(["An attribution", self.image]))

    def test_check_photo_once_and_first_even_when_planner_omits_it(self):
        web = WebSearch('"catalogue"')
        model = Mock()
        model.generate.return_value = {"actions": [web, web], "reasoning": ""}
        planner = Planner([WebSearch, ReverseSearch], model, "")
        actions, _ = planner.plan_next_actions(self.doc)
        self.assertEqual([a.name for a in actions], ["reverse_search", "web_search"])
        self.assertEqual(actions[0].image.reference, self.image.reference)
        self.doc.add_actions(actions)
        self.assertFalse(planner.plan_next_actions(self.doc)[0])
        self.assertEqual(planner.plan_next_actions(Report(Claim("No picture")))[0], [web])
        self.assertEqual(Planner([WebSearch], model, "").plan_next_actions(self.doc)[0], [])

    def test_basis_disagreement_retries_without_overwriting_label(self):
        prompt = JudgePrompt(self.doc, [Label.MISCAPTIONED, Label.SUPPORTED, Label.REFUTED, Label.NEI])
        self.assertIsNone(prompt.extract("Basis: wrong_context\nFinal Verdict: refuted"))
        for code, label in prompt.basis_labels.items():
            result = prompt.extract(f"Description.\nBasis: {code}\nFinal Verdict: {label.value}")
            self.assertEqual(result["basis"], code)
            self.assertEqual(result["verdict"], label)
            self.assertNotIn("Basis:", result["response"])

    def test_formatted_basis_must_agree_and_be_unique(self):
        prompt = JudgePrompt(self.doc, list(JudgePrompt.basis_labels.values()))
        for field in ("Basis: `wrong_context`", "**Basis:** wrong_context", "Basis：wrong_context"):
            with self.subTest(field=field):
                self.assertIsNone(prompt.extract(f"{field}\r\nFinal Verdict: refuted"))
                res = prompt.extract(f"{field}\r\nFinal Verdict: miscaptioned")
                self.assertEqual(res["basis"], "wrong_context")
                self.assertEqual(res["response"], "Final Verdict: miscaptioned")
        for prefix in ("", "Basis: unknown\n", "Basis: false_assertion\n**Basis:** wrong_context\n"):
            self.assertIsNone(prompt.extract(prefix + "Final Verdict: refuted"))

    def test_text_only_or_restricted_options_do_not_require_image_basis(self):
        for doc, classes in ((Report(Claim("Text only")), list(JudgePrompt.basis_labels.values())),
                             (self.doc, [Label.REFUTED, Label.NEI])):
            answer = JudgePrompt(doc, classes).extract("Final Verdict: refuted")
            self.assertEqual(answer["verdict"], Label.REFUTED)

    def test_short_archive_id_is_a_query_hint_only(self):
        query = ImageQuery(image=self.image, search_type="reverse")
        source = WebSource("CAT-18397", "https://example.org/archive", title="CAT-18397", query=query)
        tool = Searcher(search_engine_config={}, llm=Mock())
        tool.evidence_checker = EvidenceChecker()
        tool._perform = Mock(return_value=ReverseSearchResult([source]))
        self.doc.add_evidence([tool.perform(ReverseSearch(self.image.reference), doc=self.doc)])
        self.assertFalse(self.doc.has_accepted_evidence())
        self.assertIn("CAT-18397", PlanPrompt(self.doc, [WebSearch]).text)
        self.assertNotIn("CAT-18397", JudgePrompt(self.doc, [Label.NEI]).text)

    def test_full_resolution_failure_can_use_lens_thumbnail(self):
        query = ImageQuery(image=self.image, search_type="reverse")
        item = {"imageUrl": "https://example.org/image", "thumbnailUrl": "https://example.org/thumb"}
        with patch("factcheck.tools.search.lens_candidate._download",
                   side_effect=[OSError, self.image.path_to_file.read_bytes()]):
            result = compare_candidate(query, item, "https://example.org/", "")
        self.assertEqual(result["candidate"], "thumbnail")
        self.assertEqual(result["status"], "pixel_equal")

    def test_source_budget_is_bounded_and_preserves_correction(self):
        tool = Searcher(search_engine_config={})
        query = TextQuery(text="catalogue attribution")
        text = "Initial account. " + ("Background. " * 1800) + "Correction: catalogue attribution changed."
        content = tool.postprocess_result(text, query)
        self.assertLessEqual(len(content), 6000)
        self.assertTrue(content.startswith("Initial account."))
        self.assertIn("catalogue attribution changed", content)
        self.assertEqual(tool.postprocess_result("%PDF-1.5" + "-" * 100000, query), "")
