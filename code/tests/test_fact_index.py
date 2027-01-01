"""Offline checks for claim-bound news elements, excerpts, and multi-round progress."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from factcheck.common import Claim, Evidence, Image, Label, MultimediaSnippet, Report
from factcheck.common.fact_index import passage_catalog, update_index
from factcheck.common.misc import WebSource
from factcheck.fact_checker import FactChecker
from factcheck.modules.conflict_checker import ConflictChecker
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.prompts.prompts import DevelopPrompt, JudgePrompt, PlanPrompt, SummarizeDocPrompt
from factcheck.tools.search.common import SearchResult, WebSearch
from factcheck.tools.search.searcher import Searcher


CLAIM = "这张照片拍摄于2020年的太浩湖，照片中有两个人。"
LATE = "更正：这张照片于2020年在太浩湖拍摄。"
FIRST = "该报的自然专题介绍了当地的降雪情况及旅行建议。" * 20 + LATE
SECOND = "档案馆公布的拍摄记录说明，这幅照片拍摄于日本的立山黑部，早前的美国地点说明有误。"
WEAK = "这是一则只有标题而没有正文的新闻，它说图中有两个人，但没有清楚交待拍摄现场的情况。"


def link(ref, stance="support"):
    return {"ref": ref, "stance": stance}


class FactIndexTests(unittest.TestCase):
    def setUp(self):
        self.doc = Report(Claim([CLAIM, Image(Path("in/example/sahara.webp"))]))
        self.checker = EvidenceChecker()

    def append(self, *texts):
        result = SearchResult([WebSource(text, f"https://example.org/{len(self.doc.record)}/{i}",
                                         title=text if text == WEAK else "摄影档案",
                                         summary=MultimediaSnippet("材料摘要。"))
                               for i, text in enumerate(texts)])
        quality = self.checker.check_result(result)
        self.doc.add_evidence([Evidence(result, WebSearch('"archive"'), MultimediaSnippet("摘要"), quality)])

    def test_extracts_late_original_passage_and_limits_weak_sources_to_background(self):
        self.append(FIRST, WEAK, "正文过短")
        prompt = DevelopPrompt(self.doc)
        self.assertIn(LATE, prompt.text)
        self.assertNotIn("1:3#1", prompt.catalog)
        self.assertEqual(prompt.catalog["1:1#1"]["quote"], LATE)
        payload = {"summary": "找到了更正说明。", "facts": [
            {"element": "where", "text": "太浩湖", "links": [link("1:1#1"), link("1:1#2")]},
            {"element": "when", "text": "2020年", "links": [link("1:1#1")]},
            {"element": "quantity", "text": "两个人", "links": [link("1:2#1")]},
            {"element": "image", "text": "这张照片", "links": []}]}
        summary = update_index(self.doc, json.dumps(payload), prompt.catalog)
        self.assertEqual(summary, payload["summary"])
        rows = self.doc.fact_index
        self.assertEqual([r["coverage"] for r in rows], ["covered", "covered", "background", "gap"])
        self.assertEqual([entry["source"] for entry in rows[0]["links"]], ["1:1"])
        self.assertEqual(rows[1]["links"][0]["quote"], LATE)
        self.assertEqual(rows[2]["links"][0]["stance"], "background")
        self.assertIn("F4 (image)", PlanPrompt(self.doc, [WebSearch]).text)
        self.assertIn("F3 · 数量", SummarizeDocPrompt(self.doc).text)
        judge = JudgePrompt(self.doc, list(JudgePrompt.basis_labels.values()))
        self.assertIn("Page excerpt [1:1] " + LATE, judge.text)
        self.assertIn("F3 (quantity) 两个人", judge.text)
        self.assertNotIn("Page excerpt [1:2]", judge.text)
        self.assertNotIn("有直接证据", judge.text)

    def test_rejects_inventions_unknown_refs_and_invalid_stances(self):
        self.append(FIRST)
        update_index(self.doc, {"facts": [
            {"element": "who", "text": "张某", "links": []},
            {"element": "where", "text": "太浩湖", "links": [
                link("1:3#1"), link("1:1#1", "unverified"), {"ref": []}, None]},
            {"element": "where", "text": "太浩湖", "links": []},
            {"element": "unsupported", "text": "太浩湖", "links": []},
            {"element": [], "text": "2020年", "links": []}
        ]}, passage_catalog(self.doc))
        self.assertEqual(len(self.doc.fact_index), 1)
        self.assertEqual(self.doc.fact_index[0]["coverage"], "gap")
        self.assertIn("部分", self.doc.index_note)
        for bad in (None, '{"summary":"not complete"', {"facts": [1]}, {"facts": {}}):
            self.assertEqual(update_index(self.doc, bad, {}), "")
            self.assertIn("保留上轮", self.doc.index_note)
            self.assertEqual(self.doc.fact_index[0]["id"], "F1")

    def test_reordered_feedback_cannot_change_first_round_ids_or_history(self):
        self.append(FIRST)
        update_index(self.doc, {"facts": [
            {"element": "where", "text": "太浩湖", "links": [link("1:1#1")]},
            {"element": "when", "text": "2020年", "links": []}]}, passage_catalog(self.doc))
        previous = self.doc.fact_index
        self.append(SECOND)
        self.assertNotIn("1:1#1", DevelopPrompt(self.doc).catalog)
        self.assertIn("2:1#1", DevelopPrompt(self.doc).catalog)
        update_index(self.doc, {"facts": [
            {"id": "F2", "links": []},
            {"id": "F1", "links": [link("2:1#1", "oppose")]},
            {"id": "F3", "links": []}
        ]}, passage_catalog(self.doc))
        self.assertEqual([row["text"] for row in self.doc.fact_index], ["太浩湖", "2020年"])
        self.assertEqual(self.doc.fact_index[0]["coverage"], "disputed")
        self.assertEqual(previous[0]["coverage"], "covered")
        self.assertEqual(len(previous[0]["links"]), 1)
        update_index(self.doc, {"facts": [
            {"id": "F2", "text": "2021年", "links": [link("2:1#1")]}]}, passage_catalog(self.doc))
        self.assertEqual(self.doc.fact_index[1]["coverage"], "gap")

    def test_empty_first_search_and_malformed_reply_keep_existing_judgement_path(self):
        self.append("太短")
        prompt = DevelopPrompt(self.doc)
        self.assertFalse(prompt.catalog)
        self.assertEqual(update_index(self.doc, "普通归纳", prompt.catalog), "普通归纳")
        self.assertFalse(self.doc.fact_index)
        self.assertIn("逐条来源", self.doc.index_note)
        payload = {"facts": [{"element": "when", "text": "2020年", "links": []}]}
        update_index(self.doc, "```json\n" + json.dumps(payload) + "\n```", {})
        self.assertEqual(self.doc.fact_index[0]["coverage"], "gap")
        self.append(FIRST)
        update_index(self.doc, {"facts": [{"id": "F1", "links": [link("2:1#1")]}]},
                     passage_catalog(self.doc))
        self.assertEqual(self.doc.fact_index[0]["coverage"], "covered")
        self.assertEqual(self.doc.index_note, "")

    def test_conflict_selection_finds_opposing_tail_passage_without_deciding_for_model(self):
        other = "This page concerns the local weather station and its opening hours."
        self.append(other, FIRST, SECOND)
        update_index(self.doc, {"facts": [{"element": "where", "text": "太浩湖",
                     "links": [link("1:2#1"), link("1:3#1", "oppose")]}]}, passage_catalog(self.doc))
        model = Mock()
        model.generate.return_value = "NONE"
        checker = ConflictChecker(model, max_sources=2)
        self.assertEqual(checker.find_conflicts(self.doc), [])
        prompt = model.generate.call_args.args[0].text
        self.assertIn(LATE, prompt)
        self.assertIn(SECOND, prompt)
        self.assertNotIn(other, prompt)

    def test_two_round_real_dispatch_and_saved_index(self):
        prompts = []
        plans = iter([["weather", "location"], ["archive"]])
        pages = iter([FIRST, "太短了", SECOND])

        def answer(prompt, **kwargs):
            prompts.append(prompt)
            if prompt.name == "PlanPrompt":
                return {"actions": [WebSearch(f'"{q}"') for q in next(plans)], "reasoning": ""}
            if prompt.name == "DevelopPrompt":
                if "First review\n" in prompt.text:
                    return json.dumps({"summary": "材料仅说明地点。", "facts": [
                        {"element": "where", "text": "太浩湖", "links": [link("1:1#1")]},
                        {"element": "quantity", "text": "两个人", "links": []}]})
                return json.dumps({"summary": "两地说法不同。", "facts": [
                    {"id": "F1", "links": [link("3:1#1", "oppose")]}, {"id": "F2", "links": []}]})
            if prompt.name == "JudgePrompt":
                return prompt.extract("Finding: Date unknown.\nSources: NONE\nBasis: unresolved\n"
                                      "Evidence gap: date\nNext search: archive\nFinal Verdict: not enough information")
            return {"SummarizeResultPrompt": "照片地点", "ConflictPrompt": "1, 2",
                    "SummarizeDocPrompt": "无法核实。"}[prompt.name]

        model = Mock(generate=Mock(side_effect=answer))
        tool = Searcher(search_engine_config={}, llm=model)
        tool.actions = [WebSearch]
        tool._perform = lambda a: SearchResult([WebSource(next(pages), "https://example.org/" + a.query_string)])
        checker = FactChecker(llm=model, tools=[tool], max_iterations=2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.jsonl"
            with patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(path)):
                doc, _ = checker.verify_claim([CLAIM])
            events = [json.loads(line) for line in path.read_text("utf8").splitlines()]
            data = json.loads(doc.save_result(folder).read_text("utf8"))
        self.assertEqual(doc.verdict, Label.NEI)
        self.assertEqual(len([p for p in prompts if p.name == "DevelopPrompt"]), 2)
        self.assertIn("F2 (quantity)", [p for p in prompts if p.name == "PlanPrompt"][1].text)
        self.assertEqual([(e["step"], e["total_actions"]) for e in events
                          if e["agent"] == "actor" and e["event"] == "start"], [(1, 2), (2, 2), (1, 1)])
        saved = [e["fact_index"] for e in events if e["agent"] == "summarizer" and "fact_index" in e]
        self.assertEqual(saved, [r["fact_index"] for r in data["rounds"]])
        self.assertEqual(saved[0][0]["coverage"], "covered")
        self.assertEqual(data["fact_index"][0]["coverage"], "disputed")
        self.assertEqual(data["fact_index"][0]["links"][1]["source"], "3:1")
