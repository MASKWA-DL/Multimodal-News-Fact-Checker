![FACT CHECKER pixel art banner: a magnifying glass scanning news cards connected to evidence sources](assets/readme-pixel-banner.png)

# Project Background

The rapid growth of the internet and social media has changed how news is published and shared. Alongside traditional news websites, news now circulates through short video platforms, social networks, and online communities. Combining text and images makes stories more vivid, while reposting, commenting, and editing allow information to reach large audiences quickly.

The widespread use of text and images makes factual verification more complex. A report may describe fabricated events, cite incorrect data, or misstate when and where an event took place. Authentic images can also be taken out of context and paired with reports about a different time, location, or event. Even when text and images appear plausible and consistent with each other, that consistency does not establish that the reported event actually occurred. Content features and text-image alignment alone therefore provide insufficient grounds for factual verification.

Retrieving external information can support fact-checking, but search results may have unclear origins, repeat the same source, contain errors, or fail to address the specific claim. Several websites reproducing one original report do not constitute independent evidence, and similar reports or images may refer to different events. Limited evidence, conflicting sources, or missing records make definitive judgments prone to error.

Against this background, the project aims to build a Multimodal News Fact-Checking and Evidence Reliability Enhancement System that bases its judgments on reliable, traceable external evidence. The proposed system would assess source reliability, factual relevance, source independence, and evidence sufficiency to establish a clear link between news claims and verification conclusions. When evidence is insufficient, it should preserve uncertainty and provide sources and reasoning so that users can understand, trace, and review the results.

# System Framework

Each round starts with a plan based on the claim, earlier evidence and the latest judgment. The system checks accepted sources for conflicts **before** judging the claim. An unresolved conflict or an evidence gap sends a specific question, disputed sources and a suggested search back to the planner. The [implementation guide](架构与流程实现.md) documents the default workflow and its stopping rules.

## Architecture at a glance

![System architecture](assets/系统架构流程图.png)

## Core components

| Component | Responsibility | Module |
|---|---|---|
| Orchestrator | Wires all components together and exposes the entry points | `fact_checker.py` |
| Planner | Decides which actions the next round should perform, and why | `planner.py` |
| Executor | Routes actions to the matching tools, then collects results and summaries | `actor.py`, `tool.py` |
| Evidence checker | Screens individual sources before summarization | `evidence_checker.py` |
| Developer | Synthesizes the current round's findings | `procedure.py` |
| Conflict checker | Compares accepted sources and rechecks disputed facts against new material | `conflict_checker.py` |
| Judge | Assesses accumulated evidence and identifies missing facts and search targets | `judge.py`, `dynamic.py` |
| Justifier | Condenses the whole document into a human-readable justification | `doc_summarizer.py` |
| Verification document | Persistent record held across rounds: claim, actions, evidence, reasoning, verdict, justification | `report.py` |

## The iterative loop

```text
for round in 1..max_rounds:
    actions = Planner(doc, previous_feedback)
    if actions:
        for action in actions:
            retrieve, screen and summarize the results
        add evidence and synthesize this round once
    conflicts = ConflictChecker(doc)
    verdict, feedback = Judge(doc, conflicts)
    if conflicts remain or no evidence passed screening:
        verdict = "not enough information"
    record verdict, feedback and unresolved conflicts
    if verdict is definite or no new actions were planned:
        break

If all searches failed and no usable evidence exists, report an execution failure.
Otherwise, justify the verdict and publish the report.
```

Two properties matter when planning further work:

- **Cost is multiplicative.** One search action triggers one summary per retrieved source plus one aggregation step, and the loop multiplies that by the number of rounds. The three knobs that control it — maximum rounds, results per action, maximum result length — are configuration rather than code.
- **Tools define the ceiling of what the model may do.** The available action set is the intersection of *what the installed tools offer* and *what the configuration allows*. A tool that is not installed cannot be used, even if the model asks for it.
