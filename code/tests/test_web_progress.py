"""Exercise the actual planner -> tools -> judgement loop without external calls.
Run from code with python -m unittest discover -s tests -p test_web_progress.py
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import openai

from factcheck.common import Claim, Label, Image, Prompt, Report
from factcheck.common.errors import ModelServiceError
from factcheck.common.misc import WebSource
from factcheck.common.modeling import GPTModel, make_model
from factcheck.fact_checker import FactChecker
from factcheck.tools.search.common import WebSearch, SearchResult
from factcheck.tools.search.searcher import Searcher
from scripts import web_run
from webapp.server import MODEL, _result_meta, _upload_name


class ProgressTest(unittest.TestCase):
    def test_web_metadata_and_result_use_the_same_chinese_verdict(self):
        for label, chinese in ((Label.SUPPORTED, "有证据支持"), (Label.REFUTED, "有证据反驳"),
                               (Label.MISCAPTIONED, "图文错配"), (Label.NEI, "证据不足")):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as folder:
                report = Report(Claim("Example claim"))
                report.verdict = label
                argv = ["web_run", "--run-dir", folder, "--image", "in/example/sahara.webp",
                        "--claim", report.claim.text]
                with patch("sys.argv", argv), patch.object(web_run, "logger"), \
                        patch.object(web_run, "FactChecker") as checker, patch.object(report, "save_to"):
                    checker.return_value.verify_claim.return_value = (report, {})
                    self.assertEqual(web_run.main(), 0)
                meta = json.loads((Path(folder) / "run_meta.json").read_text("utf8"))
                result = json.loads((Path(folder) / "result.json").read_text("utf8"))
                self.assertEqual(meta["verdict"], label.name)
                self.assertEqual(meta["verdict_zh"], chinese)
                self.assertEqual(meta["verdict_zh"], result["verdict_zh"])

    @patch.dict(os.environ, OPENAI_BASE_URL="https://example.invalid")
    @patch.dict("factcheck.common.modeling.api_keys", deepseek_api_key="offline-test")
    def test_deepseek_image_request(self):
        model = make_model(MODEL)
        self.assertEqual(model.api.client.base_url.host, "api.deepseek.com")
        image = Image("in/example/sahara.webp")
        prompt = Prompt(text="Check this image " + image.reference)
        with patch.object(model.api.client.chat.completions, "create") as create:
            create.return_value.choices = [Mock(message=Mock(content="test answer"))]
            self.assertEqual(model.generate(prompt), "test answer")
        payload = create.call_args.kwargs
        self.assertEqual(payload["model"], "deepseek-flash")
        blocks = payload["messages"][-1]["content"]
        self.assertTrue(any(b["type"] == "image_url" and
                            b["image_url"]["url"].startswith("data:image/jpeg;base64,") for b in blocks))

    def test_only_exact_example_restores_name(self):
        data = Path("in/example/sahara.webp").read_bytes()
        self.assertEqual(_upload_name("download.webp", data), "sahara.webp")
        self.assertEqual(_upload_name("download.webp", data[::-1]), "download.webp")

    def test_denied_request_stops_before_extraction(self):
        model = object.__new__(GPTModel)
        response = httpx.Response(400, request=httpx.Request("POST", "https://example.invalid"))
        model.api = Mock(side_effect=openai.BadRequestError(
            "account details #overdue-payment", response=response, body=None))
        with self.assertRaisesRegex(ModelServiceError, "400.*欠费") as caught:
            model._generate(None, 0, 0, 0)
        self.assertNotIn("account details", str(caught.exception))
        model.api.assert_called_once()

    def test_diagnose_old_run_without_rewriting_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = {"status": "failed", "error": "VerdictParseError: invalid"}
            (root / "run_meta.json").write_text(json.dumps(original))
            self.assertEqual(_result_meta(root), original)
            (root / "log.txt").write_text("Error code: 400 - see #overdue-payment")
            self.assertIn("欠费", _result_meta(root)["diagnosis"])
            self.assertEqual(json.loads((root / "run_meta.json").read_text()), original)

    def test_two_rounds_and_conflict(self):
        plans = iter(["snow", "date"])
        labels = iter([Label.NEI, Label.SUPPORTED])

        def answer(prompt, **kwargs):
            kind = type(prompt).__name__
            if kind == "PlanPrompt":
                return {"actions": [WebSearch('"'+next(plans)+'"')], "reasoning": "test plan"}
            if kind == "JudgePrompt":
                return {"verdict": next(labels), "response": "test judgement"}
            return {"EventMatchPrompt": {"flagged": []}, "SummarizeResultPrompt": "test source",
                    "DevelopPrompt": "test review", "ConflictPrompt": {"conflicts": [1, 2]},
                    "SummarizeDocPrompt": "test summary"}[kind]

        model = Mock(generate=Mock(side_effect=answer))
        tool = Searcher(search_engine_config={}, llm=model)
        tool.actions = [WebSearch]
        tool._perform = Mock(side_effect=[
            SearchResult([WebSource("The photographer saw white sand in winter near the desert town.",
                                    "https://example.org/a", "first")]),
            SearchResult([WebSource("No snow was recorded at the station on that particular day.",
                                    "https://example.org/b", "second")])])
        checker = FactChecker(llm=model, tools=[tool], max_iterations=2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(path)):
                report, _ = checker.verify_claim(["Snow fell here."])
            events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(report.verdict, Label.NEI)
        self.assertEqual([e["iteration"] for e in events if e["agent"]=="planner" and e["event"]=="start"], [1, 2])
        ends = {e["agent"]: e for e in events if e["event"]=="end"}
        self.assertEqual(ends["quality"]["entries"][0]["status"], "accepted")
        self.assertEqual(ends["conflict"]["indices"], [1, 2])
        self.assertEqual(ends["judge"]["explanation"], "test judgement")
        self.assertEqual(ends["summarizer"]["summary"], "test summary")
        self.assertTrue(any(e.get("summary")=="test review" for e in events))
        self.assertTrue(any(e.get("summary")=="test source" for e in events))
        self.assertTrue(any(e["event"]=="confirmed" and e["verdict"]=="NEI" for e in events))
