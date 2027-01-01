"""Opt-in regression driver for the 2026-12-28 feedback package.

No executable, pickle, credentials or media from the zip are loaded. Replay uses
only recorded input pages, never old labels, old model answers or search caches.
"""
import argparse
import json
import logging
import os
import re
import zipfile
from pathlib import Path

FIXED = ("09-59-34", "09-57-35", "10-30-33", "14-28-51", "14-25-25", "09-58-34",
         "10-27-13", "10-28-53", "10-31-59", "14-21-14", "14-23-36", "14-27-03")
LIVE = ("09-59-34", "09-57-35", "10-30-33", "14-28-51", "14-25-25")


def read_inputs(archive, key):
    folder = "runs/2026-12-28_" + key + "/"

    def text(name):
        path = folder + name
        if archive.getinfo(path).file_size > 3_000_000:
            raise ValueError("Unexpected input length")
        return archive.read(path).decode("utf-8-sig").replace("\r\n", "\n")

    old = json.loads(text("result.json"))
    pages = re.findall(r'# Search Result\s*From \[Source\]\((.*?)\): [^\n]*\nContent: "(.*?)"\s*# Your Summary',
                       text("model_communication.txt"), flags=re.S)
    if [e["url"] for e in old["evidence"]] != [url for url, _ in pages] or not pages:
        raise ValueError("Page count or URL mismatch for " + key)
    batches = [[] for _ in old["actions"]]
    for meta, (url, content) in zip(old["evidence"], pages):
        batch, _ = map(int, meta["quality"]["entry_id"].split(":"))
        if meta["action"] != "web_search" or not 1 <= batch <= len(batches):
            raise ValueError("Expected ordered text-only batches")
        batches[batch-1].append((url, meta["title"], content))
    return old["claim"], old["actions"], batches


def run(folder, key, mode, inputs):
    from factcheck.common import logger
    from factcheck.common.misc import WebSource
    from factcheck.common.modeling import make_model
    from factcheck.fact_checker import FactChecker
    from factcheck.tools.search import remote_search_api
    from factcheck.tools.search.common import WebSearch, SearchResult
    from factcheck.tools.search.searcher import Searcher
    from factcheck.utils.parsing import strip_media_refs

    path = folder / mode / key
    path.mkdir(parents=True, exist_ok=False)
    logger.set_experiment_dir(path=path)
    logger.set_log_level("error")
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    os.environ["FACTCHECK_EVENT_LOG"] = str(path / "events.jsonl")
    claim, actions, pages = inputs
    model = make_model("deepseek")
    remote_search_api.temp_dir = path / "search-cache"
    if mode == "replay":
        class Replay(Searcher):
            def _perform(self, action):
                self.total_searches += 1
                self.successful_searches += 1
                return SearchResult([WebSource(strip_media_refs(text), url, title)
                                     for url, title, text in pages[self.total_searches-1]])
        tool = Replay(search_engine_config={}, llm=model)
        tool.actions = [WebSearch]
        checker = FactChecker(llm=model, tools=[tool], max_iterations=1)
        queries = [WebSearch(a[len("web_search("):-1]) for a in actions]
        checker.planner.plan_next_actions = lambda doc: (queries, "复用原先两次检索返回的网页，固定证据。")
    else:
        class TextSearch(Searcher):
            def _perform(self, action):
                result = super()._perform(action)
                for page in result.sources:
                    page.text = strip_media_refs(page.text)
                return result
        tool = TextSearch(search_engine_config={"google": {"activate_cache": False}}, llm=model)
        checker = FactChecker(llm=model, tools=[tool], available_actions=[WebSearch], max_iterations=5)
    try:
        doc, meta = checker.verify_claim([claim])
        stats = meta["Statistics"]
        doc.save_result(path, extra={"stats": stats, "mode": mode, "input_id": key})
        doc.save_to(path)
        print(mode, key, doc.verdict.name, len(doc.rounds), len(doc.source_groups),
              stats["Model"]["Calls"], tool.total_searches, flush=True)
    except Exception as exc:
        (path / "failure.json").write_text(json.dumps({
            "error_type": type(exc).__name__, "tool_status": getattr(checker, "last_tool_status", {}),
            "model": model.get_stats(), "searches": tool.total_searches,
        }, ensure_ascii=False, indent=2), encoding="utf8")
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out", type=Path, default=Path("out/opposition-review/paid"))
    parser.add_argument("--mode", choices=["inspect", "replay", "live"], default="inspect")
    parser.add_argument("--only", nargs="+", choices=FIXED)
    args = parser.parse_args()
    keys = LIVE if args.mode == "live" else FIXED
    with zipfile.ZipFile(args.archive) as archive:
        records = {k: read_inputs(archive, k) for k in keys if not args.only or k in args.only}
    for key, inputs in records.items():
        if args.mode == "inspect":
            print(key, len(inputs[1]), sum(map(len, inputs[2])))
        elif not (args.out / args.mode / key / "result.json").exists():
            run(args.out, key, args.mode, inputs)


if __name__ == "__main__":
    main()
