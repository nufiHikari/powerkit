"""官方文件历史版本、本地交易中心导入文件与政策资讯的只读联合检索。"""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date
from difflib import unified_diff
from itertools import islice
import json
import re
import sqlite3

from powerkit.datasource.news_identity import article_url
from powerkit.datasource.profiles import PROVINCE_PROFILES, normalize_news_scope

from .provincial import EXCHANGES, detect_exchange, regions


def compact(text: str | None) -> str:
    return re.sub(r"[\s〔〕()（）【】\[\]]+", "", text or "").lower()


def _identity(item: dict) -> str:
    if item.get("url"):
        return article_url(item["url"])
    return f"exchange:{item.get('exchange_id', '')}:{compact(item.get('title', ''))}"


def records(home, key: str | None = None):
    sources = [
        ("policy.sqlite3", "gov", "SELECT * FROM documents", "id", "documents"),
        (
            "policy.sqlite3",
            "exchange",
            "SELECT * FROM exchange_documents",
            "id",
            "exchange_documents",
        ),
        (
            "market_data.sqlite3",
            "news",
            """SELECT news_id AS id,url,title,publish_date AS published,
               province,source_id AS source,doc_number AS number,content AS body,summary,
               fetched_at AS fetched FROM market_news WHERE category IN ('notice','policy')""",
            "news_id",
            "market_news",
        ),
    ]
    seen: set[str] = set()
    for filename, kind, sql, field, table in sources:
        path = home / filename
        if not path.is_file() or (key and not key.startswith(kind + "-")):
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                continue
            if key:
                sql += (" AND " if kind == "news" else " WHERE ") + field + "=?"
            if kind == "news":
                sql += " ORDER BY length(content) DESC,news_id"
            else:
                sql += " ORDER BY rowid DESC"
            for row in db.execute(sql, (key.split("-", 1)[1],) if key else ()):
                item = dict(row)
                ex_id = item.get("exchange_id") or detect_exchange(
                    (item.get("title") or "") + " " + (item.get("source") or "")
                )
                item["exchange_id"] = ex_id
                item["exchange_name"] = EXCHANGES[ex_id]["name"] if ex_id in EXCHANGES else None
                item["portal_url"] = EXCHANGES[ex_id]["portal_url"] if ex_id in EXCHANGES else ""
                ident = _identity(item)
                if kind == "news" and ident in seen:
                    continue
                item["historical"] = ident in seen
                seen.add(ident)
                item["id"] = kind + "-" + item["id"]
                item["kind"] = kind
                item["attachments"] = json.loads(item.get("attachments", "[]"))
                item["body"] = item["body"] or ""
                yield item


def interpret(q: str, province: str, start: str, end: str):
    # 只解析明确的年份、地区、交易中心名称及常见问法，未识别的词保留为检索条件。
    year = re.search(r"(20\d\d)年(以来|至今)?", q)
    if year:
        start = start or year[1] + "-01-01"
        if not year[2]:
            end = end or year[1] + "-12-31"
        q = q.replace(year[0], "")
    if "电力交易中心" in q:
        ex_id = detect_exchange(q)
        if ex_id:
            ex = EXCHANGES[ex_id]
            if ex["province"] != "NATIONAL":
                if province == "ALL":
                    province = ex["province"]
                q = q.replace(ex["name"], "")
    for code, profile in PROVINCE_PROFILES.items():
        if profile.name in q and province == "ALL":
            province = code
            q = re.sub(profile.name + "[省市]?", "", q)
            break
    q = re.sub(r"帮我|请问|查询|查找|最新的?|有哪些|所有|相关政策|相关文件|政策|[？?，]", " ", q)
    terms = [compact(t) for t in q.split() if t != "的"]
    return terms, province, start, end


def _matches_province(item: dict, province: str) -> bool:
    if province == "ALL":
        return True
    if province == "NATIONAL":
        return item["province"] == "NATIONAL"
    if item["province"] == province:
        return True
    return item["province"] == "NATIONAL" and province in regions(item["title"])


def search(
    home,
    q: str = "",
    province: str = "ALL",
    start: str = "",
    end: str = "",
    kind: str = "",
    exchange: str = "",
    offset: int = 0,
    limit: int = 20,
    history: bool = False,
):
    if len(q) > 160 or not 1 <= limit <= 100 or offset < 0 or kind not in ("", "gov", "exchange", "news"):
        raise ValueError("查询参数超出范围")
    exchange_id = (exchange or "").strip()
    if exchange_id and exchange_id not in EXCHANGES:
        raise ValueError("未知电力交易中心编码")
    terms, province, start, end = interpret(q.strip(), normalize_news_scope(province), start, end)
    for day in (start, end):
        if day:
            date.fromisoformat(day)
    if start and end and start > end:
        raise ValueError("起始日期不能晚于结束日期")
    matches = []
    for item in records(home):
        if kind and item["kind"] != kind or item["historical"] and not history:
            continue
        if exchange_id and item.get("exchange_id") != exchange_id:
            continue
        if not _matches_province(item, province):
            continue
        day = item["published"]
        if start and day < start or end and day > end:
            continue
        body = item.pop("body")
        summary = item.pop("summary", None) or ""
        head = compact(item["title"] + (item["number"] or ""))
        text = body or summary
        if terms:
            haystack = head + compact(text) + compact(summary)
            if not all(t in haystack for t in terms):
                continue
        hit = next((t for t in terms if t not in head), None)
        snippet = text[:160]
        if hit:
            for m in re.finditer(r"[^\n]+", text):
                if hit in compact(m[0]):
                    pos = max(m[0].lower().find(hit) - 38, 0)
                    page = text.rfind("〔附件第", 0, m.start())
                    prefix = text[page : page + 16].split("〕")[0] + "〕 " if page >= 0 else ""
                    snippet = prefix + m[0][pos : pos + 160]
                    break
        item.update(snippet=snippet, has_body=bool(body))
        matches.append(item)
    matches.sort(key=lambda r: (r["published"], r["fetched"]), reverse=True)
    return dict(
        total=len(matches),
        items=matches[offset : offset + limit],
        years=dict(sorted(Counter(x["published"][:4] for x in matches).items())),
        province=province,
        start=start,
        end=end,
        terms=terms,
    )


def detail(home, key: str):
    doc = next(records(home, key), None)
    if not doc:
        raise LookupError("未找到文件")
    doc_ident = _identity(doc)
    text = doc["body"]
    doc["clues"] = list(
        dict.fromkeys(
            re.findall(r"[^。；\n]{0,58}(?:废止|失效|施行|有效期|修订|征求意见)[^。；\n]{0,70}", text)
        )
    )[:10]
    names = set(re.findall("《([^》]{4,80})》", doc["title"] + text))
    related = []
    for other in records(home):
        if other["id"] == key:
            doc["historical"] = other["historical"]
            continue
        same = _identity(other) == doc_ident
        if same or any(name in other["title"] for name in names):
            related.append(
                dict(
                    id=other["id"],
                    title=other["title"],
                    published=other["published"],
                    fetched=other["fetched"],
                    same_url=same,
                )
            )
    doc["related"] = sorted(related, key=lambda x: (x["same_url"], x["published"]), reverse=True)[:15]
    return doc


def compare(home, left: str, right: str):
    if left == right:
        raise ValueError("请选择两份不同的文件")
    a, b = [next(records(home, key), None) for key in (left, right)]
    if not a or not b:
        raise LookupError("未找到文件")
    if not a["body"] or not b["body"]:
        raise ValueError("两份文件都需要正文才能比较")

    def lines(doc):
        # 限制极大附件的差异计算成本。
        return doc["body"][:120000].splitlines()[:3000]

    old, new = lines(a), lines(b)
    changes = unified_diff(old, new, a["title"], b["title"], n=1, lineterm="")
    diff = list(islice(changes, 501))
    return dict(
        lines=diff[:500],
        truncated=len(diff) > 500
        or any(len(d["body"]) > 120000 or len(d["body"].splitlines()) > 3000 for d in (a, b)),
    )
