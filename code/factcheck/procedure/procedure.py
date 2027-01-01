from abc import ABC
from typing import Any

from factcheck.common import Report, Label, Model
from factcheck.common.fact_index import update_index
from factcheck.common.provenance import review_sources
from factcheck.common.misc import WebSource
from factcheck.modules import Judge, Actor, Planner
from factcheck.prompts.prompts import DevelopPrompt
from factcheck.tools import WebSearch
from factcheck.utils.image_evidence import clean_report_text


class Procedure(ABC):
    """Base class of all procedures. A procedure is the algorithm which implements the fact-checking strategy."""

    def __init__(self, llm: Model, actor: Actor, judge: Judge, planner: Planner,
                 max_attempts: int = 3, **kwargs):
        self.llm = llm
        self.actor = actor
        self.judge = judge
        self.planner = planner
        self.max_attempts = max_attempts

    def apply_to(self, doc: Report) -> (Label, dict[str, Any]):
        """Receives a fact-checking document (including a claim) and performs a fact-check on the claim.
        Returns the estimated veracity of the claim along with a dictionary, hosting any additional, procedure-
        specific meta information."""
        raise NotImplementedError

    def retrieve_resources(
            self,
            search_queries: list[WebSearch],
            doc: Report = None,
            summarize: bool = False
    ) -> list[WebSource]:
        search_results = []
        for query in search_queries:
            evidence = self.actor.perform([query], doc=doc, summarize=summarize)[0]
            if evidence.raw:
                search_results.extend(evidence.raw.sources)
        return search_results

    def _develop(self, doc: Report):
        """Analyzes the currently available information and infers new insights."""
        prompt = DevelopPrompt(doc)
        reply = self.llm.generate(prompt)
        analysis = update_index(doc, reply, prompt.catalog)
        review_sources(doc, reply, prompt.catalog)
        response, removed = clean_report_text(analysis, doc)
        if removed:
            response += "\n关于照片相同或原始出处的说法缺少可核对的来源，不能作为裁决依据。"
        if not response:
            response = doc.index_note or "本轮归纳见新闻要素与证据索引。"
        doc.add_reasoning("## Elaboration\n" + response)
        return response
