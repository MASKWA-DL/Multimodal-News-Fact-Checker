"""Offline audit of existing outputs. Never creates a searcher or calls a model.

Only the provenance and evidence checks are repeated. Judgements, conflict checks
and tool results are recorded observations, not new answers from a model.
"""
import argparse
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

from factcheck.common import Claim, Evidence, EvidenceQuality, MultimediaSnippet, Report
from factcheck.common.fact_index import passage_catalog, update_index
from factcheck.common.misc import WebSource
from factcheck.common.provenance import read_profile, review_sources, support_gap
from factcheck.common.tool_status import capabilities, finish, record
from factcheck.modules.evidence_checker import SourceVerdict
from factcheck.tools.search.common import SearchResult, WebSearch, ImageSearch, ReverseSearch
from factcheck.utils.parsing import strip_media_refs
from scripts.adversarial_retest import FIXED, LIVE


def communications(log):
    # A legacy logger could append the next sample. Stop at this sample's final summary.
    text = log.replace("\r", "").split("SummarizeDocPrompt - QUERY:", 1)[0]
    return re.findall(r"^([A-Za-z]+Prompt) - QUERY:\n(.*?)^===== > RESPONSE:\s*< =====\n(.*?)^_{25}$",
                      text, re.M | re.S)


def assess(path):
    result = json.loads((path / "result.json").read_text("utf8"))
    calls = communications((path / "model_communication.txt").read_text("utf8"))
    events = [json.loads(s) for s in (path / "events.jsonl").read_text("utf8").split("\n") if s]
    iteration = 0
    batch_round = {}
    for event in events:
        if event["agent"] == "planner" and event["event"] == "start":
            iteration = event["iteration"]
        if event["agent"] == "quality" and event["event"] == "start":
            batch_round[event["batch"]] = iteration
    sources = [(q, a) for k, q, a in calls if k == "SummarizeResultPrompt"]
    reviews = iter(a for k, q, a in calls if k == "DevelopPrompt")
    doc = Report(Claim([result["claim"]]))
    batches = {}
    for item, (prompt, reply) in zip(result["evidence"], sources, strict=True):
        _, raw = prompt.split('# Search Result\n', 1)
        if not raw.startswith('From [Source]('+item["url"]+'): '):
            raise ValueError(f"Source URL mismatch at {path.name}")
        text = raw.split('\nContent: "', 1)[1].rsplit('"\n\n# Your Summary', 1)[0]
        page = WebSource(text, item["url"], item["title"])
        page.quality_entry_id = item["quality"]["entry_id"]
        read_profile(page, reply)
        page.summary = MultimediaSnippet(item["summary"] or "NONE")
        batch = int(page.quality_entry_id.split(":")[0])
        batches.setdefault(batch, []).append((page, SourceVerdict(**item["quality"])))
    changes = []
    for rnd in result["rounds"]:
        idx = rnd["iteration"]
        actions = [k for k, r in batch_round.items() if r == idx]
        if actions:
            evidence = []
            for batch in actions:
                items = batches.get(batch, [])
                quality = EvidenceQuality("accepted", source_verdicts=[x[1] for x in items])
                evidence.append(Evidence(SearchResult([x[0] for x in items]), WebSearch('"recorded"'),
                                         MultimediaSnippet("recorded"), quality))
            doc.add_evidence(evidence)
            reply = next(reviews)
            catalog = passage_catalog(doc)
            update_index(doc, reply, catalog)
            review_sources(doc, reply, catalog)
        label = rnd["initial_verdict"]
        if (rnd["conflicts"] or not doc.has_accepted_evidence()
                or (label == "SUPPORTED" and support_gap(doc, rnd["grounding"]))):
            label = "NEI"
        if label != rnd["verdict"]:
            changes.append([idx, rnd["verdict"], label])
    if next(reviews, None) is not None:
        raise ValueError("Unassigned source review")
    groups = [g["sources"] for g in doc.source_groups if len(g["sources"]) > 1]
    stats = result["stats"]
    tool = stats["Tools"]["searcher"]
    return dict(mode=result["mode"], id=path.name, outcome=result["verdict"], rounds=len(result["rounds"]),
                initial=[r["initial_verdict"] for r in result["rounds"]],
                scope_corrections=[r["iteration"] for r in result["rounds"]
                                   if (r.get("feedback") or {}).get("reason") == "scope"],
                pages=len(sources), cited=(result["rounds"][-1].get("grounding") or {}).get("sources", []),
                linked_groups=groups, changes=changes, model_calls=stats["Model"]["Calls"],
                estimated_usd=stats["Model"]["Total cost"],
                searches=tool["Total searches"] if result["mode"] == "live" else 0,
                failed=tool["Failed searches"])


def audit_snow(archive, key):
    """Replay only the tool ledger; do not re-evaluate archived photos or claims."""
    def read(filename):
        name = f"runs/2026-12-28_{key}/" + filename
        if archive.getinfo(name).file_size > 4_000_000:
            raise ValueError("Unexpected log length")
        return archive.read(name).decode("utf-8-sig").replace("\r", "")

    log = read("log.txt")
    failures = re.findall(r"Search engine '([A-Za-z]+)' failed:", log)
    failed = key == "14-39-31"
    enabled = [WebSearch, ImageSearch]
    if failed:
        result = json.loads(read("run_record.json"))
        plans = [re.findall(r"(reverse_search|web_search|image_search)\(", reply)
                 for name, _, reply in communications(read("model_communication.txt")) if name == "PlanPrompt"]
        actions = [action for plan in plans for action in plan]
        if len(failures) != len(actions) or not actions or result.get("verdict"):
            raise ValueError("Tool failure log and plan do not agree")
    else:
        result = json.loads(read("result.json"))
        actions = [a.split("(")[0] for a in result["actions"]]
        if result["tool_failures"] != len(failures):
            raise ValueError("Failure metadata and tool log do not agree")
    if "reverse_search" in actions:
        enabled.append(ReverseSearch)
    doc = SimpleNamespace(tool_status=capabilities(enabled, True), rounds=result.get("rounds", []))
    entries = {}
    for item in result.get("evidence", []):
        ident = item["quality"]["entry_id"]
        batch = int(ident.split(":")[0])
        if actions[batch-1] != item["action"]:
            raise ValueError("Citation is not traceable to the recorded action")
        page = WebSource("", item["url"], summary=MultimediaSnippet(strip_media_refs(item["summary"] or "NONE")))
        page.quality_entry_id = ident
        entries.setdefault(batch, []).append(page)
    for batch, action in enumerate(actions, 1):
        lens_error = action == "reverse_search" and "SerperLensAPI" in failures
        raw = SearchResult(entries.get(batch, []), failed=failed or lens_error)
        if lens_error and "图片仓库下载" in log:
            raw.host_error = "图片仓库下载失败"
        record(doc, action, SimpleNamespace(raw=raw))
    finish(doc)
    return dict(id=key, recorded=result.get("verdict"), status=result["run_status"],
                attempts=len(actions), failures=len(failures),
                tools={k: dict(status=t["status"], attempts=len(t["attempts"]), cited=t["cited"], reason=t["reason"])
                       for k, t in doc.tool_status.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--runs", type=Path, default=Path("out/opposition-review/paid"))
    parser.add_argument("--save", type=Path, help="Write summary JSON without raw text, media or communication logs.")
    args = parser.parse_args()
    with zipfile.ZipFile(args.archive) as archive:
        photo = [audit_snow(archive, key) for key in ("14-30-31", "14-32-26", "14-39-31")]
        # The earlier labels are read separately for reporting only.
        old = {key: json.loads(archive.read(f"runs/2026-12-28_{key}/result.json"))["verdict"] for key in FIXED}
    runs = [assess(args.runs / mode / key)
            for mode, keys in (("replay", FIXED), ("live", LIVE)) for key in keys]
    for run in runs:
        run["previous"] = old[run["id"]]
    report = json.dumps(dict(runs=runs, snow=photo), ensure_ascii=False, indent=2)
    if args.save:
        args.save.write_text(report+"\n", encoding="utf8")
        print(f"{len(runs)} text runs, {sum(r['rounds'] for r in runs)} rounds, {len(photo)} tool ledgers.")
    else:
        print(report)
    if any(r["changes"] for r in runs):
        raise SystemExit("Final checks changed a recorded round. Inspect before reporting.")


if __name__ == "__main__":
    main()
