"""Offline regressions for the Tahoe / Tateyama reverse-search case."""
import unittest
from unittest.mock import Mock

from factcheck.common import Claim, Report
from factcheck.common.misc import WebSource
from factcheck.common.label import Label
from factcheck.fact_checker import FactChecker
from factcheck.modules.conflict_checker import ConflictChecker
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.tools.search.common import ReverseSearchResult, WebSearch
from factcheck.tools.search.searcher import Searcher


class SourceQualityTest(unittest.TestCase):
    def collect(self, claim, summaries):
        doc = Report(Claim(claim))
        model = Mock()
        model.generate.side_effect = summaries
        tool = Searcher(search_engine_config={}, llm=model)
        tool.evidence_checker = EvidenceChecker(llm=model, use_model_relevance=True)
        headline = "The famous Snow Corridor in Toyama on the Tateyama route"
        source = WebSource("The tourism office describes a snow corridor on the Tateyama route in Japan.",
                           "https://example.org/article", "Tateyama")
        result = ReverseSearchResult([source, WebSource(headline, "https://example.org/lead", headline)])
        self.assertNotIn("exact image", str(result))
        tool._perform = Mock(return_value=result)
        action = Mock()
        action.name = "reverse_search"
        evidence = tool.perform(action, doc=doc)
        doc.add_evidence([evidence])
        prompts = [call.args[0] for call in model.generate.call_args_list]
        self.assertEqual([p.name for p in prompts], ["SummarizeResultPrompt"] * 2)
        self.assertTrue(all(claim not in p.text for p in prompts))
        self.assertEqual([v.status for v in evidence.quality.source_verdicts], ["accepted", "low_weight"])
        self.assertEqual(len(result.sources), 2)
        self.assertIn("低权重参考", str(evidence))
        self.assertIn("低权重参考", str(doc))
        self.assertNotIn("待核实", str(doc))
        self.assertEqual(doc.get_evidence_quality()["counts"]["low_weight"], 1)
        self.assertFalse(any("检查未能完成" in issue for issue in doc.get_open_issues()))
        return doc, [p.text for p in prompts]

    def test_change_in_claim_cannot_change_filtering_or_source_prompts(self):
        summaries = ["Japan's Tateyama snow corridor.", "A headline describes Toyama."]
        a, pa = self.collect("Photo taken at Lake Tahoe.", summaries)
        b, pb = self.collect("Photo taken in Toyama.", summaries)
        self.assertEqual(pa, pb)
        self.assertTrue(a.has_accepted_evidence())
        self.assertIn("Tateyama snow corridor", str(a))
        self.assertEqual(len(ConflictChecker()._accepted_sources(b)), 1)

    def test_lead_cannot_supply_summary_for_another_source(self):
        doc, _ = self.collect("Photo taken at Lake Tahoe.", ["NONE", "A headline describes Toyama."])
        self.assertFalse(doc.has_accepted_evidence())
        self.assertEqual(ConflictChecker()._accepted_sources(doc), [])

    def test_reprints_and_short_text_still_filtered(self):
        body = "The author dates this photograph to the winter of 2016, in Japan."
        result = ReverseSearchResult([WebSource(text, f"https://example.org/{i}")
                                      for i, text in enumerate([body, body, "short"])])
        quality = EvidenceChecker().check_result(result)
        self.assertEqual([v.status for v in quality.source_verdicts], ["accepted", "downgraded", "excluded"])
        self.assertEqual(len(result.sources), 1)

    def test_low_weight_only_cannot_decide_even_if_model_is_confident(self):
        prompts = {}

        def answer(prompt, **kwargs):
            prompts[prompt.name] = str(prompt)
            return {
                "PlanPrompt": {"actions": [WebSearch('"snow"')], "reasoning": ""},
                "SummarizeResultPrompt": "A headline mentions the snow corridor.",
                "DevelopPrompt": "Only a headline is available.",
                "JudgePrompt": {"verdict": Label.SUPPORTED, "response": "Supported."},
                "SummarizeDocPrompt": "The picture's identity is uncertain.",
            }[prompt.name]

        model = Mock(generate=Mock(side_effect=answer))
        tool = Searcher(search_engine_config={}, llm=model)
        tool.actions = [WebSearch]
        headline = "Snow walls seen along the mountain road near Lake Tahoe"
        tool._perform = Mock(return_value=ReverseSearchResult([
            WebSource(headline, "https://example.org/headline", headline)]))
        checker = FactChecker(llm=model, tools=[tool], max_iterations=1)
        doc, _ = checker.verify_claim(["Photo taken at Lake Tahoe."])
        self.assertEqual(doc.verdict, Label.NEI)
        self.assertEqual(doc.to_result()["evidence"][0]["quality"]["status"], "low_weight")
        self.assertEqual(doc.get_evidence_quality()["counts"]["accepted"], 0)
        self.assertNotIn("ConflictPrompt", prompts)
        self.assertIn("Low-weight sources", prompts["JudgePrompt"])
        self.assertNotIn("待核实", str(doc))
