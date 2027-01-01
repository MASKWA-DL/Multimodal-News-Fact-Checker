"""Offline integration checks. No search, upload or language-model service is used."""
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from factcheck.common import Claim, Image, Label, Report
from factcheck.common.errors import VerificationError
from factcheck.common.logger import Logger
from factcheck.common.misc import TextQuery, WebSource
from factcheck.common.tool_status import attempt, capabilities, finish, record
from factcheck.fact_checker import FactChecker
from factcheck.tools.search.common import ImageSearch, ReverseSearch, SearchResult, WebSearch
from factcheck.tools.search.searcher import Searcher


SNOW = "shows the Sahara in 2023 covered with snow!"
ARTICLE = "The editorial archive published this photograph of snow in Algeria in December 2016."


class ToolReportTest(unittest.TestCase):
    def simulate(self, mode):
        photo = Image(Path("in/example/sahara.webp"))
        n = 0

        def answer(prompt, **kwargs):
            nonlocal n
            if prompt.name == "PlanPrompt":
                n += 1
                return {"actions": [WebSearch(f'"Sahara archive {n}"'), ImageSearch(f'"dunes {n}"')], "reasoning": ""}
            if prompt.name == "SummarizeResultPrompt":
                return json.dumps({"kind": "record", "quote": ARTICLE, "summary": ARTICLE, "basis": "observed"})
            if prompt.name == "JudgePrompt":
                if mode == "outage":
                    return prompt.extract("Basis: unresolved\nFinal Verdict: not enough information")
                if mode == "disabled":
                    return prompt.extract("Finding: No dated attribution.\nSources: NONE\nLink: missing\n"
                                          "Basis: unresolved\nEvidence gap: date\nNext search: photographer\n"
                                          "Final Verdict: not enough information")
                target = "Target: 2023\n" if prompt.scope_claim else ""
                return prompt.extract(target + "Finding: The dated archive from 2016 predates 2023.\nSources: 2:1\n"
                                      "Link: matched\nBasis: wrong_context\nFinal Verdict: miscaptioned")
            return {"DevelopPrompt": "Compare the dated archive.", "ConflictPrompt": "NONE",
                    "SummarizeDocPrompt": "The archive is dated 2016."}[prompt.name]

        model = Mock(generate=Mock(side_effect=answer))
        tool = Searcher(search_engine_config={}, llm=model)
        tool.actions = [WebSearch, ImageSearch]
        if mode != "disabled":
            tool.actions.append(ReverseSearch)

        def get(action):
            tool.total_searches += 1
            if mode == "outage" or isinstance(action, ReverseSearch):
                tool.failed_searches += 1
                result = SearchResult([], failed=True)
                result.host_error = "图片仓库下载失败。Private detail https://example.org/abc"
                return result
            tool.successful_searches += 1
            if isinstance(action, ImageSearch) or n > 1:
                return SearchResult([])
            source = WebSource(ARTICLE, "https://example.org/snow", "Weather archive")
            if mode == "aligned":
                source.compared_input = photo.reference
                source.image_comparison = {"status": "aligned", "candidate": "page", "inliers": 1283,
                                           "matches": 1285, "input_coverage": 1.0, "candidate_coverage": 1.0}
            return SearchResult([source])

        tool._perform = get
        self.checker = FactChecker(llm=model, tools=[tool], max_iterations=2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            try:
                with patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(path)):
                    doc, _ = self.checker.verify_claim(["The image", photo, SNOW])
            finally:
                self.events = [json.loads(line) for line in path.read_text("utf8").splitlines()]
            result = json.loads(doc.save_result(folder).read_text("utf8"))
            doc.save_to(folder)
            report = (Path(folder) / "report.md").read_text("utf8")
            self.assertTrue((Path(folder) / "report.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertEqual(result["tool_status"], next(e["tool_status"] for e in self.events if e["event"] == "overview"))
        self.assertIn("检索工具与证据贡献", report)
        self.assertIn("来源与证明范围", report)
        self.assertFalse("Private detail" in json.dumps(result["tool_status"]))
        return doc, result, report

    def test_failed_reverse_and_aligned_web_photo_have_separate_attribution(self):
        doc, data, report = self.simulate("aligned")
        self.assertEqual(doc.verdict, Label.MISCAPTIONED)
        status = data["tool_status"]
        self.assertEqual(status["reverse_search"]["status"], "failed")
        self.assertEqual(status["reverse_search"]["cited"], [])
        self.assertEqual(status["web_search"]["cited"], ["2:1"])
        self.assertEqual(status["image_search"]["status"], "empty")
        self.assertIn("反向图片检索 · 失败 · 1 次 · 图片仓库下载失败", report)
        self.assertIn("裁决引用 2:1", report)
        self.assertIn("网页插图局部对齐", report)
        self.assertEqual(data["tool_failures"], 1)
        self.assertEqual(data["evidence"][0]["action"], "web_search")

    def test_disabled_is_not_a_failed_search(self):
        doc, data, report = self.simulate("disabled")
        self.assertEqual(doc.verdict, Label.NEI)
        reverse = data["tool_status"]["reverse_search"]
        self.assertFalse(reverse["enabled"])
        self.assertEqual(reverse["status"], "disabled")
        self.assertIn("历史出处", reverse["impact"])
        self.assertEqual(reverse["attempts"], [])
        self.assertIn("反向图片检索 · 未启用 · 0 次", report)
        self.assertEqual(data["tool_failures"], 0)
        self.assertEqual(data["tool_status"]["web_search"]["status"], "mixed")

    def test_outage_produces_diagnostics_without_a_verdict(self):
        with self.assertRaisesRegex(VerificationError, "核验未完成"):
            self.simulate("outage")
        status = self.checker.last_tool_status
        self.assertEqual(status["web_search"]["status"], "failed")
        self.assertEqual(len(status["web_search"]["attempts"]), 2)
        self.assertEqual(status["reverse_search"]["status"], "failed")
        self.assertTrue(all(not t["cited"] for t in status.values()))
        self.assertFalse(any(event["event"] == "confirmed" for event in self.events))

    def test_skipped_filtered_unused_and_text_only(self):
        doc = Report(Claim([SNOW]))
        doc.tool_status = capabilities([ReverseSearch, WebSearch, ImageSearch], True)
        self.assertEqual(capabilities([ReverseSearch], False)["reverse_search"]["status"], "not_applicable")
        item = SearchResult([])
        item.skip_reason = "未配置托管，private-message"
        record(doc, "reverse_search", SimpleNamespace(raw=item))
        search = SearchResult([WebSource(ARTICLE, "https://example.org")])
        record(doc, "web_search", SimpleNamespace(raw=search))
        finish(doc)
        self.assertEqual(doc.tool_status["reverse_search"]["status"], "skipped")
        self.assertNotIn("private-message", str(doc.tool_status))
        self.assertEqual(doc.tool_status["web_search"]["status"], "filtered")
        self.assertEqual(doc.tool_status["image_search"]["status"], "unused")
        self.assertEqual(attempt(SearchResult([]))["status"], "empty")

    def test_engine_fallback_keeps_both_attempts(self):
        tool = Searcher(search_engine_config={})
        first, second = Mock(), Mock()
        first.name, second.name = "first", "second"
        first.search.side_effect = TimeoutError()
        second.search.return_value = SearchResult([WebSource(ARTICLE, "https://example.org")])
        tool.search_apis = {"first": first, "second": second}
        tool.reset()
        result = tool.search(TextQuery(text="archive", limit=5))
        self.assertEqual([r["status"] for r in result.attempts], ["failed", "success"])
        self.assertEqual([r["engine"] for r in result.attempts], ["first", "second"])

    def test_logger_removes_the_previous_file_from_both_channels(self):
        # Do not change the application's shared loggers.
        logger = Logger.__new__(Logger)
        logger.logger = logging.Logger("isolated-general", level=logging.DEBUG)
        logger.model_comm_logger = logging.Logger("isolated-model", level=logging.DEBUG)
        logger.separator = "_"
        logger._current_fact_check_id = None
        with tempfile.TemporaryDirectory() as folder:
            try:
                for name in ("first", "second"):
                    logger.set_experiment_dir(Path(folder)/name)
                    logger.log_model_comm(name)
                    logger.info(name)
                for file in ("model_communication.txt", "log.txt"):
                    text = (Path(folder)/"first"/file).read_text("utf8")
                    self.assertIn("first", text)
                    self.assertNotIn("second", text)
            finally:
                logger._remove_all_file_handlers()
