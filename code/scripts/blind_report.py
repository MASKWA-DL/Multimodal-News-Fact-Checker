"""Summarize frozen runs without exposing any reference data to the workers."""
import csv
import io
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from scripts.blind_batch import DATA, digest, load_cases, read, read_jsonl, sample_ids, stage_directory, write


def summarize(stage):
    folder = stage_directory(stage)
    freeze = read(folder / "frozen.json")
    predictions = folder / "predictions.csv"
    if freeze["sha256"] != digest(predictions):
        raise ValueError("Prediction lock mismatch")
    with predictions.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    ids = sample_ids(stage)
    n = len(ids)
    if ([r["id"] for r in rows] != ids
            or freeze["count"] != n or len(set(r["run_id"] for r in rows)) != n):
        raise ValueError("Incomplete or duplicated predictions")
    if stage == "formal":
        _, panel = load_cases(DATA / "inputs", stage)
        if read(folder / "manifest.json")["inputs"] != panel:
            raise ValueError("This run belongs to a different set of inputs")
    counts = Counter()
    actions, lens, hosted = Counter(), Counter(), Counter()
    flags = []
    hits = {}
    for r in rows:
        run = folder / "runs" / r["run_id"]
        counts["seconds"] += float(r["seconds"])
        if r["status"] != "completed":
            counts["unfinished"] += 1
            continue
        result = read(run / "result.json")
        if read(run / "run_meta.json")["verdict"] != r["verdict"]:
            raise ValueError("Verdict mismatch")
        model = read(run / "stats.json")["Model"]
        for field in ("Calls","Input tokens","Output tokens","Total cost"):
            counts[field] += model[field]
        events = read_jsonl(run / "events.jsonl")
        counts["completed"] += 1
        counts["quality_samples"] += any(e["agent"]=="quality" and e["event"]=="end" for e in events)
        counts["conflict_checks"] += any(e["agent"]=="conflict" and e["event"]=="end" for e in events)
        counts["judge_samples"] += any(e["agent"]=="judge" and e["event"]=="end" for e in events)
        repeats = [e for e in events if e["agent"]=="judge" and e.get("repeat")]
        counts["feedback_samples"] += bool(repeats)
        counts["conflict_rechecks"] += any((e.get("feedback") or {}).get("reason")=="conflict" for e in repeats)
        counts["filtered"] += sum(e["agent"]=="tool" and e["event"]=="filtered" for e in events)
        hosted.update(e["stage"] for e in events if e["event"]=="hosting")
        actions.update(e["action"] for e in events if e["agent"]=="tool" and e["event"]=="start")
        searches = [e for e in events if e["agent"]=="tool" and e["event"]=="search"]
        counts["failed_searches"] += sum(bool(e.get("failed")) for e in searches)
        counts["searches"] += len(searches)
        reverse = [e for e in searches if e.get("engine")=="serper_lens"]
        if not reverse:
            lens["not_called"] += 1
        for e in reverse:
            state = "skipped" if e.get("skipped") else "failed" if e.get("failed") else (
                "matched" if e.get("sources",0) else "empty")
            lens[state] += 1
        hits[r["id"]] = []
        for source in result.get("evidence", []):
            url = source.get("url") or ""
            hits[r["id"]].append(url)
            if re.search(r"snopes\.com|politifact\.com|fact[-_ ]?check|debunk|fullfact\.org|leadstories\.com",
                         url+" "+(source.get("title") or ""),re.I):
                flags.append(dict(id=r["id"],url=url,reason="review marker in URL/title"))
    balances = sorted(folder.glob("start-*.json"))
    start, end = read(balances[0]), read(folder / f"balance-{n:03}.json")
    # Account deltas may include unrelated activity. They are not per-request invoices.
    delta = {k: round(float(v)-float(end["deepseek"][k]),5) for k,v in start["deepseek"].items()}
    delta["serper"] = start["serper"] - end["serper"]
    summary = dict(counts=dict(counts), tools=dict(actions), lens=dict(lens), hosting=dict(hosted),
                   balance_delta=delta, seconds_per_sample=round(counts["seconds"]/n,1),
                   average_estimated_model_usd=round(counts["Total cost"]/n,6))
    if stage == "pilot":
        pending = len(sample_ids("formal"))
        summary["projection_remaining"] = dict(hours=round(counts["seconds"]/n*pending/3600,1),
                                               account_delta={k:round(v*pending/n,2) for k,v in delta.items()})
    else:
        # Score the locked predictions and publish only whole-set metrics.
        verification = subprocess.run([sys.executable, "-X", "utf8", str(DATA.parent/"check.py"),
                                       "--score",str(predictions)],
                                      capture_output=True, check=True, encoding="utf8")
        scores = json.loads(verification.stdout)
        write(folder/"scores.json", {key: scores[key] for key in ("primary", "dataset")})
        # Select the saved predictions by their recorded hash, independent of filenames.
        expected = read(DATA.parent / "manifest.json")["previous_prediction_hash"]
        matches = [p for p in (DATA / "history").glob("*.csv") if digest(p) == expected]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous prediction lock")
        with matches[0].open(encoding="utf-8-sig", newline="") as f:
            original = list(csv.DictReader(f))
        if [r["id"] for r in original + rows] != [f"N{i:03}" for i in range(1, 201)]:
            raise ValueError("Invalid combined test IDs")
        combined = io.StringIO()
        writer = csv.DictWriter(combined, fieldnames=list(original[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(original + rows)
        write(folder/"predictions-200.csv", combined.getvalue())
        summary["scores"] = scores["primary"]
        summary["score_scope"] = "N001-N200"
        def canonical(url):
            p = urlsplit(re.sub(r"^https?://web.archive.org/web/\d+/","",url))
            return ((p.hostname or "").lower().removeprefix("www."),p.path.lower().rstrip("/"))
        with (DATA/"reference/labels.csv").open(encoding="utf-8-sig", newline="") as f:
            for label in csv.DictReader(f):
                for url in hits.get(label["id"],[]):
                    if canonical(url)==canonical(label["review_url"]):
                        flags.append(dict(id=label["id"],url=url,reason="reference URL match"))
    summary["review_flags"] = flags
    write(folder/"summary.json", summary)
    if stage == "pilot":
        lines = ["# 流程自检", "", "本记录只用于检查执行情况，不计入测试成绩。", "",
                 f"- 完成 {counts['completed']} / {n}，平均每条 {summary['seconds_per_sample']} 秒，含进程启动。",
                 f"- 模型调用 {counts['Calls']} 次，按项目配置估算 {counts['Total cost']:.4f} 美元，不含检索。",
                 f"- 账户余额差额 {delta}。同时使用账户的其他请求也会计入，不能作为逐笔账单。",
                 f"- 检索 {counts['searches']} 次，其中失败 {counts['failed_searches']} 次。网页、图片、反搜调用次数分别为 "
                 f"{actions['web_search']}、{actions['image_search']}、{actions['reverse_search']}。",
                 f"- 反搜返回候选 {lens['matched']} 次，空结果 {lens['empty']} 次，失败 {lens['failed']} 次，"
                 f"跳过 {lens['skipped']} 次。未调用反搜的样本有 {lens['not_called']} 条。",
                 f"- {counts['quality_samples']} 条触发质检，{counts['conflict_checks']} 条完成冲突检查，"
                 f"{counts['feedback_samples']} 条进入下一轮，其中因冲突回查 {counts['conflict_rechecks']} 条。",
                 f"- 临时附件上传 {hosted['uploading']} 次，删除 {hosted['deleted']} 次。"
                 f"来源需人工复核的标记有 {len(flags)} 条，详见 summary.json。"]
    else:
        s=summary["scores"]
        # Worker statistics can cover only the current execution. The public
        # report uses the full set of checked predictions for every denominator.
        lines = ["# 测试集 200 条评分", "",
                 f"完成 {s['completed']}/{s['n']}，判对 {s['correct']}/{s['n']}，"
                 f"准确率 {s['accuracy']:.2%}，宏平均 F1 为 {s['macro_f1']:.4f}。", "",
                 "每条样本只计一次，最终未完成留在分母内。反搜补测另列。", "",
                 "|类别|条数|精确率|召回率|F1|","|---|---:|---:|---:|---:|"]
        for k,v in s["by_class"].items():
            lines.append(f"|{k}|{v['n']}|{v['precision']:.2%}|{v['recall']:.2%}|{v['f1']:.4f}|")
        lines += ["", "混淆矩阵与分数据集结果见 scores.json。自动报告尚未经过独立复核。"]
    write(folder/"report.md", "\n".join(lines)+"\n")
    return summary


if __name__ == "__main__":
    summarize(sys.argv[1])
