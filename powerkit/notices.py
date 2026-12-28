"""本地公告归档。正文只作为文本保存，来源链接不参与下载。"""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from powerkit.models import canonical_json
from powerkit.settings import MAX_JSON_BYTES
from powerkit.storage import PowerStorage, utc_now_iso


def _read(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix not in {".md", ".markdown", ".json"} or not path.is_file():
        raise ValueError("只支持本地 JSON 或 Markdown 文件")
    with path.open("rb") as stream:
        data = stream.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise ValueError("公告文件过大")
    text = data.decode("utf-8-sig").replace("\r\n", "\n")
    if suffix == ".json":
        doc = json.loads(text)
    else:
        header, separator, body = text.removeprefix("---\n").partition("\n---\n")
        if not separator:
            raise ValueError("公告头与正文之间需要 --- 分隔行")
        doc = {}
        for line in header.splitlines():
            key, colon, value = line.partition(":")
            if not colon or key.strip() in doc:
                raise ValueError("公告头应逐行填写字段名和内容")
            doc[key.strip()] = value.strip()
        doc["content"] = body
    if not isinstance(doc, dict):
        raise TypeError("公告必须是对象")
    fields = {}
    for key in (
        "source",
        "market",
        "doc_number",
        "title",
        "published_at",
        "effective_from",
        "source_url",
        "summary",
        "content",
    ):
        value = doc.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
        fields[key] = (value or "").strip() or None
    for key in ("source", "market", "doc_number", "title", "published_at"):
        if not fields[key]:
            raise ValueError(f"缺少 {key}")
    return fields


def import_notice(storage: PowerStorage, path: Path | str) -> dict:
    fields = _read(Path(path))
    digest = hashlib.sha256(canonical_json(fields).encode()).hexdigest()
    content = fields.pop("content")
    fields["summary"] = fields["summary"] or content
    with storage.preview_transaction() as db:
        rows = db.execute(
            """SELECT * FROM notices WHERE source=? AND doc_number=?
               ORDER BY rowid DESC""",
            (fields["source"], fields["doc_number"]),
        )
        previous = None
        for row in rows:
            if row["content_digest"] == digest:
                return {**row, "reused": True}
            previous = previous or row["id"]
        fields.update(
            id=uuid4().hex,
            content_digest=digest,
            supersedes_id=previous,
            created_at=utc_now_iso(),
        )
        db.execute(
            """INSERT INTO notices
            (id,source,market,doc_number,content_digest,title,published_at,
             effective_from,source_url,summary,supersedes_id,created_at)
            VALUES (:id,:source,:market,:doc_number,:content_digest,:title,:published_at,
             :effective_from,:source_url,:summary,:supersedes_id,:created_at)""",
            fields,
        )
        return {**fields, "reused": False}
