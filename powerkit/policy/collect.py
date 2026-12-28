"""从官方固定栏目读取公开文件，并支持本地导入电力交易中心导出文件。"""

from __future__ import annotations

from contextlib import closing
from datetime import date
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from tempfile import NamedTemporaryFile
import time
from typing import Any
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET
import zipfile

from bs4 import BeautifulSoup
import httpx

from powerkit.datasource.adapters.news_crawler import (
    detect_antibot_challenge,
    extract_doc_number,
    infer_news_province,
)
from powerkit.datasource.profiles import normalize_news_scope

from .provincial import (
    EXCHANGES,
    LISTS,
    REGULATORS,
    listing_candidate,
    market_policy,
    regions,
    resolve_sources,
)

SOURCES = {
    "ndrc": "https://www.ndrc.gov.cn/xxgk/zcfb/tz/",
    "jsb": "https://jsb.nea.gov.cn/xxgk/zcfg/",
}
HOSTS = {
    **REGULATORS,
    "www.ndrc.gov.cn": "国家发展改革委",
    "jsb.nea.gov.cn": "江苏能源监管办",
    "www.nea.gov.cn": "国家能源局",
}
POWER = re.compile(
    "电力|电价|电能|绿电|电网|储能|发电|输电|配电|售电|用电|电厂|新能源|光伏|绿证|风电|电站|电力市场|电气|电源"
)
SCHEMA = """CREATE TABLE IF NOT EXISTS documents(
 id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT, published TEXT, province TEXT,
 source TEXT, number TEXT, body TEXT, attachments TEXT, fetched TEXT DEFAULT CURRENT_TIMESTAMP);
 CREATE INDEX IF NOT EXISTS policy_url ON documents(url);"""
EXCHANGE_SCHEMA = """CREATE TABLE IF NOT EXISTS exchange_documents(
 id TEXT PRIMARY KEY, exchange_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL,
 published TEXT NOT NULL, province TEXT NOT NULL, source TEXT NOT NULL, number TEXT,
 body TEXT NOT NULL, attachments TEXT NOT NULL DEFAULT '[]',
 fetched TEXT DEFAULT CURRENT_TIMESTAMP);
 CREATE INDEX IF NOT EXISTS exchange_policy_url ON exchange_documents(url);"""

_DATE_TEXT_RE = re.compile(r"(20\d{2})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})日?")
_MAX_DOCX_UNCOMPRESSED = 16 * 1024 * 1024
_MAX_CLI_FILE_BYTES = 16 * 1024 * 1024
_MAX_WEB_FILE_BYTES = 8 * 1024 * 1024
_MAX_JSON_BATCH = 100
_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def official(base: str, href: str) -> str | None:
    url = urljoin(base, href).split("#")[0]
    parts = urlsplit(url)
    if parts.scheme in ("https", "http") and parts.netloc in HOSTS:
        return parts._replace(scheme="https").geturl()
    return None


def _meta_content(soup: BeautifulSoup, *names: str) -> str:
    """兼容 TRS CMS 中含 NBSP（\\xa0content）的 meta 属性名。"""
    targets = {n.lower() for n in names}
    for tag in soup.find_all("meta"):
        attrs = {k.strip().lower(): v for k, v in tag.attrs.items()}
        name = attrs.get("name")
        if isinstance(name, str) and name.strip().lower() in targets:
            val = attrs.get("content")
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def download(client: httpx.Client, url: str, pdf: bool = False) -> bytes | str:
    if not official("", url) or not url.startswith("https://"):
        raise ValueError("非白名单链接")
    with client.stream("GET", url, follow_redirects=False) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > (16 if pdf else 4) * 1024**2:
                raise ValueError("文件过大")
    if pdf:
        if not data.startswith(b"%PDF-"):
            raise ValueError("不是 PDF")
        return bytes(data)
    text = data.decode("utf-8", errors="replace")
    if detect_antibot_challenge(200, text):
        raise PermissionError("访问受限")
    return text


def listing(html: str, base: str):
    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    is_ndrc = base == SOURCES["ndrc"]
    for a in soup.select("li a[href]"):
        url = official(base, a["href"])
        if not url or url in seen or not re.search(r"/(?:20\d{4,6}/|t20\d{6}_|20\d\d-)", url):
            continue
        if "ndrc.gov.cn" in base and not url.startswith(base):
            continue
        title = a.get("title") or a.get_text(" ", strip=True)
        title = re.sub(r"\s*20\d\d[-/]\d\d[-/]\d\d$", "", title)
        if not (POWER.search(title) if is_ndrc else listing_candidate(title)):
            continue
        match = re.search(r"20\d{2}[-/]\d{2}[-/]\d{2}", a.parent.get_text(" ", strip=True))
        if not match:
            continue
        seen.add(url)
        yield url, title, match.group().replace("/", "-")


def pdf_text(data: bytes) -> str:
    result = subprocess.run(
        ["pdftotext", "-f", "1", "-l", "300", "-enc", "UTF-8", "-", "-"],
        input=data,
        capture_output=True,
        timeout=20,
        check=True,
    )
    pages = result.stdout.decode("utf-8").split("\f")
    return "\n".join(
        f"〔附件第{i}页〕\n{page.strip()}" for i, page in enumerate(pages, 1) if page.strip()
    )[:500000]


def _recover_heading(soup: BeautifulSoup, title: str) -> str:
    meta_title = _meta_content(soup, "articletitle")
    if meta_title and (".." in title or "…" in title or len(meta_title) > len(title)):
        title = meta_title
    if ".." in title or "…" in title:
        for sel in ("h1", ".wrapper_detail_title", ".article-title"):
            el = soup.select_one(sel)
            if el:
                cand = el.get_text(" ", strip=True)
                if cand and ".." not in cand and "…" not in cand:
                    title = cand
                    break
    if (".." in title or "…" in title) and soup.title:
        cand = re.sub(r"_[^_]*$", "", soup.title.get_text(" ", strip=True)).strip()
        if cand and len(cand) > len(title.rstrip(".…")):
            title = cand
    return title.strip()


def parse_document(
    client: httpx.Client,
    url: str,
    title: str,
    published: str,
    *,
    require_market: bool = False,
):
    direct_pdf = urlsplit(url).path.lower().endswith(".pdf")
    if direct_pdf:
        soup = BeautifulSoup("<a></a>", "html.parser")
        soup.a["href"] = url
        soup.a.string = title
    else:
        soup = BeautifulSoup(download(client, url), "html.parser")
        title = _recover_heading(soup, title)
    if require_market and not market_policy(title):
        return None
    meta_pub = _meta_content(soup, "pubdate", "publishdate")
    if meta_pub and re.match(r"20\d\d-\d\d-\d\d", meta_pub):
        published = meta_pub[:10]
    date.fromisoformat(published)
    node = soup.select_one(
        ".wrapper_detail_text, .TRS_Editor, #detailContent, .TRS_UEDITOR, "
        ".article_con, .detail, #detail, .article-content, .zwgk_content"
    )
    body = node.get_text("\n", strip=True) if node else ""
    attachments: dict[str, dict[str, str]] = {}
    for a in soup.select("a[href]"):
        link = official(url, a["href"])
        if not link or not urlsplit(link).path.lower().endswith(".pdf") or link in attachments:
            continue
        if len(attachments) >= 5:
            break
        label = a.get_text(strip=True) or "PDF 附件"
        try:
            text = pdf_text(download(client, link, pdf=True))
            state = "已提取" if text else "无文本层"
            if text:
                body += f"\n\n附件  {label}\n{text}"
        except (OSError, ValueError, subprocess.SubprocessError, httpx.HTTPError):
            state = "提取失败"
        attachments[link] = dict(url=link, label=label, state=state)
    if direct_pdf and attachments[url]["state"] == "提取失败":
        raise ValueError("PDF 下载或提取失败")
    if not body.strip() and not attachments:
        raise ValueError("未找到正文")
    source = HOSTS[urlsplit(url).hostname]
    codes = regions(title)
    scope = codes[0] if len(codes) == 1 else ("NATIONAL" if len(codes) > 1 else infer_news_province(title))
    number = extract_doc_number(title) or extract_doc_number(body[:600])
    key = hashlib.sha256(json.dumps([url, title, published, body]).encode()).hexdigest()
    return (
        key,
        url,
        title,
        published,
        scope,
        source,
        number,
        body.strip(),
        json.dumps(list(attachments.values()), ensure_ascii=False),
    )


def _decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def _extract_docx_text(raw: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        total_size = sum(info.file_size for info in zf.infolist())
        if total_size > _MAX_DOCX_UNCOMPRESSED:
            raise ValueError("DOCX 解压后体积过大")
        if "word/document.xml" not in zf.namelist():
            raise ValueError("无效的 DOCX 文件（缺少正文 XML）")
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    lines: list[str] = []
    for elem in root.iter():
        if elem.tag == f"{_WORD_NS}p":
            text = "".join(node.text or "" for node in elem.iter(f"{_WORD_NS}t")).strip()
            if text:
                lines.append(text)
    return "\n".join(lines)[:500000]


def _extract_date(text: str) -> str | None:
    match = _DATE_TEXT_RE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
    except ValueError:
        return None


def _pick_field(record: dict[str, Any], *aliases: str) -> str:
    for key in aliases:
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _validate_external_url(raw_url: str) -> str:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("原文链接须为 http 或 https 地址")
    return cleaned


def _normalize_exchange_record(
    *,
    exchange_id: str,
    clean_filename: str,
    title: str,
    published: str,
    province: str,
    number: str,
    url: str,
    body: str,
) -> tuple[Any, ...]:
    ex = EXCHANGES[exchange_id]
    final_body = (body or "").strip()[:500000]
    if not final_body:
        raise ValueError("导入文件正文为空")

    final_title = (title or "").strip()
    if not final_title:
        stem = Path(clean_filename).stem
        final_title = re.sub(r"[-_\s]*20\d{2}[-./]?\d{1,2}[-./]?\d{1,2}$", "", stem).strip() or stem
    if not final_title or len(final_title) > 300:
        raise ValueError("标题不能为空且不超过 300 字符")

    pub_text = (published or "").strip()
    if pub_text:
        date.fromisoformat(pub_text)
        final_published = pub_text
    else:
        final_published = (
            _extract_date(clean_filename)
            or _extract_date(final_body[:800])
            or date.today().isoformat()
        )

    prov_text = (province or "").strip()
    if prov_text:
        scope = normalize_news_scope(prov_text)
        if scope == "ALL":
            raise ValueError("导入文件省份不能为 ALL")
        final_province = scope
    elif ex["province"] != "NATIONAL":
        final_province = ex["province"]
    else:
        codes = regions(final_title)
        final_province = codes[0] if len(codes) == 1 else "NATIONAL"

    final_url = _validate_external_url(url)
    final_number = (number or "").strip() or (
        extract_doc_number(final_title) or extract_doc_number(final_body[:1000])
    )
    attachments = json.dumps(
        [{"url": final_url, "label": clean_filename, "state": "本地导入"}],
        ensure_ascii=False,
    )
    key = hashlib.sha256(
        json.dumps([exchange_id, final_url, final_title, final_published, final_body]).encode()
    ).hexdigest()
    return (
        key,
        exchange_id,
        final_url,
        final_title,
        final_published,
        final_province,
        ex["name"],
        final_number,
        final_body,
        attachments,
    )


def import_exchange_file(
    home: Path,
    *,
    exchange_id: str,
    filename: str | None = None,
    data: bytes | None = None,
    file_path: Path | str | None = None,
    title: str = "",
    published: str = "",
    province: str = "",
    number: str = "",
    url: str = "",
) -> dict[str, Any]:
    """导入市场主体从各省电力交易中心导出的政策原始文件至独立表。"""
    if exchange_id not in EXCHANGES:
        raise ValueError(f"未知电力交易中心编码：{exchange_id}")
    if (file_path is None) == (data is None):
        raise ValueError("必须且只能指定本地文件路径或文件字节之一")

    if file_path is not None:
        path = Path(file_path)
        if not path.is_file():
            raise ValueError(f"文件不存在：{path}")
        raw_bytes = path.read_bytes()
        if len(raw_bytes) > _MAX_CLI_FILE_BYTES:
            raise ValueError("文件超过 16 MiB 上限")
        clean_name = path.name
    else:
        assert data is not None
        if len(data) > _MAX_WEB_FILE_BYTES:
            raise ValueError("文件超过 8 MiB 上限")
        clean_name = Path((filename or "").strip()).name
        if not clean_name:
            raise ValueError("文件名不能为空")
        raw_bytes = data

    ext = Path(clean_name).suffix.lower()
    rows: list[tuple[Any, ...]] = []
    if ext == ".pdf":
        if not raw_bytes.startswith(b"%PDF-"):
            raise ValueError("不是有效的 PDF 文件")
        text = pdf_text(raw_bytes)
        if not text.strip():
            raise ValueError("PDF 未提取到文字层，请转换文本后再导入")
        rows.append(
            _normalize_exchange_record(
                exchange_id=exchange_id,
                clean_filename=clean_name,
                title=title,
                published=published,
                province=province,
                number=number,
                url=url,
                body=text,
            )
        )
    elif ext == ".docx":
        try:
            text = _extract_docx_text(raw_bytes)
        except (zipfile.BadZipFile, ET.ParseError) as exc:
            raise ValueError(f"无效的 DOCX 文件：{exc}") from exc
        rows.append(
            _normalize_exchange_record(
                exchange_id=exchange_id,
                clean_filename=clean_name,
                title=title,
                published=published,
                province=province,
                number=number,
                url=url,
                body=text,
            )
        )
    elif ext in (".html", ".htm"):
        soup = BeautifulSoup(_decode_text(raw_bytes), "html.parser")
        for tag in soup.select("script, style, noscript"):
            tag.decompose()
        doc_title = title.strip() or _recover_heading(soup, "")
        if not doc_title and soup.title:
            doc_title = soup.title.get_text(" ", strip=True)
        node = soup.select_one(
            ".wrapper_detail_text, .TRS_Editor, #detailContent, .TRS_UEDITOR, "
            ".article_con, .detail, #detail, .article-content, .zwgk_content, article, main"
        )
        body = (node or soup.body or soup).get_text("\n", strip=True)
        rows.append(
            _normalize_exchange_record(
                exchange_id=exchange_id,
                clean_filename=clean_name,
                title=doc_title,
                published=published,
                province=province,
                number=number,
                url=url,
                body=body,
            )
        )
    elif ext in (".txt", ".md"):
        rows.append(
            _normalize_exchange_record(
                exchange_id=exchange_id,
                clean_filename=clean_name,
                title=title,
                published=published,
                province=province,
                number=number,
                url=url,
                body=_decode_text(raw_bytes),
            )
        )
    elif ext == ".json":
        try:
            payload = json.loads(_decode_text(raw_bytes))
        except ValueError as exc:
            raise ValueError(f"无效的 JSON 文件：{exc}") from exc
        items = payload if isinstance(payload, list) else [payload]
        if not items or len(items) > _MAX_JSON_BATCH:
            raise ValueError(f"JSON 须包含 1 至 {_MAX_JSON_BATCH} 条记录")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("JSON 记录须为对象")
            rows.append(
                _normalize_exchange_record(
                    exchange_id=exchange_id,
                    clean_filename=clean_name,
                    title=title or _pick_field(item, "title", "标题", "name"),
                    published=published or _pick_field(item, "published", "publish_date", "日期"),
                    province=province or _pick_field(item, "province", "省份", "region"),
                    number=number or _pick_field(item, "number", "doc_number", "文号"),
                    url=url or _pick_field(item, "url", "link", "链接"),
                    body=_pick_field(item, "body", "content", "text", "正文"),
                )
            )
    else:
        raise ValueError("仅支持 .pdf、.docx、.html、.htm、.txt、.md、.json 文件")

    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    added = 0
    ids: list[str] = []
    with closing(sqlite3.connect(home / "policy.sqlite3", timeout=10)) as db, db:
        db.executescript(SCHEMA)
        db.executescript(EXCHANGE_SCHEMA)
        for row in rows:
            ids.append(f"exchange-{row[0]}")
            added += db.execute(
                """INSERT OR IGNORE INTO exchange_documents(
                   id, exchange_id, url, title, published, province, source, number, body, attachments
                ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                row,
            ).rowcount
    return {
        "imported": added,
        "reused": len(rows) - added,
        "ids": ids,
        "exchange_id": exchange_id,
        "source": EXCHANGES[exchange_id]["name"],
        "province": rows[0][5],
    }


def collect(
    home: Path,
    pages: int = 1,
    start_page: int = 1,
    source: str = "all",
    refresh: bool = False,
) -> dict[str, Any]:
    if not (1 <= pages <= 20 and 1 <= start_page <= 20):
        raise ValueError("页码与页数应在 1 至 20 之间")
    home = Path(home)
    catalogs = {**SOURCES, **LISTS}
    names = resolve_sources(source, catalogs)
    home.mkdir(parents=True, exist_ok=True)
    errors: list[list[str]] = []
    added = checked = skipped = 0
    with closing(sqlite3.connect(home / "policy.sqlite3", timeout=10)) as db, httpx.Client(
        timeout=25
    ) as client:
        db.executescript(SCHEMA)
        db.executescript(EXCHANGE_SCHEMA)
        for name in names:
            base = catalogs[name]
            base_host = urlsplit(base).hostname
            is_regional_source = name != "ndrc"
            allowed_hosts = (base_host, "www.nea.gov.cn") if is_regional_source else (base_host,)
            for page in range(start_page - 1, min(start_page - 1 + pages, 20)):
                url = base + (f"index_{page}.html" if page else "")
                try:
                    html = download(client, url)
                    links = list(listing(html, base))
                    if not links and not BeautifulSoup(html, "html.parser").select("li a[href]"):
                        raise ValueError("列表结构异常")
                except (httpx.HTTPError, ValueError, PermissionError) as exc:
                    errors.append([url, str(exc)[:180]])
                    break
                blocked = False
                for link, title, published in links:
                    if urlsplit(link).hostname not in allowed_hosts:
                        continue
                    checked += 1
                    if (
                        not refresh
                        and db.execute(
                            "SELECT 1 FROM documents WHERE url=? AND attachments NOT LIKE '%提取失败%'",
                            (link,),
                        ).fetchone()
                    ):
                        continue
                    try:
                        time.sleep(0.4)
                        row = parse_document(
                            client, link, title, published, require_market=is_regional_source
                        )
                        if row is None:
                            skipped += 1
                            continue
                        with db:
                            db.execute(
                                "UPDATE documents SET attachments=? WHERE id=? AND attachments LIKE '%提取失败%'",
                                (row[-1], row[0]),
                            )
                            added += db.execute(
                                "INSERT OR IGNORE INTO documents("
                                "id,url,title,published,province,source,number,body,attachments"
                                ") VALUES(?,?,?,?,?,?,?,?,?)",
                                row,
                            ).rowcount
                    except (httpx.HTTPError, ValueError, PermissionError) as exc:
                        errors.append([link, str(exc)[:180]])
                        if isinstance(exc, PermissionError) or getattr(
                            getattr(exc, "response", None), "status_code", 0
                        ) in (401, 403, 412, 429):
                            blocked = True
                            break
                if blocked:
                    break
                count = re.search(r'(?:createPageHTML\(|countPage\s*=\s*Number\(")(\d+)', html)
                if count and page + 1 >= int(count[1]):
                    break
        export = home / "muse-policy-export"
        if export.is_file():
            publish(db, Path(export.read_text().strip()))
    return dict(checked=checked, added=added, skipped=skipped, errors=errors)


def publish(db: sqlite3.Connection, directory: Path) -> None:
    """仅复制官方公开 documents 表，原子替换供独立账户读取的只读副本。"""
    with NamedTemporaryFile(dir=directory, delete=False) as temp:
        path = Path(temp.name)
    try:
        with closing(sqlite3.connect(path)) as target:
            target.executescript(SCHEMA)
            rows = db.execute(
                """SELECT id, url, title, published, province, source, number, body, attachments, fetched
                   FROM documents ORDER BY rowid ASC"""
            ).fetchall()
            with target:
                target.executemany(
                    """INSERT OR REPLACE INTO documents(
                       id, url, title, published, province, source, number, body, attachments, fetched
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    rows,
                )
        path.chmod(0o640)
        path.replace(directory / "policy.sqlite3")
    finally:
        path.unlink(missing_ok=True)
