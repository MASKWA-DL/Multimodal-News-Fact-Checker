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
        self.comparable_sources = 0
        self.last_error: str | None = None

    def _accepted_sources(self, doc) -> list[dict]:
        """Every source that passed the quality gate, one entry per source."""
        entries = []
        for block in doc.record:
            for evidence in getattr(block, "evidences", []) or []:
                if not evidence.is_useful():
                    continue
                verdicts = getattr(getattr(evidence, "quality", None), "source_verdicts", []) or []
                # Older mixed batches could be marked excluded despite accepted entries.
                # Only fall back to the batch flag when no individual verdicts exist.
                if not verdicts and not evidence.is_accepted():
                    continue
                by_entry = {verdict.entry_id: verdict for verdict in verdicts if verdict.entry_id}
                for source in getattr(evidence.raw, "sources", None) or []:
                    verdict = by_entry.get(getattr(source, "quality_entry_id", None))
                    if verdicts and (verdict is None or verdict.status != "accepted"):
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
        return entries

    def find_conflicts(self, doc, claim_text: str = None) -> list[dict]:
        """Returns conflict records; sets ``last_error`` when the check could not finish."""
        self.last_error = None
        iteration = len(doc.rounds) + 1
        previous = doc.conflicts
        pool = self._accepted_sources(doc)
        # The report is append-only. Keep disputed excerpts in the comparison
        # even when the first search already filled the entire context window.
        old_count = doc.rounds[-1]["comparable_sources"] if doc.rounds else 0
        self.comparable_sources = len(pool)
        prior_ids = {(c["entry_id"], c["url"]) for c in previous}
        pinned = [e for e in pool[:old_count] if (e["entry_id"], e["url"]) in prior_ids]
        older = [e for e in pool[:old_count] if e not in pinned]
        fresh = pool[old_count:]
        # If the whole window was disputed, include one extra excerpt so a
        # follow-up can still resolve it. Otherwise keep room for an old reference.
        limit = max(self.max_sources, len(pinned) + 1)
        if not pinned and older and len(fresh) >= limit:
            entries = fresh[:limit - 1] + older[:1]
        else:
            entries = (pinned + fresh + older)[:limit]
        if previous and (not fresh or len(pinned) != len(previous)):
            self.last_error = doc.conflict_check_error
            emit("conflict", "skip", iteration=iteration, sources=len(entries),
                 reason="没有可与争议双方共同比对的新来源，保留原冲突")
            return previous
        if len(entries) < 2 or self.llm is None:
            emit("conflict", "skip", iteration=iteration, sources=len(entries),
                 reason="可比对的来源不足两条" if len(entries) < 2 else "未配置冲突检查模型")
            return previous
        emit("conflict", "start", iteration=iteration, sources=len(entries), entries=entries)

        def incomplete(reason):
            self.last_error = reason
            emit("conflict", "error", iteration=iteration, reason=reason)
            return previous

        prompt = ConflictPrompt(claim_text or str(doc.claim), [entry["text"] for entry in entries],
                                previous=len(pinned),
                                new_indices=[i for i, e in enumerate(entries, 1) if e in fresh])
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

        indices = data.get("conflicts")
        if (not isinstance(indices, list)
                or any(type(i) is not int or not 1 <= i <= len(entries) for i in indices)
                or len(set(indices)) != len(indices)):
            return incomplete("冲突来源编号缺失、重复或越界")
        if not indices:
            # A valid NONE: the check ran and found no conflict.
            self.checked += 1
            emit("conflict", "end", iteration=iteration, conflicts=0, resolved=bool(previous))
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
        emit("conflict", "end", iteration=iteration, conflicts=len(conflicts), indices=indices)
        return conflicts

    def get_stats(self) -> dict:
        return {"Checked": self.checked, "Conflicts": self.found}
