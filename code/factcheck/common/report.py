from dataclasses import dataclass
from typing import Collection
from pathlib import Path
import json
import shutil

import numpy as np
from PIL.Image import open as pillow_open
from markdown_pdf import MarkdownPdf, Section

from factcheck.common import Action, Claim, Label, Evidence
from factcheck.common.medium import media_registry
from factcheck.utils.sample_id import compute_sample_id


@dataclass
class ReasoningBlock:
    text: str

    def __str__(self):
        return self.text if self.text else "None"


@dataclass
class ActionsBlock:
    actions: list[Action]

    def __str__(self):
        actions_str = "\n".join([str(a) for a in self.actions])
        return f"## Actions\n```\n{actions_str}\n```"


@dataclass
class EvidenceBlock:
    evidences: Collection[Evidence]

    def __str__(self):
        any_is_useful = np.any([e.is_useful() for e in self.evidences])
        if not any_is_useful:
            summary = "No new evidence found."
        else:
            summary = "\n\n".join([str(e) for e in self.evidences if e.is_useful()])
        return f"## Evidence\n{summary}{self.get_quality_note()}"

    def get_quality_note(self) -> str:
        """Compact record of what the quality gate accepted, kept for review or dropped."""
        graded = [e for e in self.evidences if e.quality is not None]
        if not graded:
            return ""
        counts = {"accepted": 0, "pending": 0, "downgraded": 0, "excluded": 0}
        reasons = []
        for evidence in graded:
            for verdict in getattr(evidence.quality, "source_verdicts", []) or []:
                counts[verdict.status] = counts.get(verdict.status, 0) + 1
                reasons.extend(verdict.reasons)
            reasons.extend(evidence.quality.reasons)
        labels = {"accepted": "采纳", "pending": "待核实", "downgraded": "降级", "excluded": "排除"}
        parts = [f"{labels[status]} {count}" for status, count in counts.items() if count]
        total = sum(counts.values())
        note = (f"\n\n> 证据质量检查：共 {total} 条来源（" + "、".join(parts)
                + f"），检索批次 {len(graded)} 次。")
        if reasons:
            unique = list(dict.fromkeys(reasons))[:5]
            note += "\n> " + "\n> ".join(f"- {reason}" for reason in unique)
        return note

    @property
    def num_useful_evidences(self):
        n_useful = 0
        for e in self.evidences:
            if e.is_useful():
                n_useful += 1
        return n_useful

    def get_useful_evidences_str(self) -> str:
        if self.num_useful_evidences > 0:
            useful_evidences = [str(e) for e in self.evidences if e.is_useful()]
            return "\n\n".join(useful_evidences)
        else:
            return "No new useful evidence!"


class Report:
    """An (incrementally growing) document, recording the fact-check. It contains
    information like the claim, retrieved evidence, and all intermediate reasoning."""

    claim: Claim
    record: list  # contains intermediate reasoning and evidence, organized in blocks
    verdict: Label = None
    justification: str = None

    def __init__(self, claim: Claim):
        self.claim = claim
        self.record = []
        # Stable across runs, unlike the run id which is derived from the start time.
        self.sample_id = compute_sample_id(claim.text, [image.path_to_file for image in claim.images])
        # if claim.original_context.interpretation:
        #     self.add_reasoning("## Interpretation\n" + claim.original_context.interpretation)

    def to_result(self, extra: dict = None) -> dict:
        """Returns a machine-readable summary: sample, verdict, evidence and reasoning.

        Every kept source carries its own verdict; sources that the quality gate dropped
        are listed separately so the filtering stays auditable."""
        evidence, dropped = [], []
        for block in self.record:
            if not isinstance(block, EvidenceBlock):
                continue
            for item in block.evidences:
                verdicts = list(getattr(item.quality, "source_verdicts", []) or [])
                by_entry = {verdict.entry_id: verdict for verdict in verdicts if verdict.entry_id}
                by_url = {}
                for verdict in verdicts:
                    by_url.setdefault(verdict.url, verdict)

                kept_sources = getattr(item.raw, "sources", None) or []
                matched_entries = set()
                for source in kept_sources:
                    # Match on the per-candidate id first: two different texts from the
                    # same URL must not inherit each other's verdict.
                    entry_id = getattr(source, "quality_entry_id", None)
                    verdict = by_entry.get(entry_id) if entry_id else None
                    if verdict is None:
                        verdict = by_url.get(source.url)
                    if verdict is not None:
                        matched_entries.add(verdict.entry_id)
                    evidence.append({
                        "url": source.url,
                        "title": source.title,
                        "date": source.date.isoformat() if source.date else None,
                        "summary": source.summary.text if source.summary else None,
                        "action": item.action.name,
                        "quality": verdict.to_dict() if verdict is not None else None,
                    })

                for verdict in verdicts:
                    if verdict.entry_id:
                        still_kept = verdict.entry_id in matched_entries
                    else:
                        still_kept = verdict.url in {source.url for source in kept_sources}
                    if not still_kept:
                        dropped.append({**verdict.to_dict(), "action": item.action.name})

        result = {
            "sample_id": self.sample_id,
            "claim": self.claim.text,
            "verdict": self.verdict.name if self.verdict else None,
            "justification": self.justification,
            "actions": [str(action) for action in self.get_all_actions()],
            "evidence": evidence,
            "dropped_sources": dropped,
            "evidence_quality": self.get_evidence_quality(),
            "reasoning": self.get_all_reasoning(),
        }
        if extra:
            result.update(extra)
        return result

    def get_evidence_quality(self) -> dict:
        """Aggregates the per-source verdicts; batches and sources are counted apart."""
        counts = {"accepted": 0, "pending": 0, "downgraded": 0, "excluded": 0}
        reasons, batches, empty_batches = [], 0, 0
        for block in self.record:
            if not isinstance(block, EvidenceBlock):
                continue
            for evidence in block.evidences:
                if evidence.quality is None:
                    continue
                batches += 1
                verdicts = getattr(evidence.quality, "source_verdicts", []) or []
                for verdict in verdicts:
                    counts[verdict.status] = counts.get(verdict.status, 0) + 1
                    reasons.extend(verdict.reasons)
                reasons.extend(evidence.quality.reasons)
                if not verdicts or all(verdict.status == "excluded" for verdict in verdicts):
                    empty_batches += 1
        return {
            "counts": counts,
            "sources_total": sum(counts.values()),
            "batches": batches,
            "batches_without_usable_source": empty_batches,
            "reasons": list(dict.fromkeys(reasons)),
        }

    def has_accepted_evidence(self) -> bool:
        """True if at least one usable source survived the quality gate.

        Sources marked ``pending`` still count: they were kept because a check could not
        be completed, not because they were found to be bad."""
        for block in self.record:
            if not isinstance(block, EvidenceBlock):
                continue
            for evidence in block.evidences:
                if not evidence.is_useful():
                    continue
                if evidence.quality is None:
                    return True
                verdicts = getattr(evidence.quality, "source_verdicts", []) or []
                if not verdicts:
                    return True  # result without sources, e.g. a non-search tool
                if any(verdict.status != "excluded" for verdict in verdicts):
                    return True
        return False

    def save_result(self, directory: str | Path, extra: dict = None) -> Path:
        """Writes the machine-readable result next to the report and returns its path."""
        directory = Path(directory)
        directory.mkdir(exist_ok=True, parents=True)
        path = directory / "result.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_result(extra), f, ensure_ascii=False, indent=2, default=str)
        return path

    def save_to(self, directory: str | Path):
        """Saves the Report to the specified directory. Exports the raw
        Markdown report, all referenced media files, and a rendered PDF."""
        directory = Path(directory)
        directory.mkdir(exist_ok=True, parents=True)

        report_str = str(self)
        media_dir = directory / "media"
        media_dir.mkdir(exist_ok=True)

        # Copy all referenced media next to the report and point the report at the
        # copy. Formats the PDF renderer cannot embed (e.g. webp) become JPEG.
        prepared: dict[str, str] = {}
        for medium in media_registry.get_media_from_text(report_str):
            prepared[medium.reference] = self._prepare_medium(medium, media_dir)

        for reference, filename in prepared.items():
            report_str = report_str.replace(reference, f"![image](media/{filename})")

        # Save the Markdown file
        with open(directory / "report.md", "w") as f:
            f.write(report_str)

        # Save a rendered PDF
        pdf = MarkdownPdf(toc_level=0)
        pdf.add_section(Section(report_str, toc=False, root=directory.as_posix()))

        pdf.meta["title"] = "Fact-Check Report"
        pdf.save(directory / "report.pdf")

    @staticmethod
    def _prepare_medium(medium, media_dir: Path) -> str:
        """Copies a medium into the report folder, converting formats the PDF renderer
        cannot embed. Returns the file name the report should reference."""
        source = medium.path_to_file
        if source.suffix.lower() not in {".jpg", ".jpeg", ".png", ".gif", ".bmp"}:
            try:
                converted = media_dir / f"{source.stem}.jpg"
                pillow_open(source).convert("RGB").save(converted, "JPEG", quality=92)
                return converted.name
            except Exception as e:
                print(f"Warning: could not convert '{source}' to JPEG: {e}")
        try:
            shutil.copy(source, media_dir / source.name)
        except Exception as e:
            print(f"Warning: could not copy media '{source}': {e}")
        return source.name

    def __str__(self):
        doc_str = f'> Sample ID: `{self.sample_id}`\n\n## Claim\n{self.claim}'
        if self.record:
            doc_str += "\n\n" + "\n\n".join([str(block) for block in self.record])
        if self.verdict:
            doc_str += f"\n\n### Verdict: {self.verdict.name}"
        if self.justification:
            doc_str += f"\n\n### Justification\n{self.justification}"
        return doc_str

    def add_reasoning(self, text: str):
        self.record.append(ReasoningBlock(text))

    def add_actions(self, actions: list[Action]):
        self.record.append(ActionsBlock(actions))

    def add_evidence(self, evidences: Collection[Evidence]):
        self.record.append(EvidenceBlock(evidences))

    def get_all_reasoning(self) -> list[str]:
        reasoning_texts = []
        for block in self.record:
            if isinstance(block, ReasoningBlock):
                reasoning_texts.append(block.text)
        return reasoning_texts

    def get_all_actions(self) -> list[Action]:
        all_actions = []
        for block in self.record:
            if isinstance(block, ActionsBlock):
                all_actions.extend(block.actions)
        return all_actions
