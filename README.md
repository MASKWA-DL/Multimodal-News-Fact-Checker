![FACT CHECKER pixel art banner: a magnifying glass scanning news cards connected to evidence sources](assets/readme-pixel-banner.png)

## Development and test results

**The [Stage 6 version](测试/第6阶段-效果验证/实测版本清单.json) correctly classified 123 of 200 test cases (61.5%).** It produced 199 valid decisions. One unfinished case stayed in the denominator. Macro F1 was 0.577.

The current version [links claim details to passages](测试/补充复测/01-新闻要素索引与协作流程.md), traces shared sources and checks whether the cited evidence proves the claim as written. Reports show which search tools ran and which supplied the final citations. **The 200 cases have not been rerun with these changes.**

[Targeted checks](测试/补充复测/03-同源转载与裁决充分性.md) covered 12 runs with saved pages and 5 live web checks. [Serper fallback tests](测试/补充复测/04-检索额度与备用密钥切换复测.md) used simulated credit exhaustion. All 220 Python tests passed offline.

[各阶段验收与 Git 版本](测试/README.md) · [最终效果验证](测试/第6阶段-效果验证/效果验证报告.md) · [调试过程与理由](ADR.md#第六章-开发集调试记录) · [测试结果](测试/第6阶段-效果验证/效果验证报告.md#测试集四类表现) · [样本与来源](验证样本/README.md)

| Set | Completed | Correct | Accuracy | Macro F1 |
|---|---:|---:|---:|---:|
| [Development set](测试/第6阶段-效果验证/效果验证报告.md#开发集调试结果) | 100/100 | 71/100 | 71.0% | 0.675 |
| [Test set](测试/第6阶段-效果验证/效果验证报告.md#测试集四类表现) | 199/200 | 123/200 | 61.5% | 0.577 |

We used the 100 development cases to refine prompts and check the pipeline. Model weights stayed fixed. The development score is a diagnostic measure. We report system performance on the 200 test cases. Both sets draw from AVerImaTeC, VERITE and MOCHEG using 40% miscaptioned, 20% refuted, 20% supported and 20% insufficient-evidence cases. These results describe the selected samples. Some results were visible during development.

To recalculate scores from the saved predictions, run this command from the repository root with Python 3.10 or later. It needs no API keys, images or network access.

```powershell
python -X utf8 测试/第6阶段-效果验证/离线复核评分.py
```

To also verify all 156 runtime files against the Stage 6 manifest, use a separate copy of [revision `ce9cf97`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/tree/ce9cf972c22904f33c391a9385ae476676c2f556) and append `--check-code`. The current source differs from that manifest.

[Run locally](code/README.md) · [Implementation](架构与流程实现.md) · [Project plan](plan.md) · [Test records](测试/第6阶段-效果验证/评分记录/测试集-逐条结果.csv)

**Search configuration.** [Configure DeepSeek and Serper locally](code/README.md#二配置密钥). An optional `serper_api_key_backup` is used only when the primary account is confirmed to be out of credits. Timeouts, rate limits and empty results do not trigger a switch.

**Reverse image search.** Serper Lens needs a publicly accessible image URL. If a matching public copy already exists, the system can use it without GitHub write access. To temporarily host local photos, [configure your own public GitHub repository](code/README.md#临时反搜) and a fine-grained token restricted to that repository. Each upload requires consent. Release attachments are public and deletion can fail. Only use images you have permission to share.

# Project Background

The rapid growth of the internet and social media has changed how news is published and shared. Alongside traditional news websites, news now circulates through short video platforms, social networks, and online communities. Combining text and images makes stories more vivid, while reposting, commenting, and editing allow information to reach large audiences quickly.

The widespread use of text and images makes factual verification more complex. A report may describe fabricated events, cite incorrect data, or misstate when and where an event took place. Authentic images can also be taken out of context and paired with reports about a different time, location, or event. Even when text and images appear plausible and consistent with each other, that consistency does not establish that the reported event actually occurred. Content features and text-image alignment alone therefore provide insufficient grounds for factual verification.

Retrieving external information can support fact-checking, but search results may have unclear origins, repeat the same source, contain errors, or fail to address the specific claim. Several websites reproducing one original report do not constitute independent evidence, and similar reports or images may refer to different events. Limited evidence, conflicting sources, or missing records make definitive judgments prone to error.

The system checks the relevance, origin and sufficiency of external evidence for each claim. When the evidence falls short, the report identifies the missing fact and cites the available sources for review.

# System Framework

The planner selects searches for one round. Each search is followed by source screening and extraction of quotations, credits and links from individual pages. Once the planned searches finish, the system links claim details to passages, traces shared sources across rounds and checks for conflicts. The [publisher directory](code/resources/authority/README.md) identifies 67,022 hostnames. A listing alone cannot establish accuracy or independence.

Before accepting a supported verdict, the system checks what the cited passages establish. For example, several copies of a funding announcement may establish that the company made a statement. A claim that the round closed requires evidence of completion. If that evidence is missing, the planner can look for a closing record or a participant’s confirmation. See the [implementation guide](架构与流程实现.md).

## Architecture at a glance

```mermaid
flowchart TD
    P["Plan searches"] -->|"Actions planned"| R["Retrieve evidence"]
    R --> Q["Screen sources and extract quotes and credits"]
    Q -->|"More planned searches"| R
    Q -->|"Searches complete"| S["Index claim details and trace shared sources"]
    S --> C["Check conflicts across rounds"]
    P -->|"No new actions"| C
    C --> J["Judge the claim and check cited support"]
    J -->|"Inconclusive and another round allowed"| P
    J -->|"Stop"| H["Review search outcomes and citations"]
    H -->|"Verification complete"| F["Publish the report"]
    H -->|"All searches failed and no usable evidence"| E["Record failure without a verdict"]
    linkStyle 2 stroke:#008573,stroke-width:2px
    linkStyle 7 stroke:#426bd6,stroke-width:2px
```

The dashboard highlights the return to retrieval in green and the return to planning in blue. [Earlier workflow diagram](assets/系统架构流程图.png)

## Core components

| Component | Responsibility | Module |
|---|---|---|
| Orchestrator | Wires all components together and exposes the entry points | `fact_checker.py` |
| Planner | Decides which actions the next round should perform, and why | `planner.py` |
| Executor | Runs planned searches, collects results and tracks each tool’s outcome | `actor.py`, `tool.py`, `tool_status.py` |
| Source filter | Checks URLs, redirects, page metadata and cached results for known fact-checks and explicit republications | `source_filter.py`, `remote_search_api.py` |
| Evidence checker | Checks URLs and text quality and detects exact duplicates by hashing normalized text with SHA-256 | `evidence_checker.py` |
| Evidence synthesis | Links details to passages and compares credits, original links and quotations across rounds | `procedure.py`, `fact_index.py`, `provenance.py`, `authority.py` |
| Conflict checker | Keeps disputed passages and new evidence in view, then samples across source groups | `conflict_checker.py` |
| Judge | Assesses the evidence, checks the scope of cited support and identifies missing facts for follow-up | `judge.py`, `dynamic.py` |
| Justifier | Explains the final verdict. When the support check fails, it uses the recorded gap and citations directly | `doc_summarizer.py` |
| Verification document | Stores the claim, sources, groups, tool outcomes, per-round decisions, feedback and justification | `report.py` |

## The iterative loop

```text
for round in 1..max_rounds:
    actions = Planner(doc, previous_feedback)
    if actions:
        for action in actions:
            retrieve candidates and filter known fact-checks
            screen and deduplicate text, then extract each retained page's evidence
            record the tool outcome and source IDs
        update the claim-detail index and compare source origins across rounds
        identify what the claim asserts and what each source can establish
    conflicts = ConflictChecker(doc)
    initial_verdict, citations = Judge(doc, conflicts)
    check cited support if the initial verdict is supported
    record the first applicable gap (conflict, no usable evidence, inadequate support, inconclusive judgment)
    use "not enough information" if a gap remains, otherwise keep the initial verdict
    save this round's index, source groups, citations, verdicts and feedback
    if the verdict is definite or no actions ran or the round limit was reached:
        break

Match final citations to the tools that supplied them.
If all searches failed and no usable evidence exists, report an execution failure.
Otherwise, justify the verdict and publish the report.
```

Two constraints affect each run.

- **Cost varies by round.** The number of actions, retained sources and follow-up rounds affects model usage. The default limit is five rounds. Each completed run records usage in `stats.json`. Search fees are billed separately.
- **Tools define the ceiling of what the model may do.** The available action set is the intersection of *what the installed tools offer* and *what the configuration allows*. A tool that is not installed cannot be used, even if the model asks for it.
