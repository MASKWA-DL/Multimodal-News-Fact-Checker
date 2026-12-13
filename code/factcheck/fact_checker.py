import json
import multiprocessing
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Sequence, Any

import numpy as np

from factcheck.common import logger, Claim, Content, Report, Label, Medium, Action
from factcheck.common.errors import InputError
from factcheck.common.label import DEFAULT_LABEL_DEFINITIONS
from factcheck.common.modeling import make_model
from factcheck.modules.actor import Actor
from factcheck.modules.claim_extractor import ClaimExtractor
from factcheck.modules.doc_summarizer import DocSummarizer
from factcheck.modules.judge import Judge
from factcheck.modules.evidence_checker import EvidenceChecker
from factcheck.modules.planner import Planner
from factcheck.procedure import get_procedure
from factcheck.tools import *
from factcheck.tools.tool import get_available_actions
from factcheck.utils.console import gray, light_blue, bold, sec2mmss
from factcheck.utils.parsing import MEDIA_REF_REGEX
from factcheck.utils.utils import cleanup_memory


class FactChecker:
    """The core class for end-to-end fact verification."""

    default_procedure = "dynamic"

    def __init__(self,
                 llm: str | Model = "gpt_4o_mini",
                 tools: list[Tool] = None,
                 available_actions: list[Action] = None,
                 search_engines: dict[str, dict] = None,
                 procedure_variant: str = None,
                 interpret: bool = False,
                 decompose: bool = False,
                 decontextualize: bool = False,
                 filter_check_worthy: bool = False,
                 max_iterations: int = 5,
                 max_result_len: int = None,
                 restrict_results_to_claim_date: bool = True,
                 check_evidence_quality: bool = True,
                 classes: Sequence[Label] = None,
                 class_definitions: dict[Label, str] = None,
                 extra_prepare_rules: str = None,
                 extra_plan_rules: str = None,
                 extra_judge_rules: str = None):
        assert not tools or not search_engines, \
            "You are allowed to specify either tools or search engines."

        self.llm = make_model(llm) if isinstance(llm, str) else llm

        self.claim_extractor = ClaimExtractor(llm=self.llm,
                                              prepare_rules=extra_prepare_rules,
                                              interpret=interpret,
                                              decompose=decompose,
                                              decontextualize=decontextualize,
                                              filter_check_worthy=filter_check_worthy)

        if classes is None:
            if class_definitions is None:
                classes = [Label.SUPPORTED, Label.NEI, Label.REFUTED]
                class_definitions = DEFAULT_LABEL_DEFINITIONS
            else:
                classes = list(class_definitions.keys())

        self.extra_prepare_rules = extra_prepare_rules
        self.max_iterations = max_iterations
        self.max_result_len = max_result_len
        self.restrict_results_to_claim_date = restrict_results_to_claim_date

        if tools is None:
            tools = self._initialize_tools(search_engines)

        # Evidence quality gate: attached to every tool so that sources are filtered
        # before they are summarized, reported or shown to the judge.
        self.evidence_checker = EvidenceChecker(llm=self.llm) if check_evidence_quality else None
        if self.evidence_checker is not None:
            for tool in tools:
                tool.evidence_checker = self.evidence_checker

        available_actions = get_available_actions(tools, available_actions)

        # Initialize fact-checker modules
        self.planner = Planner(valid_actions=available_actions,
                               llm=self.llm,
                               extra_rules=extra_plan_rules)

        self.actor = Actor(tools=tools)

        self.judge = Judge(llm=self.llm,
                           classes=classes,
                           class_definitions=class_definitions,
                           extra_rules=extra_judge_rules)

        self.doc_summarizer = DocSummarizer(self.llm)

        if procedure_variant is None:
            procedure_variant = self.default_procedure

        self.procedure = get_procedure(procedure_variant,
                                       llm=self.llm,
                                       actor=self.actor,
                                       judge=self.judge,
                                       planner=self.planner,
                                       max_iterations=self.max_iterations)

    def _initialize_tools(self, search_engines: dict[str, dict]) -> list[Tool]:
        """Loads a default collection of tools."""
        tools = [
            Searcher(search_engines, max_result_len=self.max_result_len, llm=self.llm),
            # CredibilityChecker(),
            # ManipulationDetector(),
        ]

        try:
            tools.append(Geolocator(top_k=10))
        except Exception as e:
            logger.warning(f"Geolocator could not be loaded and will be skipped: {e}")

        return tools

    @staticmethod
    def _validate_claim(claim: Claim) -> None:
        """Rejects empty text and unreadable images before any verification starts,
        so invalid input produces a clear error instead of a bogus verdict."""
        text_only = re.sub(MEDIA_REF_REGEX, "", claim.text).strip()
        if not text_only:
            raise InputError("Input error: the claim text is empty.")
        for image in claim.images:
            try:
                image.ensure_loaded()
                image.image.load()
            except Exception as e:
                raise InputError(
                    f"Input error: cannot read image '{image.path_to_file}': {e}") from e

    def check_content(self, content: Content | str) -> tuple[Label, list[Report], list[dict[str, Any]]]:
        """
        Fact-checks the given content ent-to-end by first extracting all check-worthy claims and then
        verifying each claim individually. Returns the aggregated veracity and the list of corresponding
        fact-checking documents, one doc per claim.
        """
        start = time.time()
        run_dir = Path(logger.target_dir) if logger.target_dir is not None else None
        run_meta = {
            "run_id": run_dir.name if run_dir is not None else None,
            "entry_point": "check_content",
            "status": "running",
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
            "error": None,
            "claim_count": None,
            "completed_claims": 0,
            "failed_claim_index": None,
            "sample_ids": [],
            "verdicts": [],
            "claims": [],
        }

        def save_run_meta():
            if run_dir is None:
                return
            with open(run_dir / "run_meta.json", "w", encoding="utf-8") as f:
                json.dump(run_meta, f, ensure_ascii=False, indent=2, default=str)

        # Registered before anything can fail, so even a crash leaves a record.
        save_run_meta()

        docs, metas = [], []
        index = 0
        try:
            content = Content(content) if isinstance(content, str) else content
            claims = self.claim_extractor.extract_claims(content)
            run_meta["claim_count"] = len(claims)
            run_meta["claims"] = [str(claim) for claim in claims]
            save_run_meta()

            # Verify each single extracted claim
            for index, claim in enumerate(claims, start=1):  # TODO: parallelize
                doc, meta = self.verify_claim(claim)
                docs.append(doc)
                metas.append(meta)
                run_meta["completed_claims"] = index
                run_meta["sample_ids"].append(doc.sample_id)
                run_meta["verdicts"].append(doc.verdict.name if doc.verdict else None)
                save_run_meta()

                if run_dir is not None:
                    # One sub-directory per claim, otherwise every report would be
                    # written next to the others and only the last one would survive.
                    claim_dir = run_dir / f"claim_{index:02d}"
                    doc.save_to(claim_dir)
                    # Same structured export as the single-claim entry, so both
                    # entry points deliver comparable results.
                    doc.save_result(claim_dir, extra={
                        "run_id": run_dir.name,
                        "claim_index": index,
                        "claim_count": len(claims),
                        "report": str(claim_dir / "report.md"),
                    })

            run_meta["status"] = "completed"
        except InputError as e:
            run_meta["status"] = "invalid_input"
            run_meta["error"] = str(e)
            run_meta["failed_claim_index"] = index if index else None
            raise
        except KeyboardInterrupt:
            run_meta["status"] = "interrupted"
            run_meta["error"] = "interrupted before all claims were checked (KeyboardInterrupt)"
            run_meta["failed_claim_index"] = index if index else None
            raise
        except SystemExit as e:
            run_meta["status"] = "exited"
            run_meta["error"] = f"exited early with code {getattr(e, 'code', None)}"
            run_meta["failed_claim_index"] = index if index else None
            raise
        except Exception as e:
            run_meta["status"] = "failed"
            run_meta["error"] = f"{type(e).__name__}: {e}"
            run_meta["failed_claim_index"] = index if index else None
            raise
        finally:
            run_meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
            save_run_meta()

        aggregated_veracity = aggregate_predictions([doc.verdict for doc in docs])
        logger.log(bold(f"So, the overall veracity is: {aggregated_veracity.value}"))
        fc_duration = time.time() - start
        logger.log(f"Fact-check took {sec2mmss(fc_duration)}.")
        return aggregated_veracity, docs, metas

    def verify_claim(self, claim: Claim | list[str | Medium]) -> tuple[Report, dict[str, Any]]:
        """Takes an (atomic, decontextualized, check-worthy) claim and fact-checks it.
        This is the core of the fact-checking implementation. Here, the fact-checking
        document is constructed incrementally."""
        if isinstance(claim, list):
            claim = Claim(claim)
        self._validate_claim(claim)

        logger.info(f"Verifying {bold(str(claim))}")

        stats = {}
        self.actor.reset()  # remove all past search evidences
        if self.evidence_checker is not None:
            self.evidence_checker.reset()  # duplicates are tracked per claim
        if self.restrict_results_to_claim_date:
            self.actor.set_search_date_restriction(claim.date)
        if not self.llm:
            worker_name = multiprocessing.current_process().name
            logger.critical(f"No LLM was loaded. Stopping execution for {worker_name}.")
            sys.exit(1)  # Exits the process for this worker
        self.llm.reset_stats()

        start = time.time()
        doc = Report(claim)

        # Depending on the specified procedure variant, perform the fact-check
        label, meta = self.procedure.apply_to(doc)

        judge_reasoning = self.judge.get_latest_reasoning()

        # Sufficiency gate: without evidence that survived the quality check, no
        # support/refutation can be justified, whatever the judge concluded.
        if (self.evidence_checker is not None
                and label in (Label.SUPPORTED, Label.REFUTED)
                and not doc.has_accepted_evidence()):
            original_label = label
            logger.warning("No evidence passed the quality check; the verdict is set to NEI.")
            doc.add_reasoning("## Evidence Quality\nNo source survived the quality check, "
                              "so the claim can neither be supported nor refuted.")
            # Rewrite the final judgement so the text does not contradict the label, and
            # keep the earlier conclusion clearly marked as overturned.
            doc.add_reasoning(
                "## Final Judgement\n"
                f"The earlier judgement `{original_label.name.lower()}` was overturned: no source survived "
                "the evidence quality check, so there is no basis for supporting or refuting the claim. "
                f"The claim is therefore `{Label.NEI.name.lower()}`.")
            doc.add_reasoning("## Overturned Intermediate Judgement\n" + judge_reasoning)
            label = Label.NEI
        else:
            doc.add_reasoning("## Final Judgement\n" + judge_reasoning)

        # Summarize the fact-check and use the summary as justification
        if label == Label.REFUSED_TO_ANSWER:
            logger.warning("The model refused to answer.")
        else:
            doc.justification = self.doc_summarizer.summarize(doc)
            logger.info(bold(f"The claim '{light_blue(str(claim.text))}' is {label.value}."))
            logger.info(f'Justification: {gray(doc.justification)}')
        doc.verdict = label

        stats["Duration"] = time.time() - start
        stats["Model"] = self.llm.get_stats()
        stats["Tools"] = self.actor.get_tool_stats()
        meta["Statistics"] = stats

        cleanup_memory()

        return doc, meta


def aggregate_predictions(veracities: Sequence[Label]) -> Label:
    # If all predicted labels are the same label, return that label
    if len(set(veracities)) == 1:
        return veracities[0]

    # Otherwise, apply this aggregation
    veracities = np.array(veracities)
    if np.any(veracities == Label.REFUSED_TO_ANSWER):
        return Label.REFUSED_TO_ANSWER
    elif np.any(veracities == Label.REFUTED):
        return Label.REFUTED
    elif np.any(veracities == Label.CONFLICTING):
        return Label.CONFLICTING
    elif np.any(veracities == Label.CHERRY_PICKING):
        return Label.CHERRY_PICKING
    else:
        return Label.NEI
