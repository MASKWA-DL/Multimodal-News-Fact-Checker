![FACT CHECKER pixel art banner: a magnifying glass scanning news cards connected to evidence sources](assets/readme-pixel-banner.png)

## Development and test results

**The [Stage 6 version](测试/第6阶段-效果验证/实测版本清单.json) correctly classified 123 of 200 test cases (61.5%).** It produced 199 valid decisions. One unfinished case stayed in the denominator. Macro F1 was 0.577.

The current version adds a source index for individual claim details and shows both loops in the dashboard. [Offline regression tests](测试/补充复测/01-新闻要素索引与协作流程.md) cover these changes. Accuracy on the 200 cases has yet to be measured for this version.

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

**Reverse image search.** Serper Lens needs a publicly accessible image URL. If a matching public copy already exists, the system can use it without GitHub write access. To temporarily host local photos, [configure your own public GitHub repository](code/README.md#临时反搜) and a fine-grained token restricted to that repository. Each upload requires consent. Release attachments are public and deletion can fail. Only use images you have permission to share.

# Project Background

The rapid growth of the internet and social media has changed how news is published and shared. Alongside traditional news websites, news now circulates through short video platforms, social networks, and online communities. Combining text and images makes stories more vivid, while reposting, commenting, and editing allow information to reach large audiences quickly.

The widespread use of text and images makes factual verification more complex. A report may describe fabricated events, cite incorrect data, or misstate when and where an event took place. Authentic images can also be taken out of context and paired with reports about a different time, location, or event. Even when text and images appear plausible and consistent with each other, that consistency does not establish that the reported event actually occurred. Content features and text-image alignment alone therefore provide insufficient grounds for factual verification.

Retrieving external information can support fact-checking, but search results may have unclear origins, repeat the same source, contain errors, or fail to address the specific claim. Several websites reproducing one original report do not constitute independent evidence, and similar reports or images may refer to different events. Limited evidence, conflicting sources, or missing records make definitive judgments prone to error.

Against this background, the project aims to build a Multimodal News Fact-Checking and Evidence Reliability Enhancement System that bases its judgments on reliable, traceable external evidence. The proposed system would assess source reliability, factual relevance, source independence, and evidence sufficiency to establish a clear link between news claims and verification conclusions. When evidence is insufficient, it should preserve uncertainty and provide sources and reasoning so that users can understand, trace, and review the results.

# System Framework

The planner selects searches for one round. After each search, the system screens sources and summarizes the retained material. Once all planned searches finish, it links individual claim details to source passages, checks for conflicts and judges the claim. A new round requires an inconclusive decision, at least one action in the current round and room under the round limit. See the [implementation guide](架构与流程实现.md).

## Architecture at a glance

```mermaid
flowchart TD
    P["Plan searches"] -->|"Actions planned"| R["Retrieve evidence"]
    R --> Q["Screen sources and summarize"]
    Q -->|"More planned searches"| R
    Q -->|"Searches complete"| S["Synthesize and index claim details"]
    S --> C["Check conflicts"]
    P -->|"No new actions"| C
    C --> J["Judge the claim"]
    J -->|"Inconclusive and another round allowed"| P
    J -->|"Stop"| F["Publish the report"]
    linkStyle 2 stroke:#008573,stroke-width:2px
    linkStyle 7 stroke:#426bd6,stroke-width:2px
```

The dashboard highlights the return to retrieval in green and the return to planning in blue. [Earlier workflow diagram](assets/系统架构流程图.png)

## Core components

| Component | Responsibility | Module |
|---|---|---|
| Orchestrator | Wires all components together and exposes the entry points | `fact_checker.py` |
| Planner | Decides which actions the next round should perform, and why | `planner.py` |
| Executor | Routes actions to the matching tools, then collects results and summaries | `actor.py`, `tool.py` |
| Source filter | Checks URLs, redirects, page metadata and cached results for known fact-checks and explicit republications | `source_filter.py`, `remote_search_api.py` |
| Evidence checker | Screens individual sources before summarization | `evidence_checker.py` |
| Evidence synthesis | Summarizes findings and links claim details to supporting, opposing or background passages | `procedure.py`, `fact_index.py` |
| Conflict checker | Compares accepted sources and rechecks disputed facts against new material | `conflict_checker.py` |
| Judge | Assesses accumulated evidence and identifies missing facts and search targets | `judge.py`, `dynamic.py` |
| Justifier | Condenses the whole document into a human-readable justification | `doc_summarizer.py` |
| Verification document | Stores the claim, evidence, source links, per-round decisions, feedback and final justification | `report.py` |

## The iterative loop

```text
for round in 1..max_rounds:
    actions = Planner(doc, previous_feedback)
    if actions:
        for action in actions:
            retrieve candidates and filter known fact-checks
            screen remaining sources and summarize retained evidence
        add evidence, summarize findings and update the claim-detail index
    conflicts = ConflictChecker(doc)
    verdict, feedback = Judge(doc, conflicts)
    if conflicts remain or no evidence passed screening:
        verdict = "not enough information"
    save this round's index, verdict, feedback and unresolved conflicts
    if verdict is definite or no new actions were planned:
        break

If all searches failed and no usable evidence exists, report an execution failure.
Otherwise, justify the verdict and publish the report.
```

Two properties matter when planning further work:

- **Cost varies by round.** The number of actions, retained sources and follow-up rounds affects model usage. The default limit is five rounds. Each completed run records usage in `stats.json`. Search fees are billed separately.
- **Tools define the ceiling of what the model may do.** The available action set is the intersection of *what the installed tools offer* and *what the configuration allows*. A tool that is not installed cannot be used, even if the model asks for it.
