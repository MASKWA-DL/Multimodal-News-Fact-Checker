"""Detects contradictions between accepted sources before a definite verdict.

The check runs over individual sources (not merged per-search summaries), so two
contradicting reports returned by the same search are still compared. A conflict needs
at least two distinct, in-range source numbers; anything else is recorded as an
unfinished check rather than silently treated as "no conflict".
"""
from factcheck.common import logger
from factcheck.common.events import emit
from factcheck.common.errors import ModelServiceError
from factcheck.prompts.prompts import ConflictPairPrompt, ConflictPrompt
from factcheck.utils.parsing import remove_non_symbols, strip_media_refs


def _compact(text, limit):
    return remove_non_symbols(strip_media_refs((text or "")[:limit * 4]))[:limit]


def _comparison_context(entry):
    # Keep one numbered record per source. Its summary can contain the outcome
    # of an investigation missing from the raw page's first few sentences.
    focus = f" | Check claim detail: {entry['focus']}" if entry.get("focus") else ""
    origin = f" | Origin group: {entry['group']} ({entry['relation']}); copies do not corroborate each other." if entry.get("group") else ""
    return (f"Candidate vs input: {entry['image_status']} | Title: {entry['title']}{origin} | "
            f"Source summary: {entry['summary']} | Raw excerpt: {entry['text']}{focus}")


def _fact_focus(facts):
    """Keep opposing accounts of the same detail together. The model checks them afresh."""
    priority, passages = {}, {}
    for fact in sorted(facts, key=lambda f: f["coverage"] != "disputed"):
        for stance in ("support", "oppose"):
            matching = [link for link in fact["links"] if link["stance"] == stance]
            if matching and fact["coverage"] == "disputed":
                priority.setdefault(matching[0]["source"], len(priority))
            for link in matching:
                passages.setdefault(link["source"], (fact["text"], link["quote"]))
    return priority, passages


def _diversify(entries, pool, pinned, priority, fresh):
    """Keep disputes, image links and both sides of a fact. Fill remaining places
    with distinct origin groups before using further copies of the same release."""
    if len(entries) >= len(pool) or not any(e.get("group") for e in pool):
        return entries
    selected = list(pinned)
    remaining = [e for e in entries if e not in pinned] + [e for e in pool if e not in entries]
    for e in remaining:
        if len(selected) == len(entries):
            break
        if e["entry_id"] in priority or e["image_status"] in ("aligned", "pixel_equal"):
            selected.append(e)
    if pinned and fresh and not any(e in fresh for e in selected):
        if len(selected) == len(entries):
            selected.pop()
        selected.append(fresh[0])
    used = {e["group"] for e in selected if e.get("group")}
    for e in remaining:
        if len(selected) == len(entries):
            break
        if e not in selected and e["group"] not in used:
            selected.append(e)
            if e["group"]:
                used.add(e["group"])
    for e in remaining:
        if len(selected) == len(entries):
            break
        if e not in selected:
            selected.append(e)
    # Preserve order for the conflict prompt's numeric citations.
    return pinned + [e for e in remaining if e in selected]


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
                    if verdicts and (verdict is None or verdict.status != "accepted" or not source.is_relevant()):
                        continue
                    text = strip_media_refs(getattr(source, "text", "") or "")
                    if len(text) < 40:
                        continue
                    comparison = getattr(source, "image_comparison", None) or {}
                    summary = getattr(getattr(source, "summary", None), "text", "") or ""
                    # The program's comparison is separate from the publisher's account.
                    summary = summary.split("\n图像比对 ·", 1)[0]
                    # Galleries and corrections often identify the relevant item at the end.
                    summary = remove_non_symbols(strip_media_refs(summary))
                    if len(summary) > 1800:
                        summary = summary[:900] + " […] " + summary[-895:]
                    assessment = doc.source_assessments.get(getattr(source, "quality_entry_id", None), {})
                    if assessment.get("grade") == "D":
                        continue
                    entries.append({
                        "group": assessment.get("group"), "relation": assessment.get("relation"),
                        "url": source.url,
                        "entry_id": getattr(source, "quality_entry_id", None),
                        "action": evidence.action.name,
                        "text": _compact(text, self.snippet_len),
                        "title": _compact(getattr(source, "title", ""), 140),
                        "summary": summary,
                        "image_status": comparison.get("status", "not_checked"),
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
        priority, passages = _fact_focus(doc.fact_index)
        for entry in pool:
            if entry["entry_id"] in passages:
                focus, quote = passages[entry["entry_id"]]
                entry.update(focus=focus, text=quote[:self.snippet_len])
        pinned = [e for e in pool[:old_count] if (e["entry_id"], e["url"]) in prior_ids]
        older = [e for e in pool[:old_count] if e not in pinned]
        fresh = pool[old_count:]
        # Keep a previously matched candidate visible when later searches
        # produce many pages on the same topic. Keep pinned sources in place.
        for group in (older, fresh):
            group.sort(key=lambda e: e["image_status"] not in ("aligned", "pixel_equal"))
        # If the whole window was disputed, include one extra excerpt so a
        # follow-up can still resolve it. Otherwise keep room for an old reference.
        limit = max(self.max_sources, len(pinned) + 1)
        if not pinned and older and len(fresh) >= limit:
            entries = fresh[:limit - 1] + older[:1]
        else:
            entries = (pinned + fresh + older)[:limit]
        if priority and len(pool) > limit:
            # Rechecks must retain previous disputes AND at least one new source.
            candidates = sorted(fresh + older, key=lambda e: priority.get(e["entry_id"], len(priority)))
            if pinned and fresh and not any(e in fresh for e in candidates[:limit - len(pinned)]):
                candidates.insert(0, candidates.pop(candidates.index(fresh[0])))
            entries = (pinned + candidates)[:limit]
        entries = _diversify(entries, pool, pinned, priority, fresh)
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

        contexts = [_comparison_context(entry) for entry in entries]
        for attempt in range(2):
            prompt = ConflictPrompt(claim_text or str(doc.claim), contexts,
                                    snippet_len=max(map(len, contexts)), previous=len(pinned),
                                    new_indices=[i for i, e in enumerate(entries, 1) if e in fresh])
            if attempt:
                prompt.text += ("\nOne number alone is invalid. Recheck the common subject and fact. "
                                "Return at least two distinct source numbers or NONE.")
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
            if len(indices) != 1:
                break
        else:
            return incomplete("复核仍只标出一个来源，不足以构成冲突")
        # Before opening a dispute, check what the two sources actually say.
        # Never let this narrow check clear an existing conflict or a larger set.
        if not previous and len(indices) == 2 and len(doc.claim.images) == 1:
            flagged = [entries[i - 1] for i in indices]
            if all(entry["summary"] for entry in flagged):
                records = [e["summary"] + ("\n" + e["text"] if e.get("focus") else "") for e in flagged]
                pair = ConflictPairPrompt(claim_text or str(doc.claim), *records)
                try:
                    review = self.llm.generate(pair, max_attempts=1)
                    review = pair.extract(review) if isinstance(review, str) else pair.validate(review)
                except ModelServiceError:
                    raise
                except Exception as exc:
                    logger.warning(f"Conflict pair check failed: {type(exc).__name__}")
                    review = None
                if not isinstance(review, dict):
                    review = {}
                emit("conflict", "pair_review", iteration=iteration,
                     entries=[e["entry_id"] for e in flagged], relation=review.get("relation", "unavailable"),
                     excerpts=review.get("quotes", []))
                if review.get("relation") == "compatible":
                    indices = []
        if not indices:
            # A valid NONE: the check ran and found no conflict.
            self.checked += 1
            emit("conflict", "end", iteration=iteration, conflicts=0, resolved=bool(previous))
            return []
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
