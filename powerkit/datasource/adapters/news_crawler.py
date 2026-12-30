"""电力市场资讯与政策公告爬虫适配器（静态 HTML / RSS / Atom / JSON）。

合规边界：
- 仅采集无需企业 U-Key、无需登录的公开页面、RSS/Atom 或 JSON 列表。
- 检测到 HTTP 401/403/412/429 或 WAF/验证码挑战时立即停止或跳过，严禁绕过、求解或伪造重试。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

import httpx
import pandas as pd

from powerkit.datasource.base import (
    DATE_RE,
    BasePowerDataAdapter,
    check_table_structure,
    validate_date_range,
)
from powerkit.datasource.news_identity import article_copy, article_url
from powerkit.datasource.profiles import (
    PROVINCE_PROFILES,
    normalize_news_scope,
)
from powerkit.datasource.store import (
    NEWS_CATEGORIES,
    NEWS_COLUMNS,
    MarketDataStore,
)
from powerkit.timegrid import SHANGHAI

if TYPE_CHECKING:
    from powerkit.storage import PowerStorage

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; powerkit-datasource/0.1; +local)"
MAX_CONTENT_CHARS = 200_000
MAX_SUMMARY_CHARS = 240


class AntiBotChallengeError(RuntimeError):
    """目标站点返回访问受限、WAF 或验证码挑战时抛出（禁止绕过）。"""


@dataclass(frozen=True)
class NewsSourcePreset:
    preset_id: str
    name: str
    url: str
    format: str
    default_category: str
    supports_detail: bool
    description: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


NEWS_SOURCE_PRESETS: dict[str, NewsSourcePreset] = {
    "bjx_spot": NewsSourcePreset(
        preset_id="bjx_spot",
        name="北极星售电网-电力现货市场",
        url="https://shoudian.bjx.com.cn/dlxh/",
        format="html",
        default_category="spot",
        supports_detail=False,
        description="各省电力现货市场动态、出清与运行进展列表（详情页存在动态校验，默认仅采列表元数据）",
    ),
    "bjx_policy": NewsSourcePreset(
        preset_id="bjx_policy",
        name="北极星售电网-电力市场政策公告",
        url="https://shoudian.bjx.com.cn/zc/",
        format="html",
        default_category="policy",
        supports_detail=False,
        description="电力市场交易政策、收费标准与征求意见汇总列表（默认仅采列表元数据）",
    ),
    "bjx_news": NewsSourcePreset(
        preset_id="bjx_news",
        name="北极星售电网-电力市场要闻",
        url="https://shoudian.bjx.com.cn/yw/",
        format="html",
        default_category="industry",
        supports_detail=False,
        description="售电与电力市场行业要闻列表（默认仅采列表元数据）",
    ),
    "cpnn_industry": NewsSourcePreset(
        preset_id="cpnn_industry",
        name="中国电力新闻网-行业资讯",
        url="https://www.cpnn.com.cn/news/hy/",
        format="html",
        default_category="industry",
        supports_detail=True,
        description="中国能源新闻网/电力报公开行业新闻与政策解读（支持静态正文抓取）",
    ),
    "chinapower_policy": NewsSourcePreset(
        preset_id="chinapower_policy",
        name="中国电力网-政策文件",
        url="https://www.chinapower.com.cn/zhengcefagui/zhengcewenjian/",
        format="html",
        default_category="policy",
        supports_detail=True,
        description="中国电力网政策法规频道文件列表（支持静态正文抓取）",
    ),
    "chinapower_news": NewsSourcePreset(
        preset_id="chinapower_news",
        name="中国电力网-国内电力要闻",
        url="https://www.chinapower.com.cn/xw/gnxw/",
        format="html",
        default_category="industry",
        supports_detail=True,
        description="中国电力网国内能源与电力行业要闻（支持静态正文抓取）",
    ),
}


def list_news_presets() -> list[dict[str, Any]]:
    return [preset.to_dict() for preset in NEWS_SOURCE_PRESETS.values()]


_NAV_NOISE_TITLES = frozenset({
    "网站简介",
    "服务项目",
    "广告服务",
    "帮助信息",
    "联系我们",
    "友情链接",
    "友情连接",
    "关于我们",
    "用户注册",
    "版权声明",
    "隐私政策",
    "返回首页",
    "首页",
    "更多",
    "登录",
    "注册",
    "上一页",
    "下一页",
    "末页",
})

_FULL_DT_RE = re.compile(
    r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})日?"
    r"(?:[\sT]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?"
)
_URL_DATE_PATTERNS = (
    re.compile(r"/(20\d{2})-(\d{2})-(\d{2})/"),
    re.compile(r"/(20\d{2})/(\d{2})-(\d{2})/"),
    re.compile(r"/(20\d{2})(\d{2})(\d{2})/"),
    re.compile(r"[/_-]t?(20\d{2})(\d{2})(\d{2})[_.-]"),
)
_DOC_NO_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z]{2,14})\s*[〔\[【(（]\s*(20\d{2})\s*[〕\]】)）]\s*(\d{1,5})\s*号"
)

_ANTIBOT_STATUS_MESSAGES = {
    401: "HTTP 401 未授权访问（拒绝绕过认证）",
    403: "HTTP 403 访问被拒绝（可能触发反爬或权限限制）",
    412: "HTTP 412 触发站点前置校验（拒绝绕过）",
    429: "HTTP 429 请求过于频繁（已停止抓取）",
}

_ANTIBOT_BODY_MARKERS: tuple[tuple[str, str], ...] = (
    ("acw_sc__v2", "检测到 WAF JavaScript 挑战（acw_sc__v2）"),
    ('"trace".concat("id")', "检测到详情页动态校验/反爬脚本（TraceID challenge）"),
    ("cf-turnstile", "检测到 Cloudflare Turnstile 人机验证"),
    ("g-recaptcha", "检测到 reCAPTCHA 人机验证"),
    ("hcaptcha", "检测到 hCaptcha 人机验证"),
    ("请完成安全验证", "检测到站点安全验证提示"),
    ("人机验证", "检测到人机验证提示"),
    ("访问过于频繁", "检测到频率限制提示"),
    ("verify you are human", "检测到反机器人验证提示"),
)

_NOTICE_KEYWORDS = (
    "公告",
    "通知",
    "公示",
    "征求意见",
    "收费标准",
    "结果发布",
    "通告",
    "招标",
)
_POLICY_KEYWORDS = (
    "规则",
    "办法",
    "方案",
    "细则",
    "指导意见",
    "电力法",
    "条例",
    "政策",
    "修订草案",
)
_SPOT_KEYWORDS = (
    "现货",
    "出清",
    "日前电价",
    "实时电价",
    "负电价",
    "分时电价",
    "峰谷",
    "集中竞价",
    "滚动撮合",
    "撮合",
    "储能套利",
    "电价",
)

# 按长度降序匹配，避免简称冲突；先剔除全国性交易中心名称避免误标为北京
_NATIONAL_EXCHANGE_STRIPS = ("北京电力交易中心", "国家电网", "南方电网", "国家能源局")
_PROVINCE_MATCHERS: list[tuple[str, str]] = []
for _code, _profile in PROVINCE_PROFILES.items():
    _PROVINCE_MATCHERS.append((_profile.name, _code))
_PROVINCE_MATCHERS.extend([
    ("昆明电力交易中心", "YN"),
    ("广州电力交易中心", "GD"),
    ("内蒙古", "MG"),
    ("内蒙", "MG"),
    ("蒙西", "MG"),
    ("蒙东", "MG"),
])
_PROVINCE_MATCHERS.sort(key=lambda item: len(item[0]), reverse=True)

_JSON_ALIAS_MAP: dict[str, tuple[str, ...]] = {
    "title": ("title", "name", "headline", "标题", "公告标题"),
    "url": ("url", "link", "href", "链接", "地址", "原文链接"),
    "published_at": ("published_at", "pub_date", "pubdate", "publish_time", "发布时间"),
    "publish_date": ("publish_date", "date", "日期", "发布日期"),
    "summary": ("summary", "description", "digest", "abstract", "摘要"),
    "content": ("content", "body", "text", "正文"),
    "doc_number": ("doc_number", "doc_no", "document_no", "文号", "发文字号"),
    "province": ("province", "region", "省份", "区域"),
    "category": ("category", "type", "类别", "分类"),
    "source_id": ("source_id", "source", "来源"),
}


def _strip_tags(raw_html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def _normalize_url(raw_url: str, base_url: str = "") -> str:
    href = unescape(str(raw_url or "")).strip()
    if not href:
        return ""
    low = href.lower()
    if low.startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
        return ""
    resolved = urljoin(base_url, href) if base_url else href
    parts = urlsplit(resolved)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, parts.query, ""))


def _valid_date_parts(year: int, month: int, day: int) -> str | None:
    try:
        return datetime(year, month, day).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _parse_datetime_text(text: str | None) -> tuple[str | None, str | None]:
    """解析文本或 RFC-2822 / ISO-8601 时间，返回 (publish_date, published_at)。"""
    if not text:
        return None, None
    raw = str(text).strip()
    if not raw:
        return None, None
    # 尝试 RFC-2822（RSS pubDate 常见）
    if re.search(r"[A-Za-z]{3},?\s+\d{1,2}\s+[A-Za-z]{3}\s+20\d{2}", raw):
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is not None:
                dt = dt.astimezone(SHANGHAI)
            return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            pass
    # 尝试标准 ISO-8601（Atom updated/published）
    try:
        iso_candidate = raw.replace("Z", "+00:00")
        if re.fullmatch(r"20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:[+-]\d{2}:?\d{2})?", iso_candidate):
            dt = datetime.fromisoformat(iso_candidate)
            if dt.tzinfo is not None:
                dt = dt.astimezone(SHANGHAI)
            return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    match = _FULL_DT_RE.search(raw)
    if not match:
        return None, None
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    date_str = _valid_date_parts(year, month, day)
    if not date_str:
        return None, None
    if match.group(4) is not None and match.group(5) is not None:
        hh = int(match.group(4))
        mm = int(match.group(5))
        ss = int(match.group(6) or 0)
        if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
            return date_str, f"{date_str} {hh:02d}:{mm:02d}:{ss:02d}"
    return date_str, f"{date_str} 00:00:00"


def _extract_date_from_url(url: str) -> tuple[str | None, str | None]:
    for pat in _URL_DATE_PATTERNS:
        m = pat.search(url)
        if m:
            date_str = _valid_date_parts(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if date_str:
                return date_str, f"{date_str} 00:00:00"
    return None, None


def _truncate_text(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    cleaned = re.sub(r"\s+", " ", str(text)).strip()
    if not cleaned:
        return None
    return cleaned[:limit]


def _count_real_paragraphs(html_text: str) -> int:
    count = 0
    for block in re.findall(r"<p[^>]*>(.*?)</p>", html_text, flags=re.S | re.I):
        text = _strip_tags(block)
        lower = text.lower()
        if len(text) >= 30 and '"trace"' not in lower and "concat(" not in lower:
            count += 1
    return count


def _count_dated_list_items(html_text: str) -> int:
    count = 0
    for li in re.findall(r"<(?:li|tr|article|dd)[^>]*>.*?</(?:li|tr|article|dd)>", html_text, flags=re.S | re.I):
        if "<a" in li.lower() and (_FULL_DT_RE.search(li) or any(p.search(li) for p in _URL_DATE_PATTERNS)):
            count += 1
    return count


def detect_antibot_challenge(status_code: int, text: str) -> str | None:
    """检测 HTTP 受限响应或 WAF/人机验证挑战；命中时返回原因说明。"""
    if status_code in _ANTIBOT_STATUS_MESSAGES:
        return _ANTIBOT_STATUS_MESSAGES[status_code]
    if not text:
        return None
    lower = text.lower()
    matched_reason: str | None = None
    for marker, reason in _ANTIBOT_BODY_MARKERS:
        if marker in lower:
            matched_reason = reason
            break
    if matched_reason is None:
        return None
    # 若页面确实包含完整列表或正文，不因脚本文案误判
    if _count_dated_list_items(text) >= 3 or _count_real_paragraphs(text) >= 2:
        return None
    return matched_reason


def extract_doc_number(text: str | None) -> str | None:
    """提取公文字号并统一格式为 `机构〔YYYY〕N号`。"""
    if not text:
        return None
    match = _DOC_NO_RE.search(str(text))
    if not match:
        return None
    prefix, year, num = match.group(1), match.group(2), match.group(3)
    return f"{prefix}〔{year}〕{num}号"


def infer_news_province(title: str, text: str = "") -> str:
    """从标题（无命中时回退正文）识别单省编码；0 个或多个省份统一归为 NATIONAL。"""
    def _scan(segment: str) -> set[str]:
        cleaned = segment or ""
        for strip_term in _NATIONAL_EXCHANGE_STRIPS:
            cleaned = cleaned.replace(strip_term, " ")
        found: set[str] = set()
        for token, code in _PROVINCE_MATCHERS:
            if token in cleaned:
                found.add(code)
                cleaned = cleaned.replace(token, " ")
        return found

    title_hits = _scan(title)
    if len(title_hits) == 1:
        return next(iter(title_hits))
    if len(title_hits) > 1:
        return "NATIONAL"
    body_hits = _scan(text)
    if len(body_hits) == 1:
        return next(iter(body_hits))
    return "NATIONAL"


def classify_news_category(
    title: str,
    text: str = "",
    *,
    doc_number: str | None = None,
    default_category: str = "industry",
) -> str:
    """按标题、文号与关键词归类为 notice / policy / spot / industry。"""
    headline = (title or "").strip()
    combined = f"{headline} {text or ''}"
    if any(kw in headline for kw in _NOTICE_KEYWORDS):
        return "notice"
    if any(kw in headline for kw in _POLICY_KEYWORDS):
        return "policy"
    if any(kw in headline for kw in _SPOT_KEYWORDS):
        return "spot"
    if doc_number:
        return "policy"
    if any(kw in combined for kw in _NOTICE_KEYWORDS):
        return "notice"
    if any(kw in combined for kw in _POLICY_KEYWORDS):
        return "policy"
    if any(kw in combined for kw in _SPOT_KEYWORDS):
        return "spot"
    fallback = (default_category or "industry").strip().lower()
    return fallback if fallback in NEWS_CATEGORIES else "industry"


class _HTMLNewsListParser(HTMLParser):
    """提取 li/tr/article/dd 容器及带日期的独立锚点。"""

    _CONTAINER_TAGS = frozenset({"li", "tr", "article", "dd"})
    _SKIP_TAGS = frozenset({"script", "style", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._container_stack: list[dict[str, Any]] = []
        self._anchor_stack: list[dict[str, Any]] = []
        self.container_items: list[dict[str, Any]] = []
        self.standalone_anchors: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag in self._CONTAINER_TAGS:
            self._container_stack.append({"tag": tag, "anchors": [], "text_parts": [], "comments": []})
        elif tag == "a":
            self._anchor_stack.append({
                "href": attr_map.get("href", ""),
                "title_attr": attr_map.get("title", ""),
                "text_parts": [],
                "img_alts": [],
            })
        elif tag == "img" and self._anchor_stack:
            alt = attr_map.get("alt", "").strip()
            if alt:
                self._anchor_stack[-1]["img_alts"].append(alt)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "a" and self._anchor_stack:
            anchor = self._anchor_stack.pop()
            if self._container_stack:
                self._container_stack[-1]["anchors"].append(anchor)
            else:
                self.standalone_anchors.append(anchor)
        elif tag in self._CONTAINER_TAGS and self._container_stack:
            if self._container_stack[-1]["tag"] == tag:
                self.container_items.append(self._container_stack.pop())

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._anchor_stack:
            self._anchor_stack[-1]["text_parts"].append(data)
        # 标题里的政策生效日期不能作为文章发布日期。
        elif self._container_stack:
            self._container_stack[-1]["text_parts"].append(data)

    def handle_comment(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._container_stack:
            self._container_stack[-1]["comments"].append(data)


def _anchor_title(anchor: dict[str, Any]) -> str:
    text = re.sub(r"\s+", " ", "".join(anchor["text_parts"])).strip()
    if len(text) >= 6:
        return text
    title_attr = re.sub(r"\s+", " ", str(anchor["title_attr"])).strip()
    if len(title_attr) >= 6:
        return title_attr
    for alt in anchor["img_alts"]:
        alt_clean = re.sub(r"\s+", " ", alt).strip()
        if len(alt_clean) >= 8:
            return alt_clean
    return text or title_attr


def _is_valid_title(title: str) -> bool:
    if len(title) < 6:
        return False
    if title in _NAV_NOISE_TITLES:
        return False
    if any(noise in title for noise in ("版权所有", "ICP备", "公网安备")):
        return False
    return True


def parse_html_news_list(html_text: str, base_url: str = "") -> list[dict[str, Any]]:
    """从公开静态 HTML 列表页解析资讯/公告条目并按 URL 去重。"""
    parser = _HTMLNewsListParser()
    parser.feed(html_text or "")

    records: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _add_record(anchor: dict[str, Any], context_text: str, comments: Sequence[str] = ()) -> None:
        url = _normalize_url(anchor["href"], base_url=base_url)
        if not url or url in seen_urls:
            return
        title = _anchor_title(anchor)
        if not _is_valid_title(title):
            return
        # 优先取注释里的精确发布时间（如 CPNN 的 <!--发布时间2026-12-25 19:07-->）
        publish_date: str | None = None
        published_at: str | None = None
        for comment in comments:
            publish_date, published_at = _parse_datetime_text(comment)
            if publish_date:
                break
        if not publish_date:
            publish_date, published_at = _parse_datetime_text(context_text)
        if not publish_date:
            publish_date, published_at = _extract_date_from_url(url)
        if not publish_date:
            return
        seen_urls.add(url)
        records.append({
            "title": title,
            "url": url,
            "publish_date": publish_date,
            "published_at": published_at or f"{publish_date} 00:00:00",
            "doc_number": extract_doc_number(title),
            "summary": None,
            "content": None,
        })

    for item in parser.container_items:
        context = " ".join(item["text_parts"])
        for anchor in item["anchors"]:
            _add_record(anchor, context, item["comments"])

    for anchor in parser.standalone_anchors:
        url = _normalize_url(anchor["href"], base_url=base_url)
        if not url:
            continue
        if _extract_date_from_url(url)[0] is not None:
            _add_record(anchor, "")

    return records


class _HTMLDetailParser(HTMLParser):
    """提取详情页正文段落，忽略导航、脚本、页眉页脚与侧边栏。"""

    _IGNORE_TAGS = frozenset({"script", "style", "noscript", "nav", "header", "footer", "aside"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignore_depth = 0
        self._in_p = False
        self._content_depth = 0
        self._parts: list[str] = []
        self.paragraphs: list[str] = []
        self.article: list[str] = []

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._parts)).strip()
        self._parts.clear()
        if not text or re.match(
            r"^(?:网站运营|服务热线|网站错误举报电话|责任编辑|网站管理员|广告直拨)\s*[:：]"
            r"|^(?:相关政策与解读|友情链接|友情连接|网站简介|违法和不良信息举报|互联网举报中心)",
            text,
        ):
            return
        if any(mark in text for mark in ("版权所有", "版权归", "未经授权，禁止下载", "ICP备", "ICP证", "公网安备")):
            return
        if self._content_depth:
            if not text.startswith(("来源：", "来源:")):
                self.article.append(text)
        elif len(text) >= 12 or re.match(r"^(?:第[一二三四五六七八九十百零〇千0-9]+[章节条]|[一二三四五六七八九十]+、|附件[:：])", text):
            self.paragraphs.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._IGNORE_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth:
            return
        if tag in ("p", "br", "div"):
            self._flush()
        if tag == "div":
            classes = (dict(attrs).get("class") or "").split()
            if self._content_depth or "content" in classes:
                self._content_depth += 1
        if tag == "p":
            self._in_p = True

    def handle_endtag(self, tag: str) -> None:
        if tag in self._IGNORE_TAGS:
            self._ignore_depth = max(0, self._ignore_depth - 1)
            return
        if self._ignore_depth:
            return
        if tag in ("p", "div"):
            self._flush()
            self._in_p = False
        if tag == "div" and self._content_depth:
            self._content_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignore_depth and (self._in_p or self._content_depth):
            self._parts.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def extract_html_article_detail(html_text: str) -> dict[str, str | None]:
    """从详情页静态 HTML 抽取正文、摘要、发文字号与精确发布时间。"""
    parser = _HTMLDetailParser()
    parser.feed(html_text or "")
    parser.close()
    meta_time: str | None = None
    content_paragraphs: list[str] = []
    for p in parser.article or parser.paragraphs:
        if meta_time is None and re.match(r"^(?:来源|发布时间|时间)\s*[:：]", p):
            _, dt_full = _parse_datetime_text(p)
            if dt_full:
                meta_time = dt_full
            if dt_full and len(p) <= 80:
                continue
        if not content_paragraphs or content_paragraphs[-1] != p:
            content_paragraphs.append(p)
    joined = "\n\n".join(content_paragraphs)
    content = joined[:MAX_CONTENT_CHARS] if joined else None
    summary = _truncate_text(" ".join(content_paragraphs), MAX_SUMMARY_CHARS)
    doc_number = extract_doc_number(content or "")
    if meta_time is None:
        for pat in (
            re.compile(r"发布时间[:：]?\s*([^<|\n]{8,30})"),
            re.compile(r'<meta[^>]+(?:pubdate|published_time)[^>]+content=["\']([^"\']+)["\']', re.I),
        ):
            m = pat.search(html_text or "")
            if m:
                _, dt_full = _parse_datetime_text(m.group(1))
                if dt_full:
                    meta_time = dt_full
                    break
    return {
        "content": content,
        "summary": summary,
        "doc_number": doc_number,
        "published_at": meta_time,
    }


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed_xml(xml_text: str, base_url: str = "") -> list[dict[str, Any]]:
    """使用标准库 ElementTree 解析 RSS 2.0 或 Atom XML。"""
    root = ET.fromstring((xml_text or "").lstrip("\ufeff").strip())
    records: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for elem in root.iter():
        tag = _xml_local_name(elem.tag)
        if tag not in ("item", "entry"):
            continue
        title = ""
        raw_link = ""
        raw_date = ""
        raw_summary = ""
        raw_content = ""
        for child in elem:
            ctag = _xml_local_name(child.tag)
            text = (child.text or "").strip()
            if ctag == "title" and text:
                title = _strip_tags(text)
            elif ctag == "link":
                href = child.attrib.get("href", "").strip()
                if href:
                    rel = child.attrib.get("rel", "alternate").lower()
                    if rel in ("", "alternate") or not raw_link:
                        raw_link = href
                elif text and not raw_link:
                    raw_link = text
            elif ctag in ("pubdate", "published", "updated", "date") and text and not raw_date:
                raw_date = text
            elif ctag in ("description", "summary") and text and not raw_summary:
                raw_summary = _strip_tags(text)
            elif ctag in ("encoded", "content") and text and not raw_content:
                raw_content = _strip_tags(text)
        url = _normalize_url(raw_link, base_url=base_url)
        if not url or url in seen_urls or not title:
            continue
        pub_date, pub_at = _parse_datetime_text(raw_date)
        if not pub_date:
            pub_date, pub_at = _extract_date_from_url(url)
        if not pub_date:
            continue
        seen_urls.add(url)
        summary = _truncate_text(raw_summary or raw_content, MAX_SUMMARY_CHARS)
        content = raw_content[:MAX_CONTENT_CHARS] if raw_content else None
        records.append({
            "title": title,
            "url": url,
            "publish_date": pub_date,
            "published_at": pub_at or f"{pub_date} 00:00:00",
            "doc_number": extract_doc_number(f"{title} {summary or ''} {content or ''}"),
            "summary": summary,
            "content": content,
        })
    return records


def parse_news_json(payload: Any, base_url: str = "") -> list[dict[str, Any]]:
    """解析 JSON 数组或包含 data/items/records/rows/articles/list 的对象。"""
    if isinstance(payload, str):
        payload = json.loads(payload)
    if isinstance(payload, dict):
        items: Any = None
        for key in ("data", "items", "records", "rows", "articles", "list"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
        if items is None:
            items = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        raise TypeError(f"不支持的资讯 JSON 结构：{type(payload).__name__}")

    def _pick(obj: Mapping[str, Any], key: str) -> Any:
        for alias in _JSON_ALIAS_MAP[key]:
            if alias in obj and obj[alias] is not None:
                return obj[alias]
        return None

    records: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        title = _strip_tags(str(_pick(item, "title") or ""))
        url = _normalize_url(str(_pick(item, "url") or ""), base_url=base_url)
        if not title or not url or url in seen_urls:
            continue
        raw_dt = _pick(item, "published_at") or _pick(item, "publish_date")
        pub_date, pub_at = _parse_datetime_text(str(raw_dt) if raw_dt is not None else "")
        if not pub_date:
            pub_date, pub_at = _extract_date_from_url(url)
        if not pub_date:
            continue
        raw_summary = _pick(item, "summary")
        raw_content = _pick(item, "content")
        summary = _truncate_text(_strip_tags(str(raw_summary)), MAX_SUMMARY_CHARS) if raw_summary is not None else None
        content = str(raw_content).strip()[:MAX_CONTENT_CHARS] if raw_content is not None and str(raw_content).strip() else None
        raw_doc = _pick(item, "doc_number")
        doc_number = (
            str(raw_doc).strip()
            if raw_doc is not None and str(raw_doc).strip()
            else extract_doc_number(f"{title} {summary or ''} {content or ''}")
        )
        seen_urls.add(url)
        records.append({
            "title": title,
            "url": url,
            "publish_date": pub_date,
            "published_at": pub_at or f"{pub_date} 00:00:00",
            "doc_number": doc_number or None,
            "summary": summary or _truncate_text(content, MAX_SUMMARY_CHARS),
            "content": content,
            "province": str(_pick(item, "province")).strip() if _pick(item, "province") else None,
            "category": str(_pick(item, "category")).strip().lower() if _pick(item, "category") else None,
            "source_id": str(_pick(item, "source_id")).strip() if _pick(item, "source_id") else None,
        })
    return records


def _decode_response_text(resp: httpx.Response) -> str:
    content = resp.content
    ct = resp.headers.get("content-type", "")
    m = re.search(r"charset=([A-Za-z0-9_\-]+)", ct, flags=re.I)
    if m:
        try:
            return content.decode(m.group(1), errors="replace")
        except LookupError:
            pass
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("gb18030", errors="replace")


def _build_news_id(source_id: str, url: str) -> str:
    return hashlib.sha256(f"{source_id}|{url}".encode("utf-8")).hexdigest()[:16]


def _build_content_hash(
    title: str,
    published_at: str,
    doc_number: str | None,
    summary: str | None,
    content: str | None,
) -> str:
    raw = f"{title}|{published_at}|{doc_number or ''}|{summary or ''}|{content or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PowerNewsCrawlerAdapter(BasePowerDataAdapter):
    """公开电力市场资讯与政策公告适配器（写入 market_news 表）。"""

    source_id = "power_news"
    target_table = "market_news"
    allow_national_scope = True

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        source_id: str | None = None,
        preset: str | None = None,
        url: str | None = None,
        raw_file_path: Path | str | None = None,
        source_format: str = "auto",
        default_category: str = "industry",
        fetcher: Callable[[str], Any] | None = None,
        http_client: httpx.Client | None = None,
        province_filter: str = "ALL",
        include_national: bool = False,
        category_filter: str | None = None,
        keywords: Sequence[str] | None = None,
        fetch_detail: bool = False,
        max_detail_items: int = 10,
        request_interval_sec: float = 0.0,
        timeout: float = 20.0,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._preset: NewsSourcePreset | None = None
        if preset is not None:
            if preset not in NEWS_SOURCE_PRESETS:
                known = ", ".join(sorted(NEWS_SOURCE_PRESETS))
                raise ValueError(f"未知资讯预设 {preset!r}；可选：{known}")
            self._preset = NEWS_SOURCE_PRESETS[preset]

        resolved_source = source_id or (self._preset.preset_id if self._preset else self.source_id)
        super().__init__(store=store, source_id=resolved_source)
        self.url = url or (self._preset.url if self._preset else None)
        self.raw_file_path = Path(raw_file_path) if raw_file_path is not None else None
        self.source_format = (
            self._preset.format if source_format == "auto" and self._preset else source_format
        )
        self.default_category = (
            self._preset.default_category if self._preset and default_category == "industry" else default_category
        )
        self.fetcher = fetcher
        self.http_client = http_client
        self.province_filter = normalize_news_scope(province_filter)
        self.include_national = bool(include_national)
        if category_filter is not None:
            cat = category_filter.strip().lower()
            if cat not in NEWS_CATEGORIES:
                raise ValueError(f"非法资讯类别：{category_filter!r}；可选：{NEWS_CATEGORIES}")
            self.category_filter: str | None = cat
        else:
            self.category_filter = None
        self.keywords = tuple(k.strip().lower() for k in (keywords or ()) if k and k.strip())
        self.fetch_detail = bool(fetch_detail)
        self.max_detail_items = max(0, int(max_detail_items))
        self.request_interval_sec = max(0.0, float(request_interval_sec))
        self.timeout = float(timeout)
        self.user_agent = user_agent
        self._fetch_warnings: list[str] = []
        self.last_df: pd.DataFrame | None = None

    def _http_get_text(self, url: str, *, client: httpx.Client | None = None) -> tuple[int, str, str]:
        headers = {"User-Agent": self.user_agent}
        if client is not None:
            resp = client.get(url, headers=headers)
            return resp.status_code, _decode_response_text(resp), str(resp.url)
        if self.http_client is not None:
            resp = self.http_client.get(url, headers=headers)
            return resp.status_code, _decode_response_text(resp), str(resp.url)
        with httpx.Client(timeout=self.timeout, follow_redirects=True, headers=headers) as owned:
            resp = owned.get(url)
            return resp.status_code, _decode_response_text(resp), str(resp.url)

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        self._fetch_warnings = []
        self.last_df = None
        scope = normalize_news_scope(province)
        start_dt, end_dt = validate_date_range(start_date, end_date)
        base_url = str(kwargs.get("url") or self.url or "")

        if "raw_payload" in kwargs and kwargs["raw_payload"] is not None:
            raw: Any = kwargs["raw_payload"]
            fmt = kwargs.get("source_format", "json")
        elif "raw_text" in kwargs and kwargs["raw_text"] is not None:
            raw = kwargs["raw_text"]
            fmt = kwargs.get("source_format", self.source_format)
        elif kwargs.get("raw_file_path") is not None or self.raw_file_path is not None:
            path = Path(kwargs.get("raw_file_path") or self.raw_file_path)  # type: ignore[arg-type]
            if not path.is_file():
                raise FileNotFoundError(f"资讯文件不存在：{path}")
            raw_bytes = path.read_bytes()
            try:
                raw = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                raw = raw_bytes.decode("gb18030", errors="replace")
            suffix = path.suffix.lower()
            fmt = (
                "json" if suffix == ".json"
                else "xml" if suffix in (".xml", ".rss", ".atom")
                else "html" if suffix in (".htm", ".html")
                else self.source_format
            )
            if not base_url:
                base_url = "https://local.powerkit.invalid/"
        elif self.fetcher is not None:
            if not base_url:
                base_url = "https://public.powerkit.invalid/"
            raw = self.fetcher(base_url)
            if isinstance(raw, str):
                challenge = detect_antibot_challenge(200, raw)
                if challenge:
                    raise AntiBotChallengeError(f"列表页触发反爬限制（{base_url}）：{challenge}")
            fmt = kwargs.get("source_format", self.source_format)
        else:
            if not base_url:
                raise ValueError("必须提供 preset、url、raw_file_path、raw_text/raw_payload 或 fetcher")
            status, text, final_url = self._http_get_text(base_url)
            challenge = detect_antibot_challenge(status, text)
            if challenge:
                raise AntiBotChallengeError(f"列表页触发反爬限制（{final_url}）：{challenge}")
            if status >= 400:
                raise httpx.HTTPStatusError(
                    f"列表页返回异常状态 HTTP {status}",
                    request=httpx.Request("GET", final_url),
                    response=httpx.Response(status, text=text),
                )
            raw = text
            base_url = final_url
            fmt = kwargs.get("source_format", self.source_format)

        return {
            "raw": raw,
            "base_url": base_url,
            "format": fmt,
            "province_scope": scope,
            "start_date": start_dt.isoformat(),
            "end_date": end_dt.isoformat(),
        }

    def _detect_format(self, raw: Any, fmt: str) -> str:
        if fmt != "auto":
            return fmt
        if isinstance(raw, (list, dict)):
            return "json"
        if isinstance(raw, str):
            stripped = raw.lstrip("\ufeff").strip()
            if stripped.startswith(("{", "[")):
                return "json"
            if stripped.startswith("<?xml") or "<rss" in stripped[:300].lower() or "<feed" in stripped[:300].lower():
                return "xml"
        return "html"

    def _match_province(self, item_province: str, scope: str) -> bool:
        if scope == "ALL":
            return True
        if scope == "NATIONAL":
            return item_province == "NATIONAL"
        if item_province == scope:
            return True
        return self.include_national and item_province == "NATIONAL"

    def _match_keywords(self, rec: dict[str, Any]) -> bool:
        if not self.keywords:
            return True
        haystack = " ".join(
            str(rec.get(k) or "") for k in ("title", "doc_number", "summary", "content")
        ).lower()
        return any(kw in haystack for kw in self.keywords)

    def _fetch_detail_into(self, records: list[dict[str, Any]]) -> None:
        if not self.fetch_detail or not records or self.max_detail_items <= 0:
            return
        # 若内置预设明确不支持静态正文抓取，则直接跳过并记录警告（不绕过）
        if self._preset is not None and not self._preset.supports_detail and self.url == self._preset.url:
            self._fetch_warnings.append(
                f"预设 {self._preset.preset_id} 暂不支持静态正文抓取，已保留列表元数据"
            )
            return
        for idx, rec in enumerate(records[: self.max_detail_items]):
            if rec.get("content"):
                continue
            detail_url = rec["url"]
            if self.request_interval_sec > 0 and idx > 0:
                time.sleep(self.request_interval_sec)
            try:
                if self.fetcher is not None:
                    detail_raw = self.fetcher(detail_url)
                    status = 200
                    text = detail_raw if isinstance(detail_raw, str) else json.dumps(detail_raw, ensure_ascii=False)
                else:
                    status, text, _ = self._http_get_text(detail_url)
                challenge = detect_antibot_challenge(status, text)
                if challenge:
                    self._fetch_warnings.append(f"详情页跳过（{detail_url}）：{challenge}")
                    continue
                if status >= 400:
                    self._fetch_warnings.append(f"详情页跳过（{detail_url}）：HTTP {status}")
                    continue
                detail = extract_html_article_detail(text)
                if not detail["content"]:
                    self._fetch_warnings.append(f"详情页未提取到正文（{detail_url}）")
                    continue
                rec["content"] = detail["content"]
                if detail["summary"] and not rec.get("summary"):
                    rec["summary"] = detail["summary"]
                if detail["doc_number"] and not rec.get("doc_number"):
                    rec["doc_number"] = detail["doc_number"]
                if detail["published_at"] and rec["published_at"].endswith("00:00:00"):
                    rec["published_at"] = detail["published_at"]
            except Exception as exc:
                self._fetch_warnings.append(f"详情页跳过（{detail_url}）：{type(exc).__name__}: {exc}")

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, dict) and "raw" in raw_data:
            raw = raw_data["raw"]
            base_url = str(raw_data.get("base_url") or "")
            fmt = self._detect_format(raw, str(raw_data.get("format") or "auto"))
            scope = normalize_news_scope(str(raw_data.get("province_scope") or self.province_filter))
            start_date = raw_data.get("start_date")
            end_date = raw_data.get("end_date")
        else:
            raw = raw_data
            base_url = self.url or ""
            fmt = self._detect_format(raw, self.source_format)
            scope = self.province_filter
            start_date = None
            end_date = None

        if fmt == "json":
            items = parse_news_json(raw, base_url=base_url)
        elif fmt in ("xml", "rss", "atom"):
            items = parse_feed_xml(str(raw), base_url=base_url)
        else:
            items = parse_html_news_list(str(raw), base_url=base_url)

        filtered: list[dict[str, Any]] = []
        for item in items:
            if start_date and item["publish_date"] < start_date:
                continue
            if end_date and item["publish_date"] > end_date:
                continue
            raw_prov = item.get("province")
            province = (
                normalize_news_scope(raw_prov)
                if raw_prov
                else infer_news_province(item["title"], f"{item.get('summary') or ''} {item.get('content') or ''}")
            )
            if province == "ALL":
                province = "NATIONAL"
            if not self._match_province(province, scope):
                continue
            raw_cat = item.get("category")
            category = (
                raw_cat
                if raw_cat in NEWS_CATEGORIES
                else classify_news_category(
                    item["title"],
                    f"{item.get('summary') or ''} {item.get('content') or ''}",
                    doc_number=item.get("doc_number"),
                    default_category=self.default_category,
                )
            )
            if self.category_filter and category != self.category_filter:
                continue
            enriched = {
                **item,
                "province": province,
                "category": category,
                "source_id": item.get("source_id") or self.source_id,
            }
            if not self._match_keywords(enriched):
                continue
            filtered.append(enriched)

        self._fetch_detail_into(filtered)

        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rows: list[dict[str, Any]] = []
        for rec in filtered:
            # 详情页抓取后再补充一次省份/分类/文号识别
            text_blob = f"{rec.get('summary') or ''} {rec.get('content') or ''}"
            if rec["province"] == "NATIONAL" and text_blob.strip():
                rec["province"] = infer_news_province(rec["title"], text_blob)
            if rec.get("content") and not rec.get("summary"):
                rec["summary"] = _truncate_text(rec["content"], MAX_SUMMARY_CHARS)
            if not rec.get("doc_number"):
                rec["doc_number"] = extract_doc_number(f"{rec['title']} {text_blob}")
            src = str(rec["source_id"])
            url = str(rec["url"])
            rows.append({
                "news_id": _build_news_id(src, url),
                "province": rec["province"],
                "publish_date": rec["publish_date"],
                "published_at": rec["published_at"],
                "category": rec["category"],
                "title": rec["title"],
                "url": url,
                "source_id": src,
                "doc_number": rec.get("doc_number"),
                "summary": rec.get("summary"),
                "content": rec.get("content"),
                "content_hash": _build_content_hash(
                    rec["title"],
                    rec["published_at"],
                    rec.get("doc_number"),
                    rec.get("summary"),
                    rec.get("content"),
                ),
                "fetched_at": fetched_at,
            })

        if not rows:
            return pd.DataFrame(columns=list(NEWS_COLUMNS))
        return pd.DataFrame(rows, columns=list(NEWS_COLUMNS)).sort_values(
            ["publish_date", "published_at", "news_id"], ascending=[False, False, True]
        ).reset_index(drop=True)

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        notes, has_hard_error = check_table_structure("market_news", df)
        if has_hard_error:
            return False, [*notes, *self._fetch_warnings], True

        bad_cat = ~df["category"].isin(NEWS_CATEGORIES)
        if bool(bad_cat.any()):
            return False, [f"category 存在 {int(bad_cat.sum())} 条非法值"], True

        bad_url = ~df["url"].astype(str).str.match(r"^https?://")
        if bool(bad_url.any()):
            return False, [f"url 存在 {int(bad_url.sum())} 条非 http/https 链接"], True

        bad_date = ~df["publish_date"].astype(str).str.fullmatch(DATE_RE.pattern)
        if bool(bad_date.any()):
            return False, [f"publish_date 存在 {int(bad_date.sum())} 条非法格式"], True

        self.last_df = df.copy()
        warnings = list(dict.fromkeys(self._fetch_warnings))
        return len(warnings) == 0, warnings, False

    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        is_valid, notes, _ = self._audit(df)
        return is_valid, notes


def sync_news_to_notices(
    news: pd.DataFrame | Sequence[Mapping[str, Any]],
    teaching_storage: PowerStorage,
    *,
    categories: Sequence[str] = ("notice", "policy"),
) -> dict[str, Any]:
    """将已抓取的政策/公告记录桥接导入教学库 notices 表（复用 import_notice 去重与修订链）。"""
    allowed = {c.strip().lower() for c in categories}
    records = news.to_dict(orient="records") if isinstance(news, pd.DataFrame) else list(news)

    candidates = [
        rec for rec in records
        if str(rec.get("category") or "").strip().lower() in allowed
    ]
    def text(rec, field):
        value = rec.get(field)
        return "" if pd.isna(value) else str(value).strip()

    # 优先同步有正文的来源，避免同批的多个栏目重复生成公告。
    candidates.sort(key=lambda r: (-len(text(r, "content")), not text(r, "doc_number"), text(r, "news_id")))
    links, copies = set(), set()
    unique = []
    for rec in candidates:
        link = article_url(text(rec, "url"))
        copy = article_copy(text(rec, "publish_date"), text(rec, "title"), text(rec, "content"))
        if link and link in links:
            continue
        links.add(link)
        if copy and copy in copies:
            continue
        copies.add(copy)
        unique.append(rec)
    candidates = unique
    imported = 0
    reused = 0
    notice_ids: list[str] = []

    if candidates:
        from powerkit.notices import import_notice

        with TemporaryDirectory(prefix="powerkit-news-sync-") as tmp:
            tmp_dir = Path(tmp)
            for idx, rec in enumerate(candidates):
                market = str(rec.get("province") or "NATIONAL").strip() or "NATIONAL"
                news_id = str(rec.get("news_id") or idx)
                doc_number = text(rec, "doc_number") or f"NEWS-{news_id}"
                summary = rec.get("summary")
                content = rec.get("content")
                if pd.isna(summary):
                    summary = None
                if pd.isna(content):
                    content = None
                payload = {
                    "source": str(rec.get("source_id") or "power_news"),
                    "market": market,
                    "doc_number": doc_number,
                    "title": str(rec.get("title") or "").strip(),
                    "published_at": str(rec.get("published_at") or rec.get("publish_date") or "").strip(),
                    "source_url": str(rec.get("url") or "").strip() or None,
                    "summary": str(summary).strip() if summary is not None and str(summary).strip() else None,
                    "content": str(content).strip() if content is not None and str(content).strip() else str(rec.get("title") or "").strip(),
                }
                path = tmp_dir / f"notice_{idx}.json"
                path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                saved = import_notice(teaching_storage, path)
                notice_ids.append(saved["id"])
                if saved.get("reused"):
                    reused += 1
                else:
                    imported += 1

    return {
        "total_candidates": len(candidates),
        "imported": imported,
        "reused": reused,
        "notice_ids": notice_ids,
    }


__all__ = [
    "AntiBotChallengeError",
    "NewsSourcePreset",
    "NEWS_SOURCE_PRESETS",
    "list_news_presets",
    "detect_antibot_challenge",
    "extract_doc_number",
    "infer_news_province",
    "classify_news_category",
    "parse_html_news_list",
    "extract_html_article_detail",
    "parse_feed_xml",
    "parse_news_json",
    "PowerNewsCrawlerAdapter",
    "sync_news_to_notices",
]
