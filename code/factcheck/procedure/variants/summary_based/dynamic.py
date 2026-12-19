from typing import Any

from factcheck.common import Report, Label, logger
from factcheck.common.events import emit
from factcheck.procedure.procedure import Procedure


class DynamicSummary(Procedure):
    def __init__(self, max_iterations: int = 3, **kwargs):
        super().__init__(**kwargs)
        self.max_iterations = max_iterations

    def apply_to(self, doc: Report) -> (Label, dict[str, Any]):
        n_iterations = 0
        label = Label.NEI
        while label == Label.NEI and n_iterations < self.max_iterations:
            logger.log("Not enough information yet. Continuing fact-check...")
            n_iterations += 1
            emit("planner", "start", iteration=n_iterations, limit=self.max_iterations)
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
                emit("summarizer", "end", iteration=n_iterations, summary=synthesis)
            is_final_round = n_iterations == self.max_iterations or not actions
            emit("judge", "start", iteration=n_iterations, final=is_final_round)
            label = self.judge.judge(doc, is_final=is_final_round)
            emit("judge", "end", iteration=n_iterations, verdict=label.name, final=is_final_round,
                 explanation=self.judge.get_latest_reasoning())
        return label, {}
