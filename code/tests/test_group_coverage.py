"""Check that group accusations never silently inherit a single identification."""
from pathlib import Path
import unittest
from unittest.mock import Mock

from factcheck.common import Claim, Image, Label, Report
from factcheck.common.errors import ModelServiceError
from factcheck.modules.judge import Judge
from factcheck.procedure.variants.summary_based.dynamic import DynamicSummary
from factcheck.prompts.claim_review import GroupCoveragePrompt
from factcheck.prompts.prompts import JudgePrompt


QUOTE = "The archive identifies the leftmost person as a volunteer."
FINDING = "The two people are both volunteers."
UNIT = "The two people"
CLASSES = list(JudgePrompt.basis_labels.values())


def answer(group=UNIT, key="1:1", quote=QUOTE):
    return (f"Scope: group\nIdentification: incomplete\nGroup: {group}\n"
            f"Source: {key}\nQuote: {quote}")


def entry(text=QUOTE, quality="accepted"):
    return dict(title="Archive", url="https://example.org/archive", quality=quality,
                image="aligned", summary=text)


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.pic = Image(Path("in/example/sahara.webp"))
        self.claim = "Two volunteers at work."
        self.doc = Report(Claim(["The image", self.pic, self.claim]))
        self.doc.decision_sources = Mock(return_value={"1:1": entry()})
        self.model = Mock()
        self.judge = Judge(self.model, CLASSES)

    def setup_answers(self, check, finding=FINDING):
        first = (f"Finding: {finding}\nSources: 1:1\nLink: matched\n"
                 "Basis: confirmed\nFinal Verdict: supported")

        def generate(prompt, **kwargs):
            if isinstance(prompt, JudgePrompt):
                return prompt.extract(first)
            self.assertIsInstance(prompt, GroupCoveragePrompt)
            self.assertEqual(kwargs, {"max_attempts": 1})
            self.assertFalse(prompt.images)
            if isinstance(check, Exception):
                raise check
            return check
        self.model.generate.side_effect = generate

    def test_rejects_generalization_and_targets_next_search(self):
        self.setup_answers(answer())
        self.assertEqual(self.judge.judge(self.doc, is_final=False), Label.NEI)
        self.assertEqual(self.judge.latest_basis, "unresolved")
        self.assertEqual(self.judge.review["before"], "SUPPORTED")
        self.assertEqual(self.judge.review["after"], "NEI")
        self.assertEqual(self.judge.review["coverage"]["quote"], QUOTE)
        self.assertEqual(self.judge.latest_grounding["sources"], ["1:1"])
        self.assertEqual(self.judge.latest_grounding["link"], "missing")
        self.assertNotIn(FINDING, self.judge.latest_reasoning)
        self.assertIn("逐人", self.judge.latest_feedback["next_search"])
        self.assertEqual(self.model.generate.call_count, 2)

    def test_extra_check_cannot_override_a_conflict(self):
        self.setup_answers(answer())
        self.doc.conflicts = [{"entry_id": "1:1"}]
        self.judge.judge(self.doc)
        self.assertIsNone(self.judge.review)
        self.assertEqual(self.model.generate.call_count, 1)

    def test_non_group_finding_requires_no_extra_call(self):
        self.setup_answers(answer(), "The photograph depicts a volunteer in the centre.")
        self.assertEqual(self.judge.judge(self.doc), Label.SUPPORTED)
        self.assertEqual(self.model.generate.call_count, 1)

    def test_quote_and_group_must_both_be_real(self):
        prompt = GroupCoveragePrompt(self.claim, FINDING, {"1:1": entry()}, ["1:1"])
        for invalid in (answer(group="The people"), answer(group="volunteers"),
                        answer(quote=QUOTE.replace("leftmost", "rightmost")),
                        answer(quote="The archive"), answer(key="9:1"), None, {},
                        answer() + "\nQuote: fake"):
            with self.subTest(case=invalid):
                self.assertIsNone(prompt.assess(invalid))
        self.assertEqual(prompt.assess(answer().replace("\n", "\r\n"))["group"], UNIT)

    def test_uncited_and_weak_entries_cannot_invalidate_the_decision(self):
        sources = {"1:1": entry("First <image:291> entry\n图像比对 · " + QUOTE),
                   "1:2": entry(QUOTE, "low_weight"), "1:3": entry(QUOTE)}
        prompt = GroupCoveragePrompt(self.claim, FINDING, sources, ["1:1", "1:2"])
        self.assertFalse(prompt.images)
        self.assertNotIn(QUOTE, prompt.text)
        for key in sources:
            self.assertIsNone(prompt.assess(answer(key=key)))

    def test_chinese_group_has_verifiable_scope(self):
        sentence = "报道中只提到图中左侧男子是一位已经离职的员工。"
        prompt = GroupCoveragePrompt("两人都是员工。", "两名男子均已离职。", {"4:3": entry(sentence)}, ["4:3"])
        result = prompt.assess(answer("两名男子", "4:3", sentence))
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["source"], "4:3")

    def test_a_conclusive_event_or_unclear_scope_keeps_the_decision(self):
        for scope in ("independent", "all", "unknown"):
            self.setup_answers(f"Scope: group\nIdentification: {scope}\nGroup: NONE\nSource: NONE\nQuote: NONE")
            self.assertEqual(self.judge.judge(self.doc), Label.SUPPORTED)
            self.assertEqual(self.judge.review["coverage"], {"status": "unchanged"})
            self.assertEqual(self.judge.latest_grounding["finding"], FINDING)

    def test_bad_excerpt_is_visible_without_overruling_an_answer(self):
        self.setup_answers(answer(quote="An unsupported fragment was invented."))
        self.assertEqual(self.judge.judge(self.doc), Label.SUPPORTED)
        self.assertEqual(self.judge.review["coverage"], {"status": "unavailable"})

    def test_service_error_is_not_interpreted_as_weak_evidence(self):
        self.setup_answers(ModelServiceError("service unavailable"))
        with self.assertRaises(ModelServiceError):
            self.judge.judge(self.doc)

    def test_workflow_can_recover_after_coverage_feedback(self):
        self.setup_answers(answer())
        planner = Mock()
        actor = Mock()
        actor.perform.return_value = []
        procedure = DynamicSummary(llm=self.model, actor=actor, judge=self.judge, planner=planner, max_iterations=2)
        procedure._develop = Mock(return_value="")

        def plan(doc):
            if doc.rounds:
                self.assertEqual(doc.rounds[0]["feedback"]["reason"], "insufficient")
                self.assertIn("逐人", doc.rounds[0]["feedback"]["next_search"])
                self.doc.decision_sources.return_value = {"1:1": entry("Both volunteers are identified.")}
                self.setup_answers("Scope: group\nIdentification: all\nGroup: NONE\nSource: NONE\nQuote: NONE")
            return [Mock()], ""
        planner.plan_next_actions.side_effect = plan
        label, _ = procedure.apply_to(self.doc)
        self.assertEqual(label, Label.SUPPORTED)
        self.assertEqual(len(self.doc.rounds), 2)
        self.assertEqual(self.doc.rounds[0]["verdict"], "NEI")
        self.assertTrue(self.doc.rounds[0]["repeat"])
        self.assertEqual(self.doc.rounds[1]["stop_reason"], "decided")
