"""Report capabilities separately from execution, retained evidence and actual citations."""
from factcheck.common.events import emit

NAMES = {"web_search": "网页检索", "image_search": "图片检索", "reverse_search": "反向图片检索"}
IMPACT = {"web_search": "网页报道和原始记录", "image_search": "其他候选图片与图注",
          "reverse_search": "输入图片的历史出处"}
STATES = {"not_applicable": "不适用", "disabled": "未启用", "unused": "已启用未调用",
          "skipped": "跳过", "failed": "失败", "empty": "成功但无结果",
          "filtered": "未保留可用来源", "success": "成功", "mixed": "多种结果"}


def capabilities(actions, has_image):
    result = {}
    names = {action.name for action in actions}
    for key, label in NAMES.items():
        enabled = key in names
        if key == "reverse_search" and not has_image:
            state, reason = "not_applicable", "纯文本输入，无配图"
        elif not enabled:
            state, reason = "disabled", "本次检索引擎或允许动作中未启用该工具"
        else:
            state, reason = "unused", "本次规划未选用"
        result[key] = {"name": label, "enabled": enabled, "status": state,
                       "reason": reason, "attempts": [], "cited": []}
    return result


def attempt(result, engine=""):
    """Use fixed public reasons. Do not copy arbitrary exception messages or URLs."""
    failed = bool(getattr(result, "failed", False))
    skipped = getattr(result, "skip_reason", "")
    raw = str(getattr(result, "host_error", "") or skipped or "")
    if failed or skipped:
        status = "failed" if failed else "skipped"
        reason = "检索服务调用失败" if failed else "未满足工具使用条件"
        for cue, label in (("图片仓库下载", "图片仓库下载失败"), ("图片仓库不可访问", "图片仓库不可访问"),
                           ("图片仓库返回空内容", "图片仓库返回空内容"), ("解码", "公开图片无法解码"),
                           ("图片仓库返回 HTTP", "图片仓库响应异常"),
                           ("不匹配", "公开图片与输入不匹配"), ("不一致", "公开图片与输入不一致"),
                           ("托管", "临时托管不可用或未获授权"), ("未发布", "未找到已发布的图片"),
                           ("未配置", "未配置所需服务"), ("Lens", "Lens 服务请求失败"),
                           ("超时", "服务响应超时"), ("timeout", "服务响应超时")):
            if cue.casefold() in raw.casefold():
                reason = label
                break
    elif not getattr(result, "sources", ()):
        status, reason = "empty", "没有返回新来源"
    else:
        status, reason = "success", ""
    return {"engine": engine, "status": status, "reason": reason}


def record(doc, name, evidence):
    if doc is None or name not in getattr(doc, "tool_status", {}):
        return
    item = doc.tool_status[name]
    raw = evidence.raw
    attempts = getattr(raw, "attempts", None) or [attempt(raw)]
    for entry in attempts:
        row = {**entry, "iteration": len(doc.rounds)+1, "sources": []}
        if entry["status"] == "success":
            row["sources"] = [s.quality_entry_id for s in getattr(raw, "sources", ())
                              if getattr(s, "quality_entry_id", None) and s.is_relevant()]
            if not row["sources"]:
                row.update(status="filtered", reason="没有可用的来源摘要")
        item["attempts"].append(row)
    states = {r["status"] for r in item["attempts"]}
    item["status"] = states.pop() if len(states) == 1 else "mixed"
    item["reason"] = "、".join(dict.fromkeys(r["reason"] for r in item["attempts"] if r["reason"]))


def finish(doc):
    cited = ((doc.rounds[-1].get("grounding") or {}).get("sources", []) if doc.rounds else [])
    for key, item in doc.tool_status.items():
        ids = {sid for a in item["attempts"] for sid in a["sources"]}
        item["cited"] = [sid for sid in cited if sid in ids]
        if item["status"] == "not_applicable":
            effect = "无需图片溯源"
        elif item["cited"]:
            effect = "裁决引用 " + "、".join(item["cited"])
        elif ids:
            effect = "返回过材料，最终裁决未直接引用"
        elif key == "reverse_search":
            effect = "未通过反搜核实图片的历史出处，仍可查阅网页图注或图片比对结果"
        else:
            effect = f"未通过此途径获得{IMPACT[key]}，其他工具仍可提供证据"
        item["impact"] = effect
    emit("tool", "overview", tool_status=doc.tool_status)


def describe(item):
    return " · ".join(str(s) for s in (item["name"], STATES[item["status"]],
                          f"{len(item['attempts'])} 次", item["reason"], item.get("impact")) if s)
