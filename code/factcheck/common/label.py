from enum import Enum


class Label(Enum):
    SUPPORTED = "supported"
    NEI = "not enough information"
    REFUTED = "refuted"
    CONFLICTING = "conflicting evidence"
    CHERRY_PICKING = "cherry-picking"
    REFUSED_TO_ANSWER = "error: refused to answer"
    OUT_OF_CONTEXT = "out of context"
    MISCAPTIONED = "miscaptioned"


DEFAULT_LABEL_DEFINITIONS = {
    Label.SUPPORTED: "Evidence supports the material assertions, including the link to the depicted subject "
                     "when the claim attributes this image to a specific subject or event. Evidence that a "
                     "similar event happened somewhere is insufficient.",
    Label.NEI: "The fact-check does not contain sufficient information to come to a conclusion. For example, "
               "there is substantial lack of evidence. In this case, state which information exactly "
               "is missing. In particular, if no RESULTS or sources are available, pick this decision.",
    Label.REFUTED: "Evidence contradicts a factual assertion independent of the image's identity or context, "
                   "such as a policy, statistic, intention or an allegation about a correctly depicted event. "
                   "Lack of support alone is insufficient.",
    Label.CONFLICTING: "The knowledge from the fact-check contains conflicting evidence from multiple "
                       "RELIABLE sources. Even trying to resolve the conflicting sources through additional "
                       "investigation was not successful.",
    Label.OUT_OF_CONTEXT: "The image is used out of context. This means that while the caption may be factually"
                          "correct, the image does not relate to the caption or is used in a misleading way to "
                          "convey a false narrative.",
    Label.MISCAPTIONED: "Evidence identifies the pictured subject or its context and contradicts the caption. "
                        "This includes a wrong person, object, provenance, place, time, event, or explanation "
                        "of the visible scene. Prefer this specific label when the error is the attribution "
                        "of the photo, even if the caption is also false as written.",
}

# Chinese names used in reports and the structured result (per 规约.md's verdict table).
LABEL_ZH = {
    Label.SUPPORTED: "有证据支持",
    Label.REFUTED: "有证据反驳",
    Label.MISCAPTIONED: "图文错配",
    Label.NEI: "证据不足",
    Label.CONFLICTING: "证据存在冲突",
    Label.CHERRY_PICKING: "片面引用",
    Label.OUT_OF_CONTEXT: "语境失真",
    Label.REFUSED_TO_ANSWER: "模型拒答",
}


def label_zh(label) -> str:
    """Chinese display name of a label, or its raw value if unknown."""
    if label is None:
        return "未知"
    return LABEL_ZH.get(label, label.value)


# Verdicts that count as a fact conclusion (as opposed to a runtime state).
FACT_VERDICTS = (Label.SUPPORTED, Label.REFUTED, Label.MISCAPTIONED, Label.NEI)

# Runtime states, kept apart from fact verdicts (see 规约.md FC-16).
RUN_STATUS_ZH = {
    "completed": "已完成",
    "invalid_input": "输入无效",
    "failed": "核验未完成",
    "interrupted": "核验未完成",
    "exited": "核验未完成",
    "running": "进行中",
}


def run_status_zh(status: str) -> str:
    return RUN_STATUS_ZH.get(status, status or "未知")
