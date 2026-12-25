"""第 6 阶段效果验证。离线核对两组样本和评分，--check-code 另查实测程序。"""
import argparse
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
TEST_DIR = HERE.parent
ROOT = TEST_DIR.parent
RECORDS = HERE / "评分记录"
LABELS = {"MISCAPTIONED": "图文错配", "REFUTED": "反驳", "SUPPORTED": "支持", "NEI": "证据不足"}
GROUPS = (("开发集", "T", 100), ("测试集", "N", 200))


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def indexed(path, field, ids):
    records = rows(path)
    require([r[field] for r in records] == ids, f"{path.name} 编号缺失、重复或顺序不符")
    return {r[field]: r for r in records}


def check_hashes(files):
    for name, expected in files.items():
        path = (ROOT / name).resolve()
        require(path.is_relative_to(ROOT), "文件路径越界")
        require(hashlib.sha256(path.read_bytes()).hexdigest() == expected, "文件已变化 " + name)


def verify_score(title, expected, labels, outputs):
    pairs = Counter((labels[k], v) for k, v in outputs.items())
    n = len(labels)
    correct = sum(pairs[label, label] for label in LABELS.values())
    complete = sum(v != "未完成" for v in outputs.values())
    require((n, complete, correct) == (expected["count"], expected["completed"], expected["correct"]),
            title + " 总数不符")
    require(math.isclose(correct / n, expected["accuracy"]), title + " 准确率不符")
    scores = []
    for label in LABELS.values():
        matrix = {col: pairs[label, col] for col in [*LABELS.values(), "未完成"]}
        require(expected["confusion"][label] == matrix, title + " 混淆矩阵不符 " + label)
        total = sum(matrix.values())
        hits = matrix[label]
        predicted = sum(v == label for v in outputs.values())
        precision = hits / predicted if predicted else 0
        recall = hits / total
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0
        actual = dict(total=total, predicted=predicted, correct=hits,
                      precision=precision, recall=recall, f1=f1)
        require(all(math.isclose(v, expected["classes"][label][k]) for k, v in actual.items()),
                title + " 分类指标不符 " + label)
        scores.append(f1)
    require(math.isclose(mean(scores), expected["macro_f1"]), title + " 宏平均 F1 不符")
    print(f"{title}　完成 {complete}/{n}　判对 {correct}/{n}（{correct/n:.2%}）　宏平均 F1 {mean(scores):.4f}")


def verify_group(group, prefix, count, sources, images):
    name = f"{group}{count}条"

    def record(filename):
        return RECORDS / f"{group}-{filename}"

    ids = [f"{prefix}{i:03}" for i in range(1, count + 1)]
    refs = indexed(ROOT / "验证样本" / (name + ".csv"), "id", ids)
    samples = indexed(TEST_DIR / name / "样本.csv", "id", ids)
    for sid, sample in samples.items():
        expected = {key: refs[sid][key] for key in ("id", "claim", "image")}
        require(sample == expected, f"{name} {sid} 的样本字段、主张或配图路径不符")
    predictions = indexed(record("计分预测.csv"), "id", ids)
    details = indexed(record("逐条结果.csv"), "编号", ids)
    attempts = defaultdict(list)
    for run in rows(record("运行尝试.csv")):
        require(run["编号"] in refs, "未知运行 " + run["编号"])
        attempts[run["编号"]].append(run)
    labels, outputs, problems = {}, {}, []
    for sid in ids:
        ref, pred, row = refs[sid], predictions[sid], details[sid]
        key, image = ref["source_key"], ref["image_sha256"]
        require(key not in sources and image not in images, sid + " 来源或图片重复")
        sources.add(key)
        images.add(image)
        require((ref["dataset"], key, image) == (row["数据集"], row["来源键"], row["图片SHA256"]),
                sid + " 来源与图片摘要不符")
        labels[sid] = LABELS[ref["expected"]]
        require(labels[sid] == row["参考"] == ref["label_zh"], sid + " 参考标签不符")
        runs = attempts[sid]
        require(1 <= len(runs) <= 2, sid + " 尝试次数异常")
        for i, run in enumerate(runs, 1):
            require(run["运行编号"] == f"{sid}-{i:03}", sid + " 运行编号不符")
            require((run["计入主成绩"] == "是") == (i == len(runs)), sid + " 重复或漏计")
            require(i == len(runs) or run["状态"] == "failed", sid + " 成功后被再次运行")
        require(runs[-1]["运行编号"] == pred["run_id"] == row["计分运行"], sid + " 计分运行不符")
        require(runs[-1]["状态"] == pred["status"] == row["状态"], sid + " 状态不符")
        require(math.isclose(float(row["耗时秒"]), float(pred["seconds"]), abs_tol=0.011), sid + " 耗时不符")
        if pred["status"] == "completed":
            outputs[sid] = LABELS[pred["verdict"]]
            if row["反搜"] in ("失败", "未调用", "跳过"):
                problems.append(sid)
        else:
            require(pred["status"] == "failed" and not pred["verdict"], sid + " 无效结论")
            outputs[sid] = "未完成"
        require(outputs[sid] == row["系统判定"], sid + " 预测不符")
        correct = labels[sid] == outputs[sid]
        require((row["正确"] == "是") == correct, sid + " 计分不符")
        require(correct or row["复核备注"], sid + " 缺少复核备注")
    require(Counter(labels.values()) == {"图文错配": 2*count//5, "反驳": count//5,
                                       "支持": count//5, "证据不足": count//5}, name + " 类别配额不符")

    extra = outputs.copy()
    retries = indexed(record("反搜补测.csv"), "编号", problems)
    for sid, retry in retries.items():
        require(retry["原运行"] == predictions[sid]["run_id"] and retry["补测运行"] == sid + "-R01",
                sid + " 补测运行编号不符")
        require(retry["原判定"] == outputs[sid] and retry["原反搜"] == details[sid]["反搜"]
                and retry["参考"] == labels[sid], sid + " 补测基准不符")
        recovered = retry["补测状态"] == "completed" and retry["补测反搜"] in ("有候选", "空结果")
        require(recovered == (retry["恢复"] == "是"), sid + " 补测采纳不符")
        if recovered:
            require(retry["补测判定"] in LABELS.values(), sid + " 补测结论无效")
            extra[sid] = retry["补测判定"]
        require(extra[sid] == retry["单列统计判定"], sid + " 补测统计不符")
    saved = load(record("评分.json"))
    verify_score(name, saved["primary"], labels, outputs)
    verify_score(name + "（反搜补测单列）", saved["supplement"], labels, extra)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-code", action="store_true", help="比对实测版程序的 SHA-256 文件摘要")
    args = parser.parse_args()
    manifest = load(HERE / "实测版本清单.json")
    require(len(manifest["records"]) == 12, "评分文件清单不完整")
    check_hashes(manifest["records"])
    if args.check_code:
        require(len(manifest["files"]) == 156, "实测文件清单不完整")
        check_hashes(manifest["files"])
        print("156 个实测程序文件与版本清单一致。")
    sources, images = set(), set()
    for group in GROUPS:
        verify_group(*group, sources, images)
    print(f"已核对 {len(sources)} 条样本的主张、配图路径、来源键和图片摘要，未读取原图。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, csv.Error) as exc:
        raise SystemExit(f"复核失败　{exc}") from exc
