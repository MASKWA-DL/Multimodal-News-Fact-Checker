"""Narrow evidence checks after the general single-photo verdict."""
from pathlib import Path
import re

from factcheck.common import Prompt
from factcheck.utils.parsing import strip_media_refs


def _plain(text):
    return " ".join(strip_media_refs(text or "").split())


def _accepted_excerpts(sources, cited):
    excerpts = {}
    for key in cited:
        entry = sources.get(key)
        if not entry or entry.get("quality") != "accepted":
            continue
        parts = [(entry.get("summary") or "").split("图像比对 ·", 1)[0],
                 entry.get("figure_caption"), entry.get("adjacent_text")]
        snippets = [_plain(part)[:limit] for part, limit in zip(parts, (1800, 350, 600)) if part]
        if any(snippets):
            excerpts[key] = [snippet for snippet in snippets if snippet]
    return excerpts


def _render(excerpts):
    return "\n".join(f"[{key}] " + "\n".join(parts) for key, parts in excerpts.items())


def _is_quote(quote, excerpts, key):
    return 15 <= len(quote) <= 260 and any(quote in s for s in excerpts.get(key, []))


class GroupCoveragePrompt(Prompt):
    """Check the scope of a group attribution, without comparing faces."""
    name = "GroupCoveragePrompt"
    # These phrases can request an extra check, never establish a decision.
    multiple = re.compile(
        r"\b(?:both|neither|men|women|boys|girls|people|persons|individuals|couple|"
        r"pair|suspects|defendants|accused|they|them|these|those|several|two|three|four|five|six|"
        r"seven|eight|nine|ten|(?:[2-9]|[1-9]\d+) (?:of them|of the|who|shown|pictured))"
        r"\b|(?:[二两三四五六七八九几多]|[2-9])(?:位|名|人|个)|他们|她们|二者|双方|各人", re.I)

    def __init__(self, claim, finding, sources, cited):
        self.finding = _plain(finding)
        self.excerpts = _accepted_excerpts(sources, cited)
        body = _render(self.excerpts)
        super().__init__({"[CLAIM]": _plain(claim), "[FINDING]": self.finding, "[EXCERPTS]": body},
                         template_file_path=Path(__file__).with_name("group_coverage.md"))

    def assess(self, response):
        if not isinstance(response, str):
            return None
        match = re.fullmatch(
            r"Scope: (group|individual|unrelated)\nIdentification: (all|incomplete|independent|unknown)\n"
            r"Group: ([^\r\n]+)\nSource: (\d+:\d+|NONE)\nQuote: ([^\r\n]+)",
            response.strip().replace("\r\n", "\n"))
        if not match:
            return None
        scope, coverage, group, key, quote = match.groups()
        if (scope, coverage) != ("group", "incomplete"):
            return {"status": "unchanged"}
        group, quote = (" ".join(s.strip().strip('"').split()) for s in (group, quote))
        if (not 2 <= len(group) <= 240 or group not in self.finding or not self.multiple.search(group)
                or not _is_quote(quote, self.excerpts, key)):
            return None
        return {"status": "incomplete", "group": group, "source": key, "quote": quote}


class CaptionCorrectionPrompt(Prompt):
    """Check whether an independent refutation actually corrects a depicted object."""
    name = "CaptionCorrectionPrompt"
    # A shorter quotation must not drop an explicit assertion of purpose.
    # This only vetoes a supplemental proposal. It never supplies a verdict.
    _intent = re.compile(
        r"\b(?:intend(?:ed|s)?\s+(?:for|to)|meant\s+(?:for|to)|purpose\s+of|"
        r"plans?\s+to|planned\s+(?:for|to)|in order to|aim(?:ed|s)?\s+to)\b"
        r"|打算|意图|旨在|意在|目的是|计划用于|准备用来|拟用于", re.I)
    # A textual entry is evidence of what was written. It cannot by itself
    # establish that the depicted physical item was misidentified.
    _document = re.compile(r"\b(?:infographic|spreadsheet|screenshot|chart|table|document|form)\b"
                           r"|信息图|统计图|截图|表格|文档|表单", re.I)
    _wording = re.compile(r"\b(?:entry|labelled|labeled|wording|word|spelling|spelled|typo|"
                          r"quotation|underlined|text|column|row)\b|字样|文字|拼写|笔误|条目|一栏|下划线", re.I)

    def __init__(self, claim, grounding, sources):
        self.target = grounding["target"]
        self.excerpts = _accepted_excerpts(sources, grounding["sources"])
        super().__init__({"[CLAIM]": claim, "[FINDING]": _plain(grounding["finding"]),
                          "[TARGET]": _plain(self.target), "[EXCERPTS]": _render(self.excerpts)},
                         template_file_path=Path(__file__).with_name("caption_correction.md"))

    def assess(self, response):
        if not isinstance(response, str):
            return None
        response = response.strip().replace("\r\n", "\n")
        if response == "KEEP":
            return {"status": "unchanged"}
        match = re.fullmatch(
            r"Role: (object|creator|action)\nPhrase: (.+)\nSource: (\d+:\d+|\[\d+:\d+\])\n"
            r"Quote: (.+)\nVisual: (.+)\nBasis: wrong_context\nFinal Verdict: miscaptioned", response)
        if not match:
            return None
        role, phrase, key, quote, visual = match.groups()
        key = key.strip("[]")
        phrase, quote = (" ".join(s.strip().strip('"').split()) for s in (phrase, quote))
        if (not re.search(r"\w", phrase) or phrase not in self.target
                or not _is_quote(quote, self.excerpts, key)
                or not 8 <= len(visual) <= 400 or _plain(visual) != " ".join(visual.split())
                or len(visual.splitlines()) != 1 or re.search(r"https?://|Final Verdict:", visual, re.I)):
            return None
        if self._intent.search(self.target) and not self._intent.search(phrase):
            return {"status": "unchanged"}
        if role == "object" and self._document.search(visual) and self._wording.search(visual):
            return {"status": "unchanged"}
        return {"status": "proposed", "role": role, "source": key, "phrase": phrase,
                "quote": quote, "visual": visual}


class CorrectionCheckPrompt(Prompt):
    """Confirm the contradiction and the centrality of its target independently."""
    name = "CorrectionCheckPrompt"

    def __init__(self, claim, finding, proposed):
        super().__init__({"[CLAIM]": _plain(claim), "[FINDING]": _plain(finding),
                          "[PHRASE]": proposed["phrase"], "[QUOTE]": proposed["quote"]},
                         template_file_path=Path(__file__).with_name("correction_check.md"))

    @staticmethod
    def assess(response):
        if not isinstance(response, str):
            return None
        match = re.fullmatch(r"Contradiction: (yes|no)\r?\nCentral: (yes|no)", response.strip())
        if not match:
            return None
        return {"status": "confirmed" if match.groups() == ("yes", "yes") else "unchanged"}
