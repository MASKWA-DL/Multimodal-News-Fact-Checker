"""Quality gate applied to retrieved evidence before it is used in a fact-check.

The gate runs *before* a search result is summarized, so sources rejected here never
reach the summary, the report or the judge. It combines deterministic rules with one
optional batched model judgement:

1. traceability - a source must have a usable http(s) URL and some text
2. independence - the same report is only counted once; near-duplicates are kept when
   they differ in meaning (negation, figures, years) and marked for review instead
3. event match  - one model call per result flags sources about a different matter;
   an unusable or failed answer leaves the sources untouched and is recorded as such

Every source gets its own verdict, including the ones that were dropped, so the audit
trail stays traceable after filtering.
"""
import hashlib
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from urllib.parse import urlparse

from factcheck.common import EvidenceQuality, logger
from factcheck.common.events import emit
from factcheck.common.errors import ModelServiceError
from factcheck.prompts.prompts import EventMatchPrompt
from factcheck.utils.parsing import strip_media_refs

MIN_CONTENT_LENGTH = 40
DUPLICATE_SIMILARITY = 0.85  # above this, a source is flagged for review (never deleted)
COMPARE_PREFIX = 600

WHITESPACE = re.compile(r"\s+")

STATUS_ACCEPTED = "accepted"
STATUS_PENDING = "pending"      # kept, but a check could not be completed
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


class EvidenceChecker:
    """Filters and annotates the sources of search results. One instance per claim."""

    name = "evidence_checker"

    def __init__(self, llm=None, use_model_relevance: bool = True):
        self.llm = llm
        self.use_model_relevance = bool(use_model_relevance and llm is not None)
        self.reset()

    def reset(self):
        self._adopted: set[tuple[str, str]] = set()          # (url, content fingerprint)
        self._adopted_texts: dict[tuple[str, str], str] = {}
        self._adopted_normalized: set[str] = set()           # for exact-match dedupe
        self._batch_no = 0
        self.stats = {"accepted": 0, "pending": 0, "downgraded": 0, "excluded": 0,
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

    # ---------------------------------------------------------- model relevance

    def _different_matter(self, claim_text: str, sources: list):
        """Returns (indices, error). indices is None when the check could not be done."""
        if not self.use_model_relevance or not sources:
            return None, "未启用相关性检查"
        if not claim_text:
            return None, "缺少主张文本"
        prompt = EventMatchPrompt(claim_text, sources)
        try:
            parsed = self.llm.generate(prompt)
        except ModelServiceError:
            raise
        except Exception as e:
            return None, f"调用失败：{type(e).__name__}: {e}"
        if parsed is None:
            return None, "模型没有返回可用回答"
        indices = parsed if isinstance(parsed, dict) else prompt.extract(parsed)
        if indices is None:
            return None, "回答不符合格式（未给出编号或 NONE）"
        return set(indices.get("flagged", [])), None

    # -------------------------------------------------------------------- gate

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
            emit("quality", "end", kept=0, total=0, accepted=0, batch=batch_no,
                 status=quality.status, reasons=quality.reasons, entries=[])
            return quality

        claim_text = None
        if doc is not None and getattr(doc, "claim", None) is not None:
            claim_text = str(doc.claim)

        candidates = []
        # 1. Traceability. Every candidate gets a unique id within the batch, so two
        #    different texts from the same URL never share a record.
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
            candidates.append((source, verdict))

        # 2. Event relevance first: duplicates are only judged among candidates that are
        #    actually about the claim, and the answer is a single batched call.
        relevant = []
        flagged, error = self._different_matter(claim_text, [source for source, _ in candidates])
        if error is not None:
            quality.checks["event_match"] = None
            quality.reasons.append(f"事件相关性未能核实（{error}）")
            for source, verdict in candidates:
                verdict.checks["event_match"] = None
                verdict.reasons.append(f"事件相关性待核实（{error}）")
                if verdict.status == STATUS_ACCEPTED:
                    verdict.status = STATUS_PENDING
                relevant.append((source, verdict))
        else:
            for index, (source, verdict) in enumerate(candidates, start=1):
                if index in flagged:
                    self.stats["irrelevant"] += 1
                    verdict.status = STATUS_EXCLUDED
                    verdict.checks["event_match"] = False
                    verdict.reasons.append("与主张所述主题不同")
                else:
                    verdict.checks["event_match"] = True
                    relevant.append((source, verdict))

        # 3. Independence among the relevant candidates. Sources are remembered as they
        #    are accepted, so reprints inside one batch are also recognised.
        kept = []
        for source, verdict in relevant:
            relation = self._relation_to_adopted(source)
            if relation == "same":
                self.stats["duplicates"] += 1
                verdict.status = STATUS_DOWNGRADED
                verdict.checks["independent"] = False
                verdict.reasons.append("与已采用的来源重复（同一地址且正文相同）")
                continue
            if relation == "related_but_different":
                verdict.status = STATUS_PENDING
                verdict.checks["independent"] = None
                verdict.reasons.append("文字高度相似但结论、数字或时间不同，保留并标记待核实")
            kept.append((source, verdict))
            try:
                source.quality_entry_id = verdict.entry_id
            except AttributeError:
                pass
            self._remember(source)  # so later copies in this run are recognised

        result.sources = [source for source, _ in kept]

        counts = {}
        for verdict in verdicts:
            counts[verdict.status] = counts.get(verdict.status, 0) + 1
        for status in (STATUS_EXCLUDED, STATUS_DOWNGRADED, STATUS_PENDING):
            if counts.get(status):
                quality.status = status
                break
        if not result.sources:
            quality.status = STATUS_EXCLUDED
        quality.reasons.extend(reason for verdict in verdicts for reason in verdict.reasons)
        quality.source_verdicts = verdicts

        if len(result.sources) < len(sources):
            logger.log(f"证据质量：{len(sources) - len(result.sources)}/{len(sources)} 条来源被剔除。")
        emit("quality", "end", kept=len(result.sources), total=len(sources),
             status=quality.status, batch=batch_no, entries=[v.to_dict() for v in verdicts],
             accepted=sum(1 for verdict in verdicts if verdict.status == "accepted"))
        return quality

    def summary(self) -> dict:
        return dict(self.stats)
