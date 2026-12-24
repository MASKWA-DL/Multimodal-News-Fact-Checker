"""Check traceability and duplicates independently of the claim.

A different place, date or subject may reveal a miscaptioned photo. Only the
later analysis and judgement compare source accounts with the claim.
"""
import hashlib
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from urllib.parse import urlparse

from factcheck.common import EvidenceQuality, logger
from factcheck.common.events import emit
from factcheck.utils.parsing import strip_media_refs

MIN_CONTENT_LENGTH = 40
DUPLICATE_SIMILARITY = 0.85  # above this, a source is flagged for review (never deleted)
COMPARE_PREFIX = 600

WHITESPACE = re.compile(r"\s+")
_MARKDOWN_LINK = re.compile(r"!?\[[^\[\]\r\n]{0,650}\]\([^\r\n)]{1,2300}\)")

STATUS_ACCEPTED = "accepted"
STATUS_LOW_WEIGHT = "low_weight"      # Background only. No follow-up task.
STATUS_DOWNGRADED = "downgraded"
STATUS_EXCLUDED = "excluded"


@dataclass
class SourceVerdict:
    """Quality verdict of a single candidate source (kept or dropped).

    ``entry_id`` identifies the candidate within one search batch, so two different
    texts from the same URL keep separate, non-interchangeable records."""
    url: str
    title: str
    status: str
    checks: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    entry_id: str = ""

    def to_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "url": self.url,
            "title": self.title,
            "status": self.status,
            "checks": self.checks,
            "reasons": self.reasons,
        }


def _fingerprint(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def _numbers(text: str) -> set[str]:
    """Numbers and years mentioned in the text."""
    return set(re.findall(r"\d+(?:[.,]\d+)?", text or ""))


def _normalize(text: str) -> str:
    """Collapses whitespace so identical reprints compare equal."""
    return WHITESPACE.sub(" ", (text or "").strip())


def is_link_card(text: str) -> bool:
    """A linked thumbnail, linked headline and byline are not an article body."""
    text = strip_media_refs(text or "").strip()
    if not text.startswith("[![") or text.count("](") < 3:
        return False
    # Remove the thumbnail first, then its enclosing link. Preserve captions
    # and substantive paragraphs outside the links in their original language.
    body = _MARKDOWN_LINK.sub(" ", _MARKDOWN_LINK.sub(" ", text))
    return len(re.findall(r"\w", body)) < MIN_CONTENT_LENGTH


class EvidenceChecker:
    """Filters and annotates the sources of search results. One instance per claim."""

    name = "evidence_checker"

    def __init__(self, llm=None, use_model_relevance=None):
        # Legacy callers may pass these arguments. Neither can enable claim filtering.
        self.reset()

    def reset(self):
        self._adopted: set[tuple[str, str]] = set()          # (url, content fingerprint)
        self._adopted_texts: dict[tuple[str, str], str] = {}
        self._adopted_normalized: set[str] = set()           # for exact-match dedupe
        self._batch_no = 0
        self.stats = {"accepted": 0, "low_weight": 0, "downgraded": 0, "excluded": 0,
                      "duplicates": 0, "irrelevant": 0, "batches": 0}

    # ------------------------------------------------------------- basic checks

    @staticmethod
    def _traceability_problem(source) -> str | None:
        """Returns the reason the source cannot be cited, or None if it is fine."""
        url = (getattr(source, "url", "") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return "地址缺失或不可用"
        if len(strip_media_refs(getattr(source, "text", "") or "")) < MIN_CONTENT_LENGTH:
            return f"正文过短（少于 {MIN_CONTENT_LENGTH} 字符），无法作为证据正文"
        return None

    @staticmethod
    def _similarity(left: str, right: str) -> float:
        return SequenceMatcher(None, (left or "")[:COMPARE_PREFIX], (right or "")[:COMPARE_PREFIX]).ratio()

    def _relation_to_adopted(self, source) -> str:
        """'same' (a confirmed reprint), 'related_but_different' (needs review) or 'new'.

        Only identical text counts as a duplicate. Merely similar wording is a hint, not a
        proof: two reports that read alike may still reach opposite conclusions.

        Exact matches are looked up across *all* adopted texts before any similarity is
        considered, so the verdict does not depend on which resembling source happened to
        be stored first."""
        url = (getattr(source, "url", "") or "").strip()
        text = getattr(source, "text", "") or ""
        normalized = _normalize(strip_media_refs(text))

        if (url, _fingerprint(text)) in self._adopted:
            return "same"
        if normalized in self._adopted_normalized:
            return "same"

        for adopted_text in self._adopted_texts.values():
            if self._similarity(text, adopted_text) >= DUPLICATE_SIMILARITY:
                return "related_but_different"
        return "new"

    def _remember(self, source):
        url = (getattr(source, "url", "") or "").strip()
        text = getattr(source, "text", "") or ""
        fingerprint = _fingerprint(text)
        self._adopted.add((url, fingerprint))
        self._adopted_texts[(url, fingerprint)] = text
        self._adopted_normalized.add(_normalize(strip_media_refs(text)))

    def check_result(self, result, doc=None) -> EvidenceQuality:
        """Filters ``result.sources`` in place and returns the verdict summary."""
        sources = getattr(result, "sources", None)
        if sources is None:
            return None

        quality = EvidenceQuality(status=STATUS_ACCEPTED, checks={}, reasons=[])
        verdicts: list[SourceVerdict] = []
        self.stats["batches"] += 1
        self._batch_no += 1
        batch_no = self._batch_no
        emit("quality", "start", total=len(sources), batch=batch_no)

        if not sources:
            quality.status = STATUS_DOWNGRADED
            quality.reasons.append("本次检索没有返回任何来源")
            quality.source_verdicts = verdicts
            self.stats["downgraded"] += 1
            emit("quality", "end", kept=0, total=0, accepted=0, low_weight=0, batch=batch_no,
                 status=quality.status, reasons=quality.reasons, entries=[])
            return quality

        kept = []
        # Track each candidate even when multiple entries share a URL.
        for position, source in enumerate(sources, start=1):
            verdict = SourceVerdict(url=(getattr(source, "url", "") or "").strip(),
                                    title=getattr(source, "title", "") or "",
                                    status=STATUS_ACCEPTED,
                                    entry_id=f"{batch_no}:{position}")
            verdicts.append(verdict)
            problem = self._traceability_problem(source)
            if problem is not None:
                verdict.status = STATUS_EXCLUDED
                verdict.checks["traceable"] = False
                verdict.reasons.append(f"来源不可核实：{problem}")
                continue
            verdict.checks["traceable"] = True
            # Compare only with previously retained content, including this batch.
            relation = self._relation_to_adopted(source)
            if relation == "same":
                self.stats["duplicates"] += 1
                verdict.status = STATUS_DOWNGRADED
                verdict.checks["independent"] = False
                verdict.reasons.append("与已保留来源的正文重复")
                continue
            if relation == "related_but_different":
                verdict.status = STATUS_LOW_WEIGHT
                verdict.checks["independent"] = None
                verdict.reasons.append("与已保留来源文字高度相似，可能是转载，仅供参考")
            if verdict.title and _normalize(strip_media_refs(source.text)) == _normalize(verdict.title):
                verdict.status = STATUS_LOW_WEIGHT
                verdict.reasons.append("仅有标题，缺少正文，仅供参考")
            elif is_link_card(source.text):
                verdict.status = STATUS_LOW_WEIGHT
                verdict.checks["article_body"] = False
                verdict.reasons.append("仅有缩略图、链接和少量文字，无法确认文章正文，仅供参考")
            kept.append((source, verdict))
            try:
                source.quality_entry_id = verdict.entry_id
                source.quality_low_weight = verdict.status == STATUS_LOW_WEIGHT
            except AttributeError:
                pass
            self._remember(source)  # so later copies in this run are recognised

        result.sources = [source for source, _ in kept]

        # Dropped candidates stay in the audit trail, but do not grade the survivors.
        if not kept:
            quality.status = STATUS_EXCLUDED
        elif all(verdict.status == STATUS_LOW_WEIGHT for _, verdict in kept):
            quality.status = STATUS_LOW_WEIGHT
        quality.reasons.extend(reason for verdict in verdicts for reason in verdict.reasons)
        quality.source_verdicts = verdicts

        if len(result.sources) < len(sources):
            logger.log(f"证据质量：{len(sources) - len(result.sources)}/{len(sources)} 条来源被剔除。")
        emit("quality", "end", kept=len(result.sources), total=len(sources),
             status=quality.status, batch=batch_no, entries=[v.to_dict() for v in verdicts],
             accepted=sum(verdict.status == STATUS_ACCEPTED for _, verdict in kept),
             low_weight=sum(verdict.status == STATUS_LOW_WEIGHT for _, verdict in kept))
        return quality

    def summary(self) -> dict:
        return dict(self.stats)
