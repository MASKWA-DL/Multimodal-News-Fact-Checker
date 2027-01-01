from typing import Any

from factcheck.common import Report, Label
from factcheck.common.events import emit
from factcheck.common.provenance import support_gap
from factcheck.procedure.procedure import Procedure


class DynamicSummary(Procedure):
    def __init__(self, max_iterations: int = 3, conflict_checker=None, **kwargs):
        super().__init__(**kwargs)
        self.max_iterations = max_iterations
        self.conflict_checker = conflict_checker

    def _feedback(self, doc: Report, reason: str) -> dict:
        fields = self.judge.latest_feedback
        if reason == "conflict":
            gap = "已采纳来源对同一关键事实存在分歧"
            search = "查找能解释争议双方差异的独立原始记录或更正声明"
        elif reason == "no_evidence":
            gap = "尚无通过质检的可用证据"
            search = "更换检索词，寻找能直接核实主张的一手来源"
        else:
            gap = self.judge.get_latest_reasoning().split("Final Verdict:")[0].strip()[:400]
            search = "围绕缺失事实查找独立来源，避免重复已有查询"
        return {"reason": reason, "gap": fields.get("gap") or gap or "关键事实未证实",
                "next_search": fields.get("next_search") or search,
                "sources": [item["url"] for item in doc.conflicts]}

    def apply_to(self, doc: Report) -> (Label, dict[str, Any]):
        label = Label.NEI
        for n_iterations in range(1, self.max_iterations + 1):
            emit("planner", "start", iteration=n_iterations, limit=self.max_iterations,
                 feedback=doc.rounds[-1]["feedback"] if doc.rounds else None)
            actions, reasoning = self.planner.plan_next_actions(doc)
            emit("planner", "end", iteration=n_iterations, actions=[str(action) for action in actions],
                 explanation=reasoning)
            if len(reasoning) > 32:  # Only keep substantial reasoning
                doc.add_reasoning(reasoning)
            if actions:
                doc.add_actions(actions)
                evidences = self.actor.perform(actions, doc)
                doc.add_evidence(evidences)  # even if no evidence, add empty evidence block for the record
                emit("summarizer", "start", iteration=n_iterations, batches=len(evidences))
                synthesis = self._develop(doc)
                emit("summarizer", "end", iteration=n_iterations, summary=synthesis,
                     fact_index=doc.fact_index, index_note=doc.index_note, source_groups=doc.source_groups,
                     source_assessments=doc.source_assessments, claim_scope=doc.claim_scope)
            checker = self.conflict_checker
            had_conflict = bool(doc.conflicts)
            if checker is not None:
                doc.conflicts = checker.find_conflicts(doc, str(doc.claim.text))
                doc.conflict_check_error = checker.last_error

            final = n_iterations == self.max_iterations or not actions
            emit("judge", "start", iteration=n_iterations, final=final, conflicts=len(doc.conflicts))
            initial = self.judge.judge(doc, is_final=final)
            reason = None
            gap = support_gap(doc, self.judge.latest_grounding) if initial == Label.SUPPORTED else None
            if doc.conflicts:
                reason = "conflict"
            elif checker is not None and not doc.has_accepted_evidence():
                reason = "no_evidence"
            elif gap:
                reason = "scope"
            elif initial == Label.NEI:
                reason = "insufficient"
            label = Label.NEI if reason else initial
            feedback = self._feedback(doc, reason) if reason else None
            if reason == "scope":
                feedback.update(gap=gap, next_search=doc.claim_scope.get("next_search") or
                                "查找直接记录实际结果的原始文件或另一当事方确认，避开已有公告和转载")
            repeat = label == Label.NEI and not final
            stop = None
            if not repeat:
                stop = "decided" if not reason else ("no_actions" if not actions else "limit")
            decision = dict(iteration=n_iterations, initial_verdict=initial.name,
                            initial_basis=getattr(self.judge, "latest_basis", None),
                            grounding=getattr(self.judge, "latest_grounding", None),
                            review=getattr(self.judge, "review", None),
                            verdict=label.name, feedback=feedback, repeat=repeat,
                            resolved=had_conflict and not doc.conflicts,
                            stop_reason=stop, explanation=self.judge.get_latest_reasoning())
            doc.rounds.append({**decision, "conflicts": doc.conflicts,
                               "fact_index": doc.fact_index, "index_note": doc.index_note,
                               "source_groups": doc.source_groups, "source_assessments": doc.source_assessments,
                               "claim_scope": doc.claim_scope,
                               "conflict_check_error": doc.conflict_check_error,
                               "comparable_sources": checker.comparable_sources if checker else 0})
            emit("judge", "end", final=final, **decision)
            if not repeat:
                break
        return label, {}
