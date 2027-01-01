import dataclasses
import re

from factcheck.common import Report, logger, Model, Prompt, Label
from factcheck.common.label import DEFAULT_LABEL_DEFINITIONS
from factcheck.common.errors import ModelServiceError, VerdictParseError
from factcheck.prompts.claim_review import CaptionCorrectionPrompt, CorrectionCheckPrompt, GroupCoveragePrompt
from factcheck.prompts.prompts import JudgePrompt, JudgeNaively, JudgeMinimal
from factcheck.utils.image_evidence import clean_report_text


# Uncertainty in a negative finding calls for a second look, never a label
# replacement. A genuine contrary fact can coexist with a missing detail.
_MISSING_SUPPORT = re.compile(
    r"\b(?:no|without|lacks?)\s+(?:\w+\s+){0,3}(?:sources?|records?|support|evidence|"
    r"confirmation|verification|proof|corroboration|reports?|basis|indication)\b"
    r"|\b(?:unsupported|unconfirmed|unverified|unsubstantiated|not supported|not established|"
    r"cannot (?:be )?(?:confirm|verify|establish)\w*|does not (?:support|establish))\b"
    r"|(?:没有|缺少|缺乏|无|未找到|未见|并无).{0,10}(?:证据|依据|报道|记录|资料|支持|来源)"
    r"|(?:未能|无法|不足以|尚未|不能)(?:确认|证明|证实|查明|核实)", re.I)


@dataclasses.dataclass()
class FinalAnswer:
    response: str
    answer: str


class Judge:
    """Determines the truthfulness of a claim given a collection of evidence."""

    def __init__(self,
                 llm: Model,
                 classes: list[Label],
                 class_definitions: dict[Label, str] = None,
                 extra_rules: str = None):
        self.llm = llm
        self.classes = set(classes)

        self.class_definitions = dict(class_definitions or DEFAULT_LABEL_DEFINITIONS)
        self.class_definitions.setdefault(Label.NEI, DEFAULT_LABEL_DEFINITIONS[Label.NEI])

        self.extra_rules = extra_rules
        self.max_retries = 5
        self.latest_reasoning = None
        self.latest_basis = None
        self.latest_grounding = None
        self.review = None
        self.latest_feedback = {}

    def judge(self, doc: Report, is_final: bool = True) -> Label:
        classes = self.classes.copy()

        # If this is a non-final judgement (i.e. there are follow-up retrievals/actions allowed)
        # enable to predict NEI (otherwise fact-check would always end here)
        if not is_final:
            classes.add(Label.NEI)

        prompt = JudgePrompt(doc, classes, self.class_definitions, self.extra_rules)
        self.review = None
        verdict = self._generate_verdict(prompt)
        self.latest_reasoning, removed = self._clean_decision(self.latest_reasoning, prompt, doc)
        reason = self._review_reason(prompt, verdict, removed)
        if reason:
            # Review the proposed finding once. Do not pass the original answer
            # as a premise or change its class with a keyword rule.
            self.review = {"trigger": reason, "before": verdict.name}
            prompt.text += (
                "\nCheck the strongest competing explanation against the supplied photograph and "
                "specific records. Identify the decisive visible fact or independently verifiable "
                "assertion. Evidence excluding the claimed attribution can suffice without identifying "
                "the precise alternative. Do not speculate about motives or dates. Use the same fields. "
                "Write no claims of image identity in the Finding. Use Sources and Link for that.")
            if reason == "unsupported_identity":
                prompt.text += (" Omit expressions such as 'same photo', 'identical image' or "
                                "'original picture'. Describe the documented subject instead.")
            if reason == "missing_counterevidence":
                prompt.text += (
                    "\nDistinguish an unverified assertion from a disproved assertion. If a source "
                    "confirms the scene but is silent on a material detail, that detail is OPEN. "
                    "A negative decision needs a specific incompatible observation. If the only "
                    "objection is missing information, select Link: missing, Basis: unresolved, "
                    "request a targeted search and end with Final Verdict: not enough information. "
                    "If a dated record or a diagnostic visual feature rules out the claim, "
                    "include that contrary fact. Test only what the submitted claim alleges. "
                    "Before confirming, verify every material qualifier, including any stated "
                    "purpose. A headline, repost or discussion of a different context is not "
                    "proof of identity, intent or the outcome of an event.")
            missed = self._uncited_matches(prompt, verdict)
            if missed:
                self.review["uncited_matches"] = missed
                prompt.text += (
                    "\nAccount for the pixel_equal record even if its text is weak. A report "
                    "about a different picture on this topic does not transfer its authorship "
                    "or context to the supplied photograph. Compare the physical details of the "
                    "depicted object with the reported one. If the link remains unresolved, "
                    "seek a dated record for the measured candidate itself.")
            if (prompt.single_photo and reason in {"indirect_attribution", "unsupported_identity"}
                    and verdict == Label.MISCAPTIONED):
                prompt.text += (
                    "\nDo not transfer identification across photographs. For allegations of "
                    "misconduct by identifiable people, compare the number, positions and roles "
                    "of the people actually identified with the specific people in the image. "
                    "Names alone, identifying a different person, or facial resemblance are "
                    "insufficient. When the persons under discussion cannot be linked to the "
                    "reported identification, use unresolved and target the missing link. "
                    "For group allegations, check whether the reporting identifies each marked "
                    "subject in the submitted scene. A report that describes several people "
                    "but identifies only one does not identify the group. Do not assume "
                    "a report's annotation belongs to this photo. Without corroborating "
                    "details, say what additional identification is needed. Do not infer "
                    "guilt from appearance.")
            if prompt.single_photo:
                prompt.focus_on_claim(doc.claim.text)
            verdict = self._generate_verdict(prompt)
            self.review["after"] = verdict.name
            self.latest_reasoning, removed = self._clean_decision(self.latest_reasoning, prompt, doc)
        if removed:
            if self.review:
                self.review["rejected_identity"] = True
                self.review["after"] = Label.NEI.name
            self.latest_basis = "unresolved"
            self.latest_grounding = None
            self.latest_feedback = {
                "gap": "缺少能把输入照片与所引来源直接关联的证据。",
                "next_search": "查找摄影者、原始图注或能独立验证时间地点的记录。",
            }
            self.latest_reasoning = self.latest_feedback["gap"] + f"\nFinal Verdict: {Label.NEI.value}"
            return Label.NEI
        self.latest_feedback = {key: clean_report_text(value, doc)[0]
                                for key, value in self.latest_feedback.items()}
        if self.latest_grounding:
            self.latest_grounding["finding"] = self._clean_decision(
                self.latest_grounding["finding"], prompt, doc)[0]
        return self._check_scope(doc, prompt, verdict)

    def _check_scope(self, doc, prompt, verdict):
        """Check the final finding against the records cited for it, once per round."""
        if not prompt.single_photo or verdict == Label.NEI or doc.conflicts or not self.latest_grounding:
            return verdict
        claim = re.sub(r"^The image\s+<image:\d+>\s*", "", doc.claim.text)
        verdict = self._check_coverage(claim, prompt, verdict)
        if (verdict == Label.REFUTED and self.latest_grounding["link"] == "independent"
                and self.latest_grounding.get("target")):
            verdict = self._check_correction(doc, claim, prompt, verdict)
        return verdict

    def _additional_check(self, check):
        try:
            result = check.assess(self.llm.generate(check, max_attempts=1))
        except ModelServiceError:
            raise
        except Exception as exc:
            logger.warning(f"{check.name} failed: {type(exc).__name__}")
            result = None
        return result or {"status": "unavailable"}

    def _check_coverage(self, claim, prompt, verdict):
        """A statement identifying one person cannot identify all the others."""
        finding = self.latest_grounding["finding"]
        if not GroupCoveragePrompt.multiple.search(finding):
            return verdict
        check = GroupCoveragePrompt(claim, finding, prompt.sources, self.latest_grounding["sources"])
        if not check.excerpts:
            return verdict
        coverage = self._additional_check(check)
        if not self.review:
            self.review = {"trigger": "group_coverage", "before": verdict.name, "after": verdict.name}
        self.review["coverage"] = coverage
        if coverage["status"] == "incomplete":
            verdict = Label.NEI
            self.review["after"] = verdict.name
            self.latest_basis = "unresolved"
            self.latest_feedback = {
                "gap": "已引用的报道未能逐一确认相关人物，无法据此判断整组人的身份或责任。",
                "next_search": "查找这张照片的原始图注、逐人身份说明或能独立确认现场的报道。",
            }
            self.latest_grounding = {"finding": self.latest_feedback["gap"], "link": "missing",
                                     "sources": [coverage["source"]]}
            self.latest_reasoning = self.latest_feedback["gap"] + f"\nFinal Verdict: {verdict.value}"
        return verdict

    def _check_correction(self, doc, claim, prompt, verdict):
        """Only reconsider an 'independent' denial with a quoted, central contradiction."""
        evidence = self.latest_grounding
        check = CaptionCorrectionPrompt(doc.claim.text, evidence, prompt.sources)
        if not check.excerpts:
            return verdict
        if not self.review:
            self.review = {"trigger": "claim_scope", "before": verdict.name, "after": verdict.name}
        proposal = self._additional_check(check)
        if proposal["status"] != "proposed":
            self.review["correction"] = proposal
            return verdict
        visual, removed = self._clean_decision(proposal["visual"], prompt, doc)
        if removed or not visual:
            self.review["correction"] = {"status": "unavailable"}
            return verdict
        result = self._additional_check(CorrectionCheckPrompt(claim, evidence["finding"], proposal))
        if result["status"] != "confirmed":
            self.review["correction"] = result
            return verdict
        # Reuse the regular single-photo checks, including the exact claim
        # target, accepted source IDs and agreement between basis and verdict.
        finding = evidence["finding"] + " " + visual
        parsed = None
        if len(finding) <= 800:
            parsed = prompt.extract(
                f"Target: {proposal['phrase']}\nFinding: {finding}\nSources: {', '.join(evidence['sources'])}\n"
                "Link: distinctive\nBasis: wrong_context\nFinal Verdict: miscaptioned")
        if not parsed or parsed["verdict"] != Label.MISCAPTIONED or not parsed["grounding"].get("target"):
            self.review["correction"] = {"status": "unavailable"}
            return verdict
        self.review["correction"] = dict(proposal, status="confirmed", visual=visual)
        self.review["after"] = parsed["verdict"].name
        self.latest_grounding, self.latest_basis = parsed["grounding"], parsed["basis"]
        self.latest_reasoning, self.latest_feedback = parsed["response"], parsed["feedback"]
        return parsed["verdict"]

    def _clean_decision(self, text, prompt, doc):
        ids = (self.latest_grounding or {}).get("sources", [])
        cited = {key: prompt.sources[key]["image"] for key in ids if key in prompt.sources}
        return clean_report_text(text, doc, cited_images=cited)

    def _uncited_matches(self, prompt, verdict):
        if not prompt.single_photo or verdict != Label.SUPPORTED or not self.latest_grounding:
            return []
        matches = [k for k, item in prompt.sources.items() if item["image"] == "pixel_equal"]
        return [] if set(matches).intersection(self.latest_grounding["sources"]) else matches

    def _review_reason(self, prompt, verdict, removed):
        if verdict == Label.NEI:
            return None
        if removed:
            return "unsupported_identity"
        if not self.latest_grounding or prompt.text_only:
            return None
        if (prompt.single_photo and verdict in {Label.MISCAPTIONED, Label.REFUTED}
                and _MISSING_SUPPORT.search(self.latest_grounding.get("finding", ""))):
            return "missing_counterevidence"
        if self.latest_grounding["link"] == "independent":
            if prompt.single_photo and verdict == Label.REFUTED:
                return "claim_scope"
            if self._uncited_matches(prompt, verdict):
                return "uncited_match"
            return None
        # A verified overlap is independent of the text quality of its page.
        # The parser separately requires accepted text for any definite verdict.
        if not any(prompt.sources[key]["image"] in {"aligned", "pixel_equal"}
                   for key in self.latest_grounding["sources"]):
            return "indirect_attribution"
        if self._uncited_matches(prompt, verdict):
            return "uncited_match"
        if prompt.single_photo and verdict in (Label.REFUTED, Label.MISCAPTIONED):
            return "claim_scope"
        return None

    def judge_naively(self, doc: Report) -> Label:
        prompt = JudgeNaively(doc.claim, self.classes, self.class_definitions)
        return self._generate_verdict(prompt)

    def judge_minimally(self, doc: Report) -> Label:
        prompt = JudgeMinimal(doc.claim, self.classes, self.class_definitions)
        return self._generate_verdict(prompt)

    def _generate_verdict(self, prompt: Prompt) -> Label:
        # Keep a targeted retry reminder local to the invalid answer. A later
        # attribution review must not start with a stale rejection message.
        original, instruction = prompt.text, prompt.retry_instruction
        try:
            response = self.llm.generate(prompt)
        finally:
            prompt.text, prompt.retry_instruction = original, instruction

        if not isinstance(response, dict) or not response.get("verdict"):
            # Never guess a verdict from free text; stop the run as "not verified".
            raise VerdictParseError(
                getattr(prompt, "validation_error", None)
                or "The model did not return one of the allowed verdicts in a parsable form.")

        self.latest_reasoning = response.get("response", "")
        self.latest_basis = response.get("basis")
        self.latest_grounding = response.get("grounding")
        self.latest_feedback = response.get("feedback") or {}
        return response["verdict"]

    def get_latest_reasoning(self) -> str:
        return self.latest_reasoning
