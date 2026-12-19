"""Offline regression tests for evidence feedback and conflict rechecks."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from factcheck.common import Label
from factcheck.common.errors import VerificationError
from factcheck.common.misc import WebSource
from factcheck.fact_checker import FactChecker
from factcheck.tools.search.common import SearchResult, WebSearch
from factcheck.tools.search.searcher import Searcher


SOURCE_TEXT = [
    "An eyewitness says the photograph was taken beside the station in December 2016.",
    "The editor dates this picture to the January 2023 blizzard in the mountains.",
    "The photographer's original dated archive shows the snow shot in 2016. The editor corrected the year.",
]


class FeedbackTest(unittest.TestCase):
    def verify(self, batches, decisions, checks=(), plans=None, limit=5, failed=False, window=8):
        self.prompts = []
        answers = iter(decisions)
        comparisons = iter(checks)
        queries = iter(plans if plans is not None else range(len(batches)))

        def answer(prompt, **kwargs):
            self.prompts.append(prompt)
            if prompt.name == "PlanPrompt":
                query = next(queries)
                return {"actions": [WebSearch(f'"{query}"')] if query is not None else [], "reasoning": ""}
            if prompt.name == "JudgePrompt":
                return prompt.extract(next(answers))
            if prompt.name == "ConflictPrompt":
                return prompt.extract(next(comparisons))
            return {"EventMatchPrompt": {"flagged": []}, "SummarizeResultPrompt": "excerpt",
                    "SummarizeSummariesPrompt": "sources", "DevelopPrompt": "analysis",
                    "SummarizeDocPrompt": "summary"}[prompt.name]

        model = Mock(generate=Mock(side_effect=answer))
        tool = Searcher(search_engine_config={}, llm=model)
        tool.actions = [WebSearch]
        batches = iter(batches)

        def retrieve(action):
            if failed:
                tool.failed_searches += 1
            else:
                tool.successful_searches += 1
            return SearchResult([WebSource(SOURCE_TEXT[i], f"https://example.org/{i}", str(i))
                                 for i in next(batches)], failed=failed)

        tool._perform = retrieve
        checker = FactChecker(llm=model, tools=[tool], max_iterations=limit)
        checker.conflict_checker.max_sources = window
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(path)):
                report, _ = checker.verify_claim(["This photo shows the 2023 snowfall."])
            self.events = [json.loads(line) for line in path.read_text("utf8").splitlines()]
        return report

    def test_recheck_resolves_before_second_judgement(self):
        report = self.verify([[0, 1], [2]], ["Final Verdict: supported", "Final Verdict: miscaptioned"],
                             checks=["1, 2", "NONE"], window=2)
        self.assertEqual(report.verdict, Label.MISCAPTIONED)
        first, last = report.to_result()["rounds"]
        self.assertEqual(first["initial_verdict"], "SUPPORTED")
        self.assertEqual(first["verdict"], "NEI")
        self.assertEqual(first["feedback"]["reason"], "conflict")
        self.assertEqual(len(first["conflicts"]), 2)
        self.assertTrue(first["repeat"])
        self.assertFalse(last["repeat"])
        self.assertTrue(last["resolved"])
        self.assertFalse(report.conflicts)
        self.assertIn("第 1 轮裁决反馈", str(report))
        self.assertIn("原冲突已消解", str(report))
        order = [p.name for p in self.prompts if p.name in ("ConflictPrompt", "JudgePrompt")]
        self.assertEqual(order, ["ConflictPrompt", "JudgePrompt"] * 2)
        self.assertIn(SOURCE_TEXT[1], next(p.text for p in self.prompts if p.name == "JudgePrompt"))
        self.assertIn("Disputed source: https://example.org/0",
                      [p.text for p in self.prompts if p.name == "PlanPrompt"][1])
        self.assertIn(SOURCE_TEXT[2], [p.text for p in self.prompts if p.name == "ConflictPrompt"][1])
        ends = [e for e in self.events if e["agent"] == "conflict" and e["event"] == "end"]
        self.assertEqual([e["iteration"] for e in ends], [1, 2])
        self.assertTrue(ends[1]["resolved"])

    def test_ordinary_gap_reaches_planner(self):
        report = self.verify([[0], [2]], ["Evidence gap: date of publication\nNext search: original archive\n"
                                         "Final Verdict: not enough information", "Final Verdict: refuted"],
                             checks=["NONE"])
        feedback = report.rounds[0]["feedback"]
        self.assertEqual(feedback["gap"], "date of publication")
        self.assertEqual(feedback["next_search"], "original archive")
        plans = [p.text for p in self.prompts if p.name == "PlanPrompt"]
        self.assertIn("Search suggestion: original archive", plans[1])
        self.assertNotIn("Latest judge feedback", plans[0])
        self.assertEqual([e for e in self.events if e["agent"] == "planner"
                          and e["event"] == "start"][1]["feedback"], feedback)

    def test_conflict_still_present_at_limit(self):
        report = self.verify([[0, 1], [2]], ["supported"] * 2, ["1, 2", "1, 2"], limit=2)
        self.assertEqual(report.verdict, Label.NEI)
        self.assertEqual(report.rounds[-1]["stop_reason"], "limit")
        self.assertEqual(len(report.to_result()["conflicts"]), 2)

    def test_failed_recheck_preserves_conflict(self):
        report = self.verify([[0, 1], [2]], ["supported"] * 2, ["1, 2", "invalid"], limit=2)
        self.assertTrue(report.conflict_check_error)
        self.assertEqual(len(report.conflicts), 2)
        self.assertEqual(report.verdict, Label.NEI)

    def test_repeat_query_stops_without_clearing_conflict(self):
        report = self.verify([[0, 1]], ["supported"] * 2, ["1, 2"], plans=["news", "news"])
        self.assertEqual(len(report.get_all_actions()), 1)
        self.assertEqual(report.rounds[-1]["stop_reason"], "no_actions")
        self.assertEqual(len(report.conflicts), 2)
        self.assertEqual(report.verdict, Label.NEI)

    def test_empty_followup_cannot_clear_conflict(self):
        report = self.verify([[0, 1], []], ["supported"] * 2, ["1, 2"], limit=2)
        self.assertEqual(len(report.conflicts), 2)
        self.assertEqual(report.verdict, Label.NEI)
        self.assertEqual(sum(p.name == "ConflictPrompt" for p in self.prompts), 1)
        self.assertFalse(report.conflict_check_error)

    def test_no_plan_stops_after_first_judgement(self):
        report = self.verify([], ["not enough information"], plans=[None])
        self.assertEqual(len(report.rounds), 1)
        self.assertEqual(report.rounds[0]["stop_reason"], "no_actions")
        self.assertFalse(report.rounds[0]["repeat"])
        self.assertFalse(any(p.name == "DevelopPrompt" for p in self.prompts))

    def test_missing_evidence_overrides_early_certainty(self):
        report = self.verify([[], [2]], ["supported", "refuted"])
        self.assertEqual(report.rounds[0]["feedback"]["reason"], "no_evidence")
        self.assertEqual(report.verdict, Label.REFUTED)

    def test_total_search_outage_is_not_a_fact_verdict(self):
        with self.assertRaises(VerificationError):
            self.verify([[]], ["supported"], failed=True, limit=1)
