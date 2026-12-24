from abc import ABC
from typing import Any, Optional

import torch

from factcheck.common import Action, Result, Evidence, MultimediaSnippet, Model
from factcheck.common.events import emit


class Tool(ABC):
    """Base class for all tools."""
    name: str
    actions: list[type(Action)]  # (classes of the) available actions this tool offers
    evidence_checker = None  # optional quality gate, attached by the fact-checker

    def __init__(self, llm: Model = None, device: str | torch.device = None):
        self.device = device
        self.llm = llm

    def perform(self, action: Action, summarize: bool = True, **kwargs) -> Evidence:
        emit("tool", "start", tool=self.name, action=action.name, detail=str(action))
        result = self._perform(action)
        # The gate runs before summarizing so that rejected sources never reach the
        # summary, the report or the judge.
        quality = None
        if self.evidence_checker is not None:
            quality = self.evidence_checker.check_result(result)
        if summarize and getattr(result, "sources", None):
            emit("tool", "summarize", action=action.name, sources=len(result.sources))
        summary = self._summarize(result, **kwargs) if summarize else None
        emit("tool", "end", tool=self.name, action=action.name,
             summary=str(summary) if summary else None,
             reason=getattr(result, "skip_reason", None) or getattr(result, "host_error", None),
             sources=len(getattr(result, "sources", []) or []),
             failed=bool(getattr(result, "failed", False)),
             skipped=bool(getattr(result, "skip_reason", None)))
        return Evidence(result, action, summary=summary, quality=quality)

    def _perform(self, action: Action) -> Result:
        """The actual function executing the action."""
        raise NotImplementedError

    def _summarize(self, result: Result, **kwargs) -> Optional[MultimediaSnippet]:
        """Turns the result into an LLM-friendly summary. May use additional
        context for summarization. Returns None iff the result does not contain any
        (potentially) helpful information."""
        raise NotImplementedError

    def reset(self) -> None:
        """Resets the tool to its initial state (if applicable) and sets all stats to zero."""
        pass

    def get_stats(self) -> dict[str, Any]:
        """Returns the tool's usage statistics as a dictionary."""
        return {}


def get_available_actions(tools: list[Tool], available_actions: Optional[list[Action]]) -> set[type[Action]]:
    actions = set()
    for tool in tools:
        actions.update(tool.actions)
    if available_actions is not None:
        actions = actions.intersection(set(available_actions))
    return actions
