"""Exclude published fact-checks before a search result reaches any model."""
import posixpath
import re
import socket
from ipaddress import ip_address
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import requests

fact_checking_urls = [
    "snopes.com",
    "politifact.com",
    "factcheck.org",
    "truthorfiction.com",
    "fullfact.org",
    "leadstories.com",
    "hoax-slayer.net",
    "checkyourfact.com",
    "reuters.com/fact-check",
    "reuters.com/article/fact-check",
    "apnews.com/APFactCheck",
    "factcheck.afp.com",
    "poynter.org",
    "factcheck.ge",
    "vishvasnews.com",
    "boomlive.in",
    "altnews.in",
    "thequint.com/news/webqoof",
    "factcheck.kz",
    "data.gesis.org/claimskg/claim_review",
]


class ExcludedSource(Exception):
    """A policy exclusion must never trigger a fallback to a cached snippet."""

    def __init__(self, url: str, reason: str):
        super().__init__(reason)
        self.url = url


def is_fact_checking_site(url: str) -> bool:
    """Match publisher domains and designated review sections, not arbitrary substrings."""
    try:
        parts = urlsplit(url)
        host = unquote(parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    path = posixpath.normpath("/" + unquote(parts.path).lstrip("/")).lower()
    for rule in fact_checking_urls:
        domain, _, section = rule.lower().partition("/")
        if host == domain or host.endswith("." + domain):
            if not section or path.startswith("/" + section):
                return True
    return False


# Offline snapshot of https://www.google.com/supported_domains (2026-12-21).
# Only search domains and their www aliases handle these redirect paths.
_GOOGLE_SEARCH_DOMAINS = frozenset(
    "google." + suffix for suffix in """
    ad ae al am as at az ba be bf bg bi bj bs bt by ca cat cd cf cg ch ci cl cm cn co.ao
    co.bw co.ck co.cr co.id co.il co.in co.jp co.ke co.kr co.ls co.ma co.mz co.nz co.th
    co.tz co.ug co.uk co.uz co.ve co.vi co.za co.zm co.zw com com.af com.ag com.ar com.au
    com.bd com.bh com.bn com.bo com.br com.bz com.co com.cu com.cy com.do com.ec com.eg
    com.et com.fj com.gh com.gi com.gt com.hk com.jm com.kh com.kw com.lb com.ly com.mm
    com.mt com.mx com.my com.na com.ng com.ni com.np com.om com.pa com.pe com.pg com.ph
    com.pk com.pr com.py com.qa com.sa com.sb com.sg com.sl com.sv com.tj com.tr com.tw
    com.ua com.uy com.vc com.vn cv cz de dj dk dm dz ee es fi fm fr ga ge gg gl gm gr gy hn
    hr ht hu ie im iq is it je jo kg ki kz la li lk lt lu lv md me mg mk ml mn mu mv mw ne
    nl no nr nu pl pn ps pt ro rs ru rw sc se sh si sk sm sn so sr st td tg tl tm tn to tt
    vu ws
    """.split()
)


def is_redirector(url: str) -> bool:
    parts = urlsplit(url)
    host = unquote(parts.hostname or "").lower().rstrip(".")
    return (host.removeprefix("www.") in _GOOGLE_SEARCH_DOMAINS and
            parts.path.lower().rstrip("/") in {"/goto", "/url", "/imgres"})


def check_url(url: str, *, final=False):
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError
    except ValueError:
        raise ExcludedSource(url, "无法识别来源网址") from None
    if is_fact_checking_site(url):
        raise ExcludedSource(url, "来源为已知事实核查网站或核查栏目")
    if is_redirector(url):
        for name, value in parse_qsl(parts.query):
            if name.lower() in {"url", "q", "imgurl", "imgrefurl"} and is_fact_checking_site(value):
                raise ExcludedSource(value, "跳转目标为已知事实核查网站或核查栏目")
        if final:
            raise ExcludedSource(url, "无法确认跳转后的实际来源")


# High-specificity markers for syndicated reviews. Merely citing a publisher
# or reporting that local journalists have checked a claim is not a verdict.
_REVIEW = re.compile(
    r'\b(?:snopes|politifact|factcheck\.org|afp fact check|full fact)\b'
    r"(?:['’]s)?\s+(?:fact[- ]check\b|(?:has\s+)?(?:rated|debunked|concluded|determined|found)\b)"
    r"|(?:originally published (?:by|on)|fact[- ]checked by)\s+(?:snopes|politifact|factcheck\.org)\b"
    r"|(?:^|\n)\s*(?:fact[- ]check|事实核查|事实核验)\s*[:：]"
    r"|\bclaim\s*:.{1,500}?\b(?:rating|verdict)\s*:\s*(?:true|false|misleading|mixture)\b",
    re.I | re.S,
)


def check_content(url: str, text: str):
    if _REVIEW.search(text or ""):
        raise ExcludedSource(url, "内容包含明确的事实核查或转载结论标记")


def _check_public_host(url: str):
    parts = urlsplit(url)
    if parts.username is not None or parts.port not in (None, 80, 443):
        raise ExcludedSource(url, "不支持的图片地址")
    addresses = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ip_address(addr[4][0]).is_global or ip_address(addr[4][0]).is_multicast
                            for addr in addresses):
        raise ExcludedSource(url, "非公网图片地址")


def checked_get(url: str, *, public_only=False, **kwargs) -> requests.Response:
    """Validate each HTTP hop before following it, including relative locations."""
    for _ in range(6):
        check_url(url)
        if public_only:
            _check_public_host(url)
        response = requests.get(url, allow_redirects=False, **kwargs)
        actual = response.url if isinstance(getattr(response, "url", None), str) and response.url else url
        if response.status_code not in (301, 302, 303, 307, 308):
            try:
                check_url(actual, final=True)
            except ExcludedSource:
                response.close()
                raise
            return response
        location = response.headers.get("Location")
        response.close()
        check_url(actual)
        if not location:
            raise ExcludedSource(actual, "跳转缺少目标网址")
        try:
            url = urljoin(actual, location)
        except ValueError:
            raise ExcludedSource(actual, "无法识别跳转目标") from None
    raise ExcludedSource(url, "来源跳转次数超限")
