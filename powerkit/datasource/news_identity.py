"""资讯展示与公告同步使用相同的保守去重规则。"""

from hashlib import sha256
from urllib.parse import unquote_plus, urlsplit, urlunsplit


def article_url(url: str) -> str:
    """保留文章 ID 等业务参数，原始链接仍用于抓取和溯源。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = "&".join(
        pair for pair in parts.query.split("&")
        if not unquote_plus(pair.partition("=")[0]).lower().startswith("utm_")
    )
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, query, ""))


def article_copy(date: str, title: str, content: str | None) -> str | None:
    """跨站转载须同日、同标题且正文一致，短模板和无正文记录仅按链接判断。"""
    if not isinstance(content, str) or len(content) < 80:
        return None
    body = "".join(content.split())
    if len(body) < 80:
        return None
    key = "\0".join((date, "".join(title.split()), body))
    return sha256(key.encode()).hexdigest()
