import base64
import csv
import io
import re
import unicodedata
import zipfile

from powerkit.models import PowerInputError, PowerLimitError
from powerkit.service import load_sample_files

from .presets import suggest


def norm(x):
    return re.sub(
        r"[\x00-\x08\x0b-\x1f\u200b\ufeff]", "", unicodedata.normalize("NFKC", x)
    ).strip()


def bounded(rows):
    result = []
    count = 0
    for row in rows:
        count += len(row)
        if (
            len(result) >= 50001
            or len(row) > 256
            or count > 500000
            or any(len(c) > 32767 for c in row)
        ):
            raise PowerLimitError(
                "表格过大，最多 5 万行、256 列、50 万个单元格，单格最多 32767 字符"
            )
        result.append(row)
    return result


def read_file(source, info):
    data = base64.b64decode(source["data"], validate=True)
    if len(data) > 8 * 1024**2:
        raise PowerLimitError("文件超过 8 MiB")
    if source["name"].lower().endswith(".xlsx"):
        import openpyxl

        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(f.file_size for f in z.infolist()) > 32 * 1024**2:
                raise PowerLimitError("工作簿解压后超过 32 MiB")
        book = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, keep_links=False
        )
        try:
            info["sheets"] = book.sheetnames
            sheet = book[source["sheet"]] if source.get("sheet") else book.active
            info["sheet"] = sheet.title
            sheet.reset_dimensions()
            return bounded(
                [
                    "[公式未计算]"
                    if c.data_type == "f"
                    else str(c.value)
                    if c.value is not None
                    else ""
                    for c in row
                ]
                for row in sheet.rows
            )
        finally:
            book.close()
    try:
        text = data.decode("utf-8-sig")
        info["encoding"] = "UTF-8"
    except UnicodeDecodeError:
        text = data.decode("gb18030")
        info["encoding"] = "GB18030 / GBK"
    sep = (
        "\t"
        if source["name"].lower().endswith(".tsv")
        or text[:4096].count("\t") > text[:4096].count(",")
        else ","
    )
    return bounded(
        csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
    )


def read(source, service):
    info = {}
    meta = {}
    if "sample" in source:
        name = source["sample"]
        meta, text, _ = load_sample_files("broken96" if name == "dirty96" else name)
        rows = list(csv.reader(io.StringIO(text)))
        if name == "dirty96":
            rows[1][2] = " １，２５０.００ "
            rows[3][-1] = "-50"
            rows[5][-1] = "99999"
            rows.append(["合计"])
            stream = io.StringIO()
            csv.writer(stream).writerows(rows)
            rows = read_file(
                {
                    "data": base64.b64encode(stream.getvalue().encode("gb18030")),
                    "name": "dirty96.csv",
                },
                info,
            )
    elif "dataset_id" in source:
        uid = source["dataset_id"]
        meta = {
            k: v for k, v in service.get_dataset(uid)["meta"].items() if v is not None
        }
        items = []
        while True:
            page = service.list_rows(uid, offset=len(items), limit=500)
            items.extend(page["items"])
            if len(items) >= page["total"] or not page["items"]:
                break
        if not items:
            raise ValueError("批次无原始行")
        headers = list(items[0]["raw"])
        rows = [headers] + [[str(x["raw"].get(k, "")) for k in headers] for x in items]
    else:
        try:
            rows = read_file(source, info)
        except PowerLimitError:
            raise
        except Exception as exc:
            raise PowerInputError("文件无法解析，请检查编码、工作表和文件格式") from exc
    if not rows:
        raise ValueError("空文件")
    line = int(source.get("header") or 0)
    if not line:
        line = 1 + max(
            range(min(30, len(rows))),
            key=lambda i: len({norm(v) for v in rows[i] if norm(v)}),
        )
    if not 1 <= line < len(rows):
        raise ValueError("请指定正确表头行，并确保存在数据行")
    headers = [norm(x) or f"列{i + 1}" for i, x in enumerate(rows[line - 1])]
    if len(set(headers)) != len(headers) or not headers:
        raise ValueError("表头为空或重名，请指定表头行")
    if len(headers) * (len(rows) - line) > 500000:
        raise PowerLimitError("表格展开后超过 50 万格")
    records = []
    for i, row in enumerate(rows[line:], line + 1):
        if any(row[len(headers) :]):
            raise ValueError(f"第 {i} 行超出表头范围，请核对分隔符或表头行")
        records.append((i, dict(zip(headers, row + [""] * (len(headers) - len(row))))))
    maps = suggest(headers)
    info.update(
        header=line,
        headers=headers,
        rows=len(records),
        mapping=maps,
        duplicates=len(records) - len({tuple(r.values()) for _, r in records}),
        missing={h: sum(not norm(r[h]) for _, r in records) for h in headers},
        dirty=sum(norm(x) != x for _, r in records for x in r.values()),
        formula_errors=sum(
            x in ("#N/A", "#DIV/0!", "#VALUE!", "[公式未计算]")
            for _, r in records
            for x in r.values()
        ),
        preview=[r for _, r in records[:10]],
    )
    info["preset"] = next((k for k, m in maps.items() if all(m.values())), "general")
    return info, records, meta
