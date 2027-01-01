import re

from factcheck.common.report import Report
from factcheck.common.modeling import Model
from factcheck.common.events import emit
from factcheck.prompts.prompts import SummarizeDocPrompt
from factcheck.utils.image_evidence import clean_report_text
from factcheck.common.label import Label, label_zh


class DocSummarizer:
    """Summarizes a given, finished fact-checking document. The resulting summary is
    equivalent to the justification of the verdict."""

    def __init__(self, llm: Model):
        self.llm = llm

    def summarize(self, doc: Report) -> str:
        emit("summarizer", "start", detail="生成总结")
        final = doc.rounds[-1] if doc.rounds else {}
        # A rejected answer must not be restated as a fact in the final paragraph.
        # For this case we already have the checked gap and the exact citations.
        summary, removed = "", False
        if (final.get("feedback") or {}).get("reason") != "scope":
            summary, removed = clean_report_text(self.llm.generate(SummarizeDocPrompt(doc)), doc)
        source_map = doc.decision_sources()
        allowed = {source["url"] for source in source_map.values()}
        cites = set(re.findall(r"\]\((https?://[^)\s]+)\)", summary))
        decision = final.get("grounding") or {}
        ids = decision.get("sources", [])
        accepted = {source_map[k]["url"] for k in ids
                    if k in source_map and source_map[k]["quality"] == "accepted"}
        if (removed or not summary or (source_map and cites - allowed)
                or (doc.verdict != Label.NEI and accepted and not accepted.intersection(cites))):
            # Use the checked finding and the actual source URLs. A report may
            # override an earlier model verdict after detecting a conflict.
            detail = ((final.get("feedback") or {}).get("gap") if doc.verdict == Label.NEI
                      else decision.get("finding"))
            if doc.conflicts:
                detail = "已有来源对关键事实存在分歧，尚未消解。"
            summary = f"核验结论为「{label_zh(doc.verdict)}」。"
            summary += detail or "未采纳缺少依据的同图或原始出处说法，具体依据见裁决记录。"
            if accepted:
                summary += " " + " ".join(f"[来源 {i}]({url})" for i, url in enumerate(sorted(accepted), 1))
            summary = clean_report_text(summary, doc)[0]
        emit("summarizer", "end", summary=summary)
        return summary
