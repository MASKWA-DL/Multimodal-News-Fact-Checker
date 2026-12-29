"""Source-backed news elements. The model selects passages, never supplies quotations."""
import json
import re

from factcheck.utils.parsing import strip_media_refs


ELEMENTS = {"who": "主体", "when": "时间", "where": "地点", "what": "事件",
            "why": "原因", "how": "方式", "quantity": "数量", "image": "图文关联"}
COVERAGE = {"gap": "缺少证据", "background": "仅有背景", "covered": "有直接证据",
            "disputed": "说法有分歧"}
STANCES = {"support": "支持", "oppose": "反对", "background": "背景"}


def _plain(text):
    return " ".join(strip_media_refs(text or "").split())


def _terms(text):
    # Chinese phrases have no word separators. Use overlapping pairs for ranking only.
    return (set(re.findall(r"[a-z]{4,}|\d+", text.lower()))
            | set(re.findall(r"(?=([\u3400-\u9fff]{2}))", text)))


def _passages(text, claim, summary):
    """Short contiguous passages from the retained page, including late corrections."""
    text = strip_media_refs(text or "")
    keywords = _terms(claim) | _terms(summary)
    candidates = {}
    for sentence in re.split(r"\n+|(?<=[。！？])|(?<=[.!?])\s+", text):
        sentence = _plain(sentence)
        if not sentence or sentence.startswith(("![", "http://", "https://")):
            continue
        for start in range(0, len(sentence), 200):
            passage = sentence[start:start + 240]
            if len(re.findall(r"\w", passage)) < 4:
                continue
            score = len(_terms(passage) & keywords)
            if re.search(r"correction|clarification|photograph|caption|更正|澄清|图注|拍摄", passage, re.I):
                score += 3
            candidates[passage] = score
            if start + 240 >= len(sentence):
                break
    return sorted(candidates, key=candidates.get, reverse=True)[:6]


def passage_catalog(doc):
    """Only sources available to the judge may be linked to a fact."""
    sources = doc.decision_sources()
    catalog = {}
    blocks = [block for block in doc.record if hasattr(block, "evidences")]
    # Each review follows exactly one new EvidenceBlock. Keep prior associations
    # and summaries, but only resend old page text to recover an incomplete index.
    if doc.fact_index and not doc.index_note:
        blocks = blocks[-1:]
    for block in blocks:
        for evidence in block.evidences:
            for source in getattr(evidence.raw, "sources", ()) or ():
                key = getattr(source, "quality_entry_id", None)
                row = sources.get(key)
                if not row:
                    continue
                passages = _passages(source.text, doc.claim.text, row["summary"])
                for number, passage in enumerate(passages, 1):
                    catalog[f"{key}#{number}"] = dict(source=key, quote=passage, quality=row["quality"])
    return catalog


def _coverage(links):
    direct = {link["stance"] for link in links} - {"background"}
    if len(direct) == 2:
        return "disputed"
    if direct:
        return "covered"
    return "background" if links else "gap"


def _parse_response(response):
    if isinstance(response, dict):
        return response
    if isinstance(response, str):
        content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", response, flags=re.I)
        try:
            data = json.loads(content)
        except (ValueError, RecursionError):
            # Older procedures can still return plain analysis. Never leak a partial
            # JSON response or unvalidated citations into downstream prompts.
            if not content.lstrip().startswith(("{", "[")):
                return {"summary": content}
        else:
            if isinstance(data, dict):
                return data
    return {}


def update_index(doc, response, catalog):
    """Freeze the original claim spans once. Merge new links without changing past rounds."""
    data = _parse_response(response)
    summary = data.get("summary")
    facts = data.get("facts")
    previous = doc.fact_index
    rows = {fact["id"]: dict(fact, links=list(fact["links"])) for fact in previous}
    claim = _plain(re.sub(r"^The image\s+<image:\d+>\s*", "", doc.claim.text))
    known, seen = set(), set()
    rejected = 0
    for item in facts if isinstance(facts, list) else ():
        if not isinstance(item, dict) or not isinstance(item.get("links"), list):
            rejected += 1
            continue
        if previous:
            fid = item.get("id")
            if not isinstance(fid, str) or fid not in rows or fid in seen:
                rejected += 1
                continue
            row = rows[fid]
            if (item.get("element", row["element"]) != row["element"]
                    or item.get("text", row["text"]) != row["text"]):
                rejected += 1
                continue
        else:
            kind, span = item.get("element"), item.get("text")
            span = _plain(span) if isinstance(span, str) else ""
            if (not isinstance(kind, str) or kind not in ELEMENTS or not span or len(span) > 240
                    or span not in claim or (kind, span) in known
                    or (kind == "image" and not doc.claim.images)):
                rejected += 1
                continue
            known.add((kind, span))
            fid = f"F{len(rows) + 1}"
            row = rows[fid] = dict(id=fid, element=kind, text=span, links=[])
        seen.add(fid)
        # One source may address many facts, but cannot vote twice on the same fact.
        linked = {link["source"] for link in row["links"]}
        for link in item["links"]:
            if (not isinstance(link, dict) or not isinstance(link.get("ref"), str)
                    or link["ref"] not in catalog or not isinstance(link.get("stance"), str)
                    or link["stance"] not in STANCES):
                rejected += 1
                continue
            entry = catalog[link["ref"]]
            if entry["source"] in linked:
                continue
            stance = link["stance"] if entry["quality"] == "accepted" else "background"
            row["links"].append(dict(entry, stance=stance))
            linked.add(entry["source"])
        row["coverage"] = _coverage(row["links"])
    doc.fact_index = list(rows.values())
    if not seen:
        doc.index_note = ("本轮未能更新要素索引，保留上轮记录。" if previous
                          else "本轮未生成有效的要素索引，按逐条来源继续核验。")
    elif rejected or (previous and len(seen) != len(previous)):
        doc.index_note = "部分要素或引文未通过校验，仅展示可追溯的关联。"
    else:
        doc.index_note = ""
    return summary.strip() if isinstance(summary, str) else ""


def index_section(facts):
    """Compact cross-reference used in the shared report, not a new source."""
    if not facts:
        return ""
    lines = ["## 新闻要素与证据索引", "覆盖情况仅用于定位材料，真实性以最终裁决为准。"]
    for fact in facts:
        refs = []
        for stance, label in STANCES.items():
            ids = [link["source"] for link in fact["links"] if link["stance"] == stance]
            if ids:
                refs.append(label + " " + "、".join(ids))
        span = re.sub(r"([\\`*_{}\[\]<>])", r"\\\1", fact["text"])
        lines.append("- " + " · ".join([fact["id"], ELEMENTS[fact["element"]], span,
                                       COVERAGE[fact["coverage"]], *refs]))
    return "\n\n" + "\n".join(lines)
