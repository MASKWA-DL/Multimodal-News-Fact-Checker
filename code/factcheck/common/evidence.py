from dataclasses import dataclass, field
from typing import Optional

from factcheck.common.results import Result
from factcheck.common.action import Action
from factcheck.common.medium import MultimediaSnippet


@dataclass
class EvidenceQuality:
    """Result of the quality gate applied to one search result.

    The verdicts are stored per source, including the sources that were dropped, so the
    audit trail stays readable after filtering."""
    status: str  # "accepted", "pending", "downgraded" or "excluded"
    checks: dict[str, Optional[bool]] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    source_verdicts: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "checks": self.checks,
            "reasons": self.reasons,
            "sources": [verdict.to_dict() for verdict in self.source_verdicts],
        }

    def __str__(self) -> str:
        labels = {"accepted": "采纳", "pending": "待核实",
                  "downgraded": "降级", "excluded": "排除"}
        verdict = labels.get(self.status, self.status)
        reason_str = "；".join(self.reasons) if self.reasons else "无"
        return f"证据质量：{verdict}（{reason_str}）"


@dataclass
class Evidence:
    """Any chunk of possibly helpful information found during the
    fact-check. Is typically the output of performing an Action."""
    raw: Result  # The raw output from the executed tool
    action: Action  # The action which led to this evidence
    summary: MultimediaSnippet = None  # Contains the key takeaways for the fact-check, if any
    quality: EvidenceQuality = None  # Filled in by the evidence quality gate, if active

    def is_useful(self) -> Optional[bool]:
        """Returns True if the contained information helps the fact-check."""
        return self.summary is not None

    def is_accepted(self) -> bool:
        """True unless the quality gate excluded the evidence."""
        return self.quality is None or self.quality.status != "excluded"

    def __str__(self):
        action_name = f"### Evidence from `{self.action.name}`\n"
        if self.is_useful():
            return action_name + str(self.summary)
        else:
            return action_name + str(self.raw)
