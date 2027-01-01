"""Offline publisher identity hints. None of these grades is a fact verdict."""
import csv
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2] / "resources" / "authority"
CATEGORIES = {
    "official": "机构官网", "government": "政府机构", "education": "教育科研",
    "healthcare": "医疗机构", "facility": "研究设施", "archive": "档案或图库",
    "newsroom": "新闻媒体", "agency": "通讯社", "journal": "学术出版",
    "platform": "开放或商业平台", "release": "新闻稿分发", "aggregator": "聚合或数据库",
    "unknown": "未收录",
}
DIRECTORIES = {
    "cn.html": "https://www.gov.cn/home/2023-03/29/content_5748953.htm",
    "cn2.html": "https://www.gov.cn/home/2023-03/29/content_5748954.htm",
    "us.csv": "https://github.com/cisagov/dotgov-data/blob/main/current-federal.csv",
}


def host(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or parsed.username is not None or not parsed.hostname:
            return ""
        if parsed.port not in (None, 80, 443):
            return ""
        return parsed.hostname.rstrip(".").lower().encode("idna").decode().removeprefix("www.")
    except (ValueError, UnicodeError):
        return ""


@lru_cache(maxsize=1)
def directory():
    with (ROOT / "directory.tsv").open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, delimiter="\t")
        next(reader)
        return {key: fields for key, *fields in reader}


def identify(url):
    """Match exact registered hosts only. A hosted user page does not own its parent's grade."""
    domain = host(url)
    row = directory().get(domain)
    if not row:
        return dict(domain=domain, category="unknown", organization="", field="", reference="", grade="U")
    category, name, area, ref = row
    if ref == "manual":
        reference = "https://" + domain + "/"
        registry = "project"
    elif ref.startswith("Q"):
        reference = "https://www.wikidata.org/wiki/" + ref
        registry = "Wikidata"
    else:
        reference = DIRECTORIES.get(ref, "https://ror.org/" + ref)
        registry = ref if ref in DIRECTORIES else "ROR"
    grade = "C"
    if category in ("official", "government"):
        grade = "A"
    elif category in ("agency", "newsroom"):
        grade = "B"
    return dict(domain=domain, category=category, organization=name, field=area,
                reference=reference, grade=grade, registry=registry)


def page_grade(identity, kind, fit, quality):
    """Grade the page's use on this subject. No blanket endorsement for a listed host."""
    if kind == "listing" or quality != "accepted":
        return "D"
    if identity["grade"] == "U":
        return "U"
    if fit != "yes" or kind in ("release", "reprint", "commentary", "unknown", "aggregation"):
        return "C"
    if identity["category"] in ("education", "healthcare", "archive", "facility") and kind == "record":
        return "A"
    return identity["grade"]
