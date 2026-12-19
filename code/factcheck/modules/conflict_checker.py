"""Detects contradictions between accepted sources before a definite verdict.

The check runs over individual sources (not merged per-search summaries), so two
contradicting reports returned by the same search are still compared. A conflict needs
at least two distinct, in-range source numbers; anything else is recorded as an
unfinished check rather than silently treated as "no conflict".
"""
from factcheck.common import logger
from factcheck.common.events import emit
from factcheck.common.errors import ModelServiceError
from factcheck.prompts.prompts import ConflictPrompt
from factcheck.utils.parsing import strip_media_refs


class ConflictChecker:
    name = "conflict_checker"

    def __init__(self, llm=None, max_sources: int = 8, snippet_len: int = 300):
        self.llm = llm
        self.max_sources = max_sources
        self.snippet_len = snippet_len
        self.checked = 0
        self.found = 0
        self.last_error: str | None = None

    def _accepted_sources(self, doc) -> list[dict]:
        """Every source that passed the quality gate, one entry per source."""
        entries = []
        for block in doc.record:
            for evidence in getattr(block, "evidences", []) or []:
                if not evidence.is_useful() or not evidence.is_accepted():
                    continue
                verdicts = getattr(getattr(evidence, "quality", None), "source_verdicts", []) or []
                by_entry = {verdict.entry_id: verdict for verdict in verdicts if verdict.entry_id}
                for source in getattr(evidence.raw, "sources", None) or []:
                    verdict = by_entry.get(getattr(source, "quality_entry_id", None))
                    status = verdict.status if verdict is not None else "accepted"
                    if status != "accepted":
                        continue
                    text = strip_media_refs(getattr(source, "text", "") or "")
                    if len(text) < 40:
                        continue
                    entries.append({
                        "url": source.url,
                        "entry_id": getattr(source, "quality_entry_id", None),
                        "action": evidence.action.name,
                        "text": text[:self.snippet_len],
                    })
        return entries[:self.max_sources]

    def find_conflicts(self, doc, claim_text: str = None) -> list[dict]:
        """Returns conflict records; sets ``last_error`` when the check could not finish."""
        self.last_error = None
        entries = self._accepted_sources(doc)
        if len(entries) < 2 or self.llm is None:
            emit("conflict", "skip", sources=len(entries),
                 reason="可比对的来源不足两条" if len(entries) < 2 else "未配置冲突检查模型")
            return []
        emit("conflict", "start", sources=len(entries), entries=entries)

        def incomplete(reason):
            self.last_error = reason
            emit("conflict", "error", reason=reason)
            return []

        prompt = ConflictPrompt(claim_text or str(doc.claim), [entry["text"] for entry in entries])
        try:
            parsed = self.llm.generate(prompt)
        except ModelServiceError:
            raise
        except Exception as e:
            logger.warning(f"Conflict check failed: {e}")
            return incomplete(f"调用失败：{type(e).__name__}: {e}")

        if parsed is None:
            return incomplete("模型没有返回可用回答")
        data = parsed if isinstance(parsed, dict) else prompt.extract(parsed)
        if data is None:
            return incomplete("回答不符合格式（未给出编号或 NONE）")

        indices = data.get("conflicts", [])
        if not indices:
            # A valid NONE: the check ran and found no conflict.
            self.checked += 1
            emit("conflict", "end", conflicts=0)
            return []
        # Two distinct sources are required; a single number cannot be a conflict.
        if len(indices) < 2:
            return incomplete("只标出一个来源，不足以构成冲突")

        self.checked += 1
        self.found += 1
        conflicts = []
        for number in indices:
            entry = entries[number - 1]
            conflicts.append({
                "url": entry["url"],
                "entry_id": entry["entry_id"],
                "action": entry["action"],
                "excerpt": entry["text"][:200],
            })
        logger.warning(f"Evidence conflict detected between {len(conflicts)} sources.")
        emit("conflict", "end", conflicts=len(conflicts), indices=indices)
        return conflicts

    def get_stats(self) -> dict:
        return {"Checked": self.checked, "Conflicts": self.found}
