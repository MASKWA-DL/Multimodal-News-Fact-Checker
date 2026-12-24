"""Keep source images and image identity claims separate from generated prose."""
import re

from factcheck.utils.parsing import strip_media_refs


COMPARISON_NOTES = {
    "pixel_equal": "候选图与输入图的解码像素一致，不能据此认定首发来源或拍摄地点",
    "similar": "候选图与输入图相似，不能确认是同一张照片",
    "no_match": "未找到可靠的同图对应关系，仅限本次候选图，不能排除其他版本",
    "unverified": "未能比对，不能据此判断图片是否相同",
}


def adjacent_photo_text(page, comparison):
    """Return the paragraph next to one measured image, never an inferred caption."""
    if (comparison.get("status") not in {"aligned", "pixel_equal"}
            or comparison.get("candidate") not in {"lens", "page"}):
        return ""
    url = comparison.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return ""
    # A standalone Markdown image and an exact URL (including its query).
    # A gallery, duplicate placement, or an intervening heading is ambiguous.
    text = strip_media_refs(page or "")
    matches = [m for m in re.finditer(r"!\[[^\]\n]*\]\(([^\s)]+)\)", text)
               if m[1] == url]
    if len(matches) != 1:
        return ""
    match = matches[0]
    if text[:match.start()].rsplit("\n", 1)[-1].strip():
        return ""
    tail = text[match.end():]
    if not re.match(r"^[ \t]*\r?\n", tail):
        return ""
    paragraph = re.split(r"\n[ \t]*\r?\n", tail.lstrip(), maxsplit=1)[0]
    if (not 20 <= len(paragraph) <= 600 or re.search(
            r"(?m)^\s*(?:#|>|[*+-]\s|[-_=]+[ \t]*$)|!\[|\]\(|https?://", paragraph)):
        return ""
    return " ".join(paragraph.split())


def comparison_note(comparison):
    if not comparison:
        return ""
    kind = {"lens": "反搜候选图", "page": "网页插图", "preview": "图片搜索预览图",
            "thumbnail": "缩略图"}.get(comparison.get("candidate"), "候选图")
    if comparison["status"] == "aligned":
        return (f"图像比对 · {kind}局部对齐，强烈支持同一照片的裁剪、缩放或重编码版本。"
                f"几何一致的特征点 {comparison['inliers']}/{comparison['matches']}，"
                f"覆盖输入图 {comparison['input_coverage']:.1%}，"
                f"覆盖候选图 {comparison['candidate_coverage']:.1%}。"
                "该结果独立于网页文字质量，不验证标题、地点、时间或首发来源。")
    return f"图像比对 · {kind} · " + COMPARISON_NOTES[comparison["status"]]


# Secondary guard for common unsupported assertions, including those made
# without a media token. Never promote a source based on these words.
_IDENTITY = re.compile(
    r"\b(?:exact(?:ly)?(?: the)?(?: same)?|identical|same)\s+"
    r"(?:(?:viral|widely (?:shared|circulated)|reposted|archival|news)\s+)?"
    r"(?:photo(?:graph)?|image|picture)\b"
    r"|\b(?:found|located|published|hosts?|contains?|shows?|displays?|uses?|embeds?)\s+"
    r"(?:the |this )?original (?:photo(?:graph)?|image|picture)\b"
    r"|\b(?:photo(?:graph)?s?|images?|pictures?)\s+(?:are|is|were|was)\s+"
    r"(?:an? )?(?:identical|the same|(?:an? )?exact match)\b"
    r"|\b(?:reverse (?:image )?search|lens)\b.{0,50}\bexact match\b"
    r"|(?:同一[张幅]|相同|一致|一模一样)的?(?:网传|流传的|广泛传播的)?(?:原图|照片|图片|相片|图像|配图)"
    r"|(?:是|为|有|系|确认|确定)(?:完全)?(?:同图|同一张)"
    r"|(?:照片|图片|配图|图像|两图|输入图|首图)[^，,。！？\n]{0,16}(?:完全一致|完全相同|一模一样)"
    r"|(?:找到|使用|刊登|发布|包含|就是|确认|确定|证实|锁定|匹配到)了?.{0,10}(?:原图|同一张|同一幅)",
    re.I,
)
_UNCERTAIN = re.compile(
    r"\b(?:not|no|never|cannot|can't|couldn't|unconfirmed|unclear|unverified|whether|"
    r"may|might|possibly|insufficient|unable to)\b|无法|不能|不足以|尚未|未能|未找到|"
    r"未确认|并非|不是|不一定|没有|不确定|是否|可能|不代表|不等于|不$", re.I,
)
_URL = re.compile(r"https?://[^\s)<>\]，。]+")
_ENTRY = re.compile(r"\[(\d+:\d+)\]")
_OVERSTATED_NEGATIVE = re.compile(
    r"\bnone of (?:their|its|the (?:site|page)'s) (?:images|photos|pictures) match"
    r"|\b(?:failed|did not pass) (?:the )?(?:whole[- ]image|pixel|image) comparison\b"
    r"|(?:网页|网站|页面)(?:上的?|内的?)?(?:所有|全部)(?:图片|照片|配图).{0,6}(?:不匹配|比对失败)",
    re.I,
)


def verified_pages(doc, status="pixel_equal"):
    """Keep geometric alignment distinct from pixel equality and text quality."""
    claim_refs = {image.reference for image in doc.claim.images}
    pages = set()
    for block in doc.record:
        for evidence in getattr(block, "evidences", ()):
            for source in getattr(evidence.raw, "sources", ()) or ():
                comparison = getattr(source, "image_comparison", None) or {}
                image = getattr(source.query, "image", None)
                ref = getattr(image, "reference", None) or getattr(source, "compared_input", None)
                if comparison.get("status") == status and source.is_relevant() and ref in claim_refs:
                    pages.add(source.url)
    return pages


def clean_prose(text, verified=(), aligned=(), *, cited_images=None):
    """Return plain text and whether an unsupported identity assertion was removed."""
    text = strip_media_refs(text or "")
    removed = False
    kept = []
    for sentence in re.split(r"(?<=[.!?])(?=\s)|(?<=[。！？])|(?<=\n)", text):
        prose = _URL.sub("", sentence).replace("*", "")
        # A candidate-level non-detection cannot establish an absence across
        # a site. Leave comparison outcomes to the per-source measurements.
        if _OVERSTATED_NEGATIVE.search(prose):
            continue
        for match in _IDENTITY.finditer(prose):
            prefix = re.split(r"[,，;；]|\bbut\b|但是|然而", prose[:match.start()], flags=re.I)[-1]
            if (_UNCERTAIN.search(prefix[-60:]) or _UNCERTAIN.search(match.group())
                    or sentence.rstrip().endswith(("?", "？"))):
                continue
            cited = {url.rstrip(".,") for url in _URL.findall(sentence)}
            allowed = set(verified)
            strict = re.search(r"\b(?:exact|exactly|identical|pixels?)\b|完全|像素|一模一样", prose, re.I)
            if not strict:
                allowed.update(aligned)
            # Inline IDs must be in this decision's source list. A Sources:
            # line elsewhere cannot authorize a sentence about some other site.
            ids = set(_ENTRY.findall(prose)) if cited_images is not None else set()
            strengths = {"pixel_equal"} if strict else {"pixel_equal", "aligned"}
            if ((cited or ids) and cited.issubset(allowed)
                    and all(cited_images.get(key) in strengths for key in ids)
                    and not re.search(r"\boriginal\b|\blead (?:image|illustration)|原图|首图|首发", prose, re.I)):
                continue
            removed = True
            break
        else:
            kept.append(sentence)
    result = "".join(kept).strip()
    return result, removed or bool(text and not result)


def clean_report_text(text, doc, *, cited_images=None):
    return clean_prose(text, verified_pages(doc), verified_pages(doc, "aligned"), cited_images=cited_images)
