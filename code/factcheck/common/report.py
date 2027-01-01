import re as _re
from dataclasses import dataclass
from typing import Collection
from pathlib import Path
import json
import shutil

import numpy as np
from PIL.Image import open as pillow_open
from markdown_pdf import MarkdownPdf, Section

from factcheck.common import Action, Claim, Label, Evidence
from factcheck.common.evidence import QUALITY_LABELS
from factcheck.common.fact_index import index_section
from factcheck.common.authority import identify, CATEGORIES
from factcheck.common.provenance import KINDS, RELATIONS, SHOWS, LEVELS, LINKS
from factcheck.common.tool_status import describe
from factcheck.common.label import label_zh, run_status_zh
from factcheck.common.medium import media_registry
from factcheck.utils.sample_id import compute_sample_id
from factcheck.utils.image_evidence import adjacent_photo_text, comparison_note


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
        counts = dict.fromkeys(QUALITY_LABELS, 0)
        reasons = []
        for evidence in graded:
            for verdict in getattr(evidence.quality, "source_verdicts", []) or []:
                counts[verdict.status] = counts.get(verdict.status, 0) + 1
                reasons.extend(verdict.reasons)
            reasons.extend(evidence.quality.reasons)
        parts = [f"{QUALITY_LABELS.get(status, status)} {count}" for status, count in counts.items() if count]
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
        # Runtime state, reported separately from the fact verdict (规约 FC-16).
        self.run_status = "completed"
        self.rounds = []         # per-round decisions, including earlier conflicts
        self.fact_index = []     # stable claim spans with links to individual sources
        self.source_groups = []
        self.source_assessments = {}
        self.claim_scope = {}
        self.tool_status = {}
        self.index_note = ""
        self.conflicts = []      # only conflicts still open at the latest decision
        self.conflict_check_error = None  # why the conflict check could not finish
        self.tool_failures = 0   # search calls that errored during this claim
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
                        "image_comparison": source.image_comparison,
                        "action": item.action.name,
                        "quality": verdict.to_dict() if verdict is not None else None,
                        "provenance": getattr(source, "provenance", None),
                        "assessment": self.source_assessments.get(verdict.entry_id) if verdict else None,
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
            "run_status": self.run_status,
            "run_status_zh": run_status_zh(self.run_status),
            "claim": self.claim.text,
            "verdict": self.verdict.name if self.verdict else None,
            "verdict_zh": label_zh(self.verdict),
            "justification": self.justification,
            "open_issues": self.get_open_issues(),
            "conflicts": self.conflicts,
            "rounds": self.rounds,
            "fact_index": self.fact_index,
            "index_note": self.index_note,
            "conflict_check_error": self.conflict_check_error,
            "tool_failures": self.tool_failures,
            "tool_status": self.tool_status,
            "source_groups": self.source_groups,
            "source_assessments": self.source_assessments,
            "claim_scope": self.claim_scope,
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
        counts = dict.fromkeys(QUALITY_LABELS, 0)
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
                # No per-source records (e.g. an empty search batch) must not inflate the
                # source counts; the batch counter above already records it.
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

    def get_open_issues(self) -> list[str]:
        """Lists what is still unresolved, so the report does not hide its gaps."""
        issues: list[str] = []
        quality = self.get_evidence_quality()
        counts = dict(quality.get("counts") or {})
        if quality.get("batches") and not any(counts.values()):
            # Evidence without per-source records: fall back to the batch statuses.
            for block in self.record:
                if not isinstance(block, EvidenceBlock):
                    continue
                for evidence in block.evidences:
                    if evidence.quality is not None:
                        counts[evidence.quality.status] = counts.get(evidence.quality.status, 0) + 1
        if self.verdict == Label.NEI:
            issues.append("核验正常完成，但有效证据不足以支持或反驳该主张")
        if counts.get("excluded"):
            issues.append(f"{counts['excluded']} 条来源被剔除，原因见报告的来源明细")
        if self.conflicts:
            issues.append(f"有 {len(self.conflicts)} 条已采纳证据存在尚未解决的关键冲突")
        if self.conflict_check_error:
            issues.append(f"证据冲突检查未完成（{self.conflict_check_error}），可能仍有未发现的冲突")
        if self.tool_failures:
            issues.append(f"本次有 {self.tool_failures} 次检索调用失败")
        if quality.get("batches") and not counts.get("accepted"):
            issues.append("缺少可独立支撑结论的证据" if counts.get("low_weight") else "没有任何来源通过证据质量检查")
        return issues

    def decision_sources(self) -> dict:
        """Stable source ids for this claim. Never identify evidence by URL alone."""
        refs = {image.reference for image in self.claim.images}
        sources = {}
        for block in self.record:
            if not isinstance(block, EvidenceBlock):
                continue
            for evidence in block.evidences:
                if not evidence.is_useful():
                    continue
                grades = {v.entry_id: v.status for v in getattr(evidence.quality, "source_verdicts", ())
                          if v.entry_id}
                for source in getattr(evidence.raw, "sources", ()):
                    key = getattr(source, "quality_entry_id", None)
                    grade = grades.get(key)
                    if grade not in {"accepted", "low_weight"} or not source.is_relevant():
                        continue
                    photo = getattr(source.query, "image", None)
                    ref = getattr(photo, "reference", None) or getattr(source, "compared_input", None)
                    comparison = (source.image_comparison or {}) if ref in refs else {}
                    nearby = adjacent_photo_text(source.text, comparison) if grade == "accepted" else ""
                    sources[key] = dict(url=source.url, title=source.title, quality=grade,
                                        action=evidence.action.name, summary=source.summary.text,
                                        provenance=getattr(source, "provenance", None) or dict(
                                            publisher=identify(source.url), kind="unknown", basis="unknown",
                                            quote="", attribution="", origin="", origin_url=""),
                                        adjacent_text=nearby,
                                        image=comparison.get("status", "not_checked"),
                                        figure_caption=comparison.get("figure_caption", ""))
        return sources

    def has_accepted_evidence(self) -> bool:
        """True if at least one usable source survived the quality gate.

        For graded search results, a summary and at least one ``accepted`` source
        are required. Low-weight sources provide background only."""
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
                # Only sources that passed every check may support a definite verdict;
                # Low-weight sources cannot supply the summary for another source.
                accepted = {v.entry_id for v in verdicts if v.status == "accepted" and v.entry_id}
                if any(getattr(s, "quality_entry_id", None) in accepted and s.is_relevant()
                       for s in getattr(evidence.raw, "sources", ())):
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

        # Only references that cannot be resolved are dropped; valid images are already
        # converted to markdown links above and stay in the exported report.
        def _drop_unresolved(match):
            return match.group(0) if match.group(0) in prepared else "[图片]"

        # Also catches non-numeric leftovers such as "<image:k>".
        report_str = _re.sub(r"<(?:image|video|audio):[^>\s]+>", _drop_unresolved, report_str)

        # Save the Markdown file
        with open(directory / "report.md", "w", encoding="utf-8") as f:
            f.write(report_str)

        # Save a rendered PDF
        pdf = MarkdownPdf(toc_level=0)
        pdf.add_section(Section(report_str, toc=False, root=directory.as_posix()))

        # Quoted pages can include links such as "Skip to content" whose
        # destinations exist only on the original site. PyMuPDF rejects the
        # entire report for one dangling anchor. Keep the rendered text,
        # working internal links and external URLs, including URL fragments.
        positions = getattr(pdf, "hrefs", ())
        anchors = {pos.id for pos in positions if pos.open_close & 1 and pos.id}
        for pos in positions:
            if (pos.href or "").startswith("#") and pos.href[1:] not in anchors:
                pos.href = None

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
                with pillow_open(source) as image:
                    image.convert("RGB").save(converted, "JPEG", quality=92)
                return converted.name
            except Exception as e:
                print(f"Warning: could not convert '{source}' to JPEG: {e}")
        try:
            shutil.copy(source, media_dir / source.name)
        except Exception as e:
            print(f"Warning: could not copy media '{source}': {e}")
        return source.name

    def __str__(self):
        doc_str = (f'> Sample ID: `{self.sample_id}`\n'
                   f'> 运行状态：{run_status_zh(self.run_status)}\n\n'
                   f'## Claim\n{self.claim}')
        if self.record:
            doc_str += "\n\n" + "\n\n".join([str(block) for block in self.record])
        doc_str += index_section(self.fact_index)
        if self.index_note:
            doc_str += "\n\n" + self.index_note
        if self.verdict:
            for decision in self.rounds:
                if decision["resolved"]:
                    doc_str += f"\n\n## 第 {decision['iteration']} 轮回查\n结合新增来源比对后，原冲突已消解。"
                feedback = decision["feedback"]
                if feedback:
                    doc_str += (f"\n\n## 第 {decision['iteration']} 轮裁决反馈"
                                f"\n- 证据缺口 · {feedback['gap']}"
                                f"\n- 补查方向 · {feedback['next_search']}")
                    for item in decision["conflicts"]:
                        doc_str += f"\n- 当轮争议来源 · {item['url']} — {item['excerpt']}"
                    if decision["repeat"]:
                        doc_str += "\n- 已返回规划，保留本轮记录"
                    elif decision["stop_reason"] == "limit":
                        doc_str += "\n- 已达到轮次上限，停止回查"
                    else:
                        doc_str += "\n- 未规划出新动作，停止回查"
            doc_str += f"\n\n### Verdict: {self.verdict.name}（{label_zh(self.verdict)}）"
        if self.justification:
            doc_str += f"\n\n### Justification\n{self.justification}"
        if self.verdict and self.tool_status:
            doc_str += "\n\n## 检索工具与证据贡献\n" + "\n".join(
                "- " + describe(item) for item in self.tool_status.values())
        if self.verdict and self.source_groups:
            doc_str += self.get_origins_section()
        doc_str += self.get_sources_section()
        doc_str += self.get_issues_section()
        # Media references stay intact here: this string is also used to build prompts,
        # and removing them would hide the input image from the model.
        return doc_str

    def get_origins_section(self):
        sources = self.decision_sources()
        lines = ["\n\n## 来源与证明范围"]
        scope = self.claim_scope
        if scope.get("level") in LEVELS:
            predicate = _re.sub(r"[\[\]<>*_]", " ", scope["predicate"])
            lines.append(f"本次核对「{predicate}」，要确认的是{LEVELS[scope['level']]}。\n")
        lines.append("同组材料按同一条消息看待，组号不同不保证独立。"
                     "A 为领域相关机构，B 为媒体，C 为一般来源，D 仅供参考，U 未收录。"
                     "初筛采纳仅表示可供分析，页面等级不决定真伪。")
        for group in self.source_groups:
            lines.append(f"\n**{group['id']}**\n")
            for key in group["sources"]:
                a, p = self.source_assessments[key], sources[key]["provenance"]
                pub = p["publisher"]
                lines.append(f"- {key} · {pub['domain']} · {CATEGORIES[pub['category']]} · "
                             f"{a['grade']} · {KINDS[p['kind']]} · {RELATIONS[a['relation']]} · {SHOWS[a['shows']]}")
                for link in a.get("links", []):
                    lines.append(f"  - 与 {link['source']} 同组 · {LINKS[link['basis']]}")
                for title, value in (("出处", p["attribution"]), ("参与方原文", p.get("participation")),
                                     ("引文", a["quote"])):
                    if value:
                        literal = _re.sub(r"[\[\]<>*_]", " ", value)
                        lines.append(f"  - {title} · {literal}")
        return "\n".join(lines)

    def get_sources_section(self) -> str:
        """Lists every kept and dropped source with its verdict, mirroring result.json."""
        kept_lines, dropped_lines = [], []
        for block in self.record:
            if not isinstance(block, EvidenceBlock):
                continue
            for evidence in block.evidences:
                verdicts = list(getattr(evidence.quality, "source_verdicts", []) or [])
                by_entry = {verdict.entry_id: verdict for verdict in verdicts if verdict.entry_id}
                for source in getattr(evidence.raw, "sources", None) or []:
                    entry_id = getattr(source, "quality_entry_id", None)
                    verdict = by_entry.get(entry_id)
                    status = verdict.status if verdict else "accepted"
                    ident = f" {entry_id}" if entry_id else ""
                    kept_lines.append(f"- [{QUALITY_LABELS.get(status, status)}]{ident} {source.url}")
                    if source.image_comparison:
                        kept_lines.append("  - " + comparison_note(source.image_comparison))
                for verdict in verdicts:
                    if verdict.status in ("excluded", "downgraded"):
                        reason = verdict.reasons[0] if verdict.reasons else ""
                        label = QUALITY_LABELS.get(verdict.status, verdict.status)
                        dropped_lines.append(f"- [{label}] {verdict.url} {reason}".strip())
        if not kept_lines and not dropped_lines:
            return ""
        lines = ["\n\n## 来源清单"] + kept_lines
        if dropped_lines:
            lines.append("\n被剔除或未采用的来源：")
            lines.extend(dropped_lines)
        return "\n".join(lines)
    def get_issues_section(self) -> str:
        issues = self.get_open_issues()
        if not issues:
            return ""
        return "\n\n## 未解决的问题\n" + "\n".join(f"- {issue}" for issue in issues)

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
