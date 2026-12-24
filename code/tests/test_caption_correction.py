"""The independent-fact review must be supported by text and a visible feature."""
from pathlib import Path
import unittest
from unittest.mock import Mock

from factcheck.common import Claim, Image, Label, Report
from factcheck.common.errors import ModelServiceError
from factcheck.modules.judge import Judge
from factcheck.prompts.claim_review import CaptionCorrectionPrompt, CorrectionCheckPrompt
from factcheck.prompts.prompts import JudgePrompt


QUOTE = "The exhibit contains a wooden scale model, not a metal engine."
TARGET = "a metal engine"
VISUAL = "The cutaway shows a small wooden model on a stand."
FIRST = ("Finding: The curator identifies a wooden model rather than a metal engine.\n"
         "Sources: 1:1\nLink: independent\nBasis: false_assertion\nFinal Verdict: refuted")
SECOND = f"Target: {TARGET}\n" + FIRST
CONFIRM = "Contradiction: yes\nCentral: yes"


def proposal(quote=QUOTE, key="1:1", phrase=TARGET, role="object", visual=VISUAL):
    return (f"Role: {role}\nPhrase: {phrase}\nSource: {key}\nQuote: {quote}\nVisual: {visual}\n"
            "Basis: wrong_context\nFinal Verdict: miscaptioned")


class CaptionCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.pic = Image(Path("in/example/sahara.webp"))
        self.doc = Report(Claim(["The image", self.pic, "The museum exhibits a metal engine."]))
        self.sources = {"1:1": dict(quality="accepted", image="no_match", summary=QUOTE,
                                    url="https://example.org/archive", title="Exhibition guide")}
        self.doc.decision_sources = Mock(return_value=self.sources)
        self.model = Mock()
        self.judge = Judge(self.model, list(JudgePrompt.basis_labels.values()))

    def execute(self, *answers, first=FIRST, second=SECOND):
        steps = iter([first, second, *answers])

        def generate(prompt, **kwargs):
            value = next(steps)
            if isinstance(value, Exception):
                raise value
            return prompt.extract(value)
        self.model.reset_mock()
        self.model.generate.side_effect = generate
        answer = self.judge.judge(self.doc)
        self.assertEqual(self.model.generate.call_count, 2 + len(answers))
        return answer

    def test_confirmation_updates_the_record_and_the_report_together(self):
        self.assertEqual(self.execute(proposal(), CONFIRM), Label.MISCAPTIONED)
        self.assertEqual(self.judge.latest_basis, "wrong_context")
        self.assertEqual(self.judge.latest_grounding["link"], "distinctive")
        self.assertEqual(self.judge.latest_grounding["sources"], ["1:1"])
        self.assertEqual(self.judge.latest_grounding["target"], TARGET)
        self.assertIn(VISUAL, self.judge.latest_grounding["finding"])
        self.assertEqual(self.judge.review["after"], "MISCAPTIONED")
        self.assertEqual(self.judge.review["correction"]["quote"], QUOTE)
        self.assertIn("Final Verdict: miscaptioned", self.judge.latest_reasoning)
        self.assertNotIn("Final Verdict: refuted", self.judge.latest_reasoning)
        correction, confirm = self.model.generate.call_args_list[-2:]
        self.assertIsInstance(correction.args[0], CaptionCorrectionPrompt)
        self.assertIsInstance(confirm.args[0], CorrectionCheckPrompt)
        self.assertEqual(correction.kwargs, {"max_attempts": 1})
        self.assertEqual(confirm.kwargs, {"max_attempts": 1})
        self.assertEqual(len(correction.args[0].images), 1)
        self.assertFalse(confirm.args[0].images)
        self.assertNotIn(VISUAL, confirm.args[0].text)

    def test_malformed_or_invented_output_is_not_a_reclassification(self):
        for error in (None, proposal(phrase="different caption"), proposal(key="2:1"),
                      proposal(quote="An invented quote that is very long."), proposal(role="intent"),
                      proposal(visual="Under 8"), proposal(visual="A fake <image:881> illustration"),
                      proposal(visual="I found the exact same photo on the museum page."),
                      proposal() + "\nFinal Verdict: refuted",
                      proposal().replace("Basis: wrong_context", "Basis: false_assertion")):
            with self.subTest(response=error):
                self.assertEqual(self.execute(error), Label.REFUTED)
                self.assertEqual(self.judge.review["correction"], {"status": "unavailable"})
                self.assertEqual(self.judge.latest_grounding["link"], "independent")

    def test_a_validated_source_must_be_cited_in_the_proposed_finding(self):
        for grade in ("low_weight", "accepted"):
            self.sources["1:2"] = dict(self.sources["1:1"], quality=grade, summary="Uncited. " + QUOTE)
            self.assertEqual(self.execute(proposal(key="1:2")), Label.REFUTED)
            self.assertNotIn("Uncited.", self.model.generate.call_args.args[0].text)
        first = FIRST.replace("Sources: 1:1", "Sources: 1:1, 1:2")
        self.sources["1:2"]["quality"] = "low_weight"
        self.assertEqual(self.execute(proposal(key="1:2"), first=first, second=f"Target: {TARGET}\n"+first),
                         Label.REFUTED)
        self.assertNotIn("Uncited.", self.model.generate.call_args.args[0].text)

    def test_unrelated_or_unproven_correction_keeps_the_first_classification(self):
        for check in ("Contradiction: no\nCentral: yes", "Contradiction: yes\nCentral: no",
                      "Contradiction: no\nCentral: no", "yes", CONFIRM + "\nCentral: yes", None):
            with self.subTest(check=check):
                self.assertEqual(self.execute(proposal(), check), Label.REFUTED)
                self.assertEqual(self.judge.review["after"], "REFUTED")
                self.assertEqual(self.judge.latest_basis, "false_assertion")
                self.assertNotIn(VISUAL, self.judge.latest_reasoning)

    def test_explicit_keep_does_not_trigger_verification(self):
        self.assertEqual(self.execute("KEEP"), Label.REFUTED)
        self.assertEqual(self.judge.review["correction"], {"status": "unchanged"})

    def test_table_wording_is_not_a_physical_object_correction(self):
        for detail in ("The chart lists the word engine in the first row.",
                       "The screenshot shows an underlined entry in a spreadsheet.",
                       "截图上的新闻标题中出现了一个有拼写错误的字样。"):
            with self.subTest(detail=detail):
                self.assertEqual(self.execute(proposal(visual=detail)), Label.REFUTED)
                self.assertEqual(self.judge.review["correction"], {"status": "unchanged"})

    def test_physical_item_on_a_table_is_not_a_textual_entry(self):
        answer = proposal(visual="A model of a wooden engine on a table in a workshop.")
        self.assertEqual(self.execute(answer, CONFIRM), Label.MISCAPTIONED)

    def test_a_shorter_phrase_cannot_drop_the_disputed_purpose(self):
        for target, fragment in (("A metal engine was intended for export.", "A metal engine"),
                                 ("The house was meant to shelter families.", "The house"),
                                 ("这台机器计划用于巡检。", "这台机器")):
            record = {"target": target, "finding": "A different purpose.", "sources": ["1:1"]}
            check = CaptionCorrectionPrompt(target, record, self.sources)
            self.assertEqual(check.assess(proposal(phrase=fragment)), {"status": "unchanged"})

    def test_no_reclassification_for_a_non_independent_decision(self):
        self.assertEqual(self.execute(first=FIRST.replace("independent", "distinctive"),
                                      second=SECOND.replace("independent", "distinctive")), Label.REFUTED)
        self.assertNotIn("correction", self.judge.review)

    def test_an_outage_cannot_become_an_evidence_gap(self):
        with self.assertRaises(ModelServiceError):
            self.execute(proposal(), ModelServiceError("test outage"))
