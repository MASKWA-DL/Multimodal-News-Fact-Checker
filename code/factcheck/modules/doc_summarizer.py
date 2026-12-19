from factcheck.common.report import Report
from factcheck.common.modeling import Model
from factcheck.common.events import emit
from factcheck.prompts.prompts import SummarizeDocPrompt


class DocSummarizer:
    """Summarizes a given, finished fact-checking document. The resulting summary is
    equivalent to the justification of the verdict."""

    def __init__(self, llm: Model):
        self.llm = llm

    def summarize(self, doc: Report) -> str:
        emit("summarizer", "start", detail="生成总结")
        summarize_doc_prompt = SummarizeDocPrompt(doc)
        summary = self.llm.generate(summarize_doc_prompt)
        emit("summarizer", "end", summary=summary)
        return summary
