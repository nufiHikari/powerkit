"""离线表格预览、映射和逐日校验。"""

import csv
from collections import defaultdict
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from datetime import date, time, timedelta
from decimal import Decimal
import hashlib
from io import BytesIO, StringIO
from itertools import islice
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from powerkit.ingest.gridcheck import GRIDCHECK_COLUMNS
from powerkit.ingest.mapping import check_units, column_indices, parse_date, suggest_mapping
from powerkit.ingest.validate import finish_import, validate_gridcheck_row, validate_meta
from powerkit.models import PowerInputError, PowerLimitError, canonical_json
from powerkit.settings import MAX_CSV_BYTES, MAX_PAGE_SIZE, MAX_RECORDS

MAX_TABLE_BYTES = 20 * 1024 * 1024
MAX_TABLE_ROWS = 150_000
ENCODINGS = ("utf-8-sig", "gb18030", "gbk")


def _cell(formula, cached):
    if cached.data_type == "e":
        return f"[Excel错误 {cached.value}]"
    if formula.data_type == "f" and cached.value is None:
        return "[公式未计算]"
    return cached.value


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (time, date)):
        return value.isoformat()
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    return str(value)


def _excel_rows(formulas, values, sheet):
    for book in (formulas, values):
        book[sheet].reset_dimensions()
    for number, (left, right) in enumerate(zip(formulas[sheet].rows, values[sheet].rows,
                                                strict=True), 1):
        yield number, [_cell(a, b) for a, b in zip(left, right, strict=True)]


def _text_rows(data, encoding, suffix):
    reader = csv.reader(StringIO(data.decode(encoding, errors="strict"), newline=""),
                        delimiter="\t" if suffix == ".tsv" else ",", strict=True)
    number = 1
    for row in reader:
        yield number, row
        number = reader.line_num + 1


@contextmanager
def _open_table(path, encoding, sheet, limit):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".csv", ".tsv", ".xlsx") or encoding not in ENCODINGS:
        raise PowerInputError("仅支持 CSV、TSV、XLSX 和指定编码，不支持 XLS", code="INVALID_FILE")
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise PowerLimitError(f"文件超过 {limit // 1024**2} MiB", code="LIMIT_EXCEEDED")
        digest = hashlib.sha256(data).hexdigest()
        with ExitStack() as stack:
            sheets = []
            conventions = None
            if suffix == ".xlsx":
                books = [stack.enter_context(closing(load_workbook(
                    BytesIO(data), read_only=True, data_only=flag, keep_links=False, keep_vba=False
                ))) for flag in (False, True)]
                sheets = [ws.title for ws in books[0].worksheets]
                if not sheets:
                    raise PowerInputError("空工作簿", code="INVALID_FILE")
                if sheet is None:
                    sheet = "标准化底稿" if "标准化底稿" in sheets else sheets[0]
                if sheet not in sheets:
                    raise PowerInputError("指定的工作表不存在", code="INVALID_MAPPING")
                if sheet == "标准化底稿" and "字段口径" in sheets:
                    conventions = [[_text(v).strip() for v in row]
                                   for _, row in _excel_rows(*books, "字段口径") if row]
                rows = _excel_rows(*books, sheet)
            else:
                if sheet is not None:
                    raise PowerInputError("文本文件不支持指定工作表", code="INVALID_MAPPING")
                rows = _text_rows(data, encoding, suffix)
            yield sheets, sheet, rows, conventions, digest
    except UnicodeDecodeError as exc:
        raise PowerInputError(f"文件无法按 {encoding} 严格解码", code="INVALID_FILE") from exc
    except (OSError, BadZipFile, InvalidFileException, ParseError, csv.Error,
            ValueError, KeyError, IndexError, OverflowError) as exc:
        raise PowerInputError("表格无法读取，请检查文件格式", code="INVALID_FILE") from exc


def inspect_file(path, encoding="utf-8-sig", sheet=None):
    with _open_table(path, encoding, sheet, MAX_TABLE_BYTES) as (sheets, name, rows, _, _):
        preview = [[_text(cell) for cell in row] for _, row in islice(rows, 20)]
        if not any(any(row) for row in preview):
            raise PowerInputError("工作表为空", code="INVALID_FILE")
        return {"sheets": sheets, "sheet": name, "rows": preview,
                "suggested_mapping": suggest_mapping([v.strip() for v in preview[0]])}


def _missing_days(days, start, end):
    by_series = defaultdict(set)
    for day, series in days.items():
        for node in series:
            by_series[node].add(day)
    count = 0
    issues = []
    for node, seen in by_series.items():
        first, last = start or min(seen), end or max(seen)
        expected = (last - first).days + 1
        count += expected - len(seen)
        if expected == len(seen):
            continue
        for offset in range(expected):
            if len(issues) >= MAX_PAGE_SIZE:
                break
            day = first + timedelta(days=offset)
            if day not in seen:
                issues.append({"code": "MISSING_DAY", "severity": "error", "series_id": node,
                               "delivery_date": day.isoformat(), "source_rows": [],
                               "message": f"{node} 缺少 {day} 全天记录"})
    return count, issues


def validate_table(path, mapping, raw_meta, encoding=None):
    if not isinstance(mapping, dict) or not isinstance(raw_meta, dict):
        raise PowerInputError("映射和元数据必须为 JSON 对象", code="INVALID_MAPPING")
    if "columns" not in mapping:
        mapping = {"columns": mapping}
    if set(mapping) - {"columns", "sheet", "header_row", "encoding", "start", "end"}:
        raise PowerInputError("未知映射选项", code="INVALID_MAPPING")
    header_row = mapping.get("header_row", 1)
    if type(header_row) is not int or header_row < 1:
        raise PowerInputError("header_row 必须是正整数", code="INVALID_MAPPING")
    encoding = encoding or mapping.get("encoding", "utf-8-sig")
    try:
        start = parse_date(mapping["start"]) if "start" in mapping else None
        end = parse_date(mapping["end"]) if "end" in mapping else None
        if start and end and start > end:
            raise ValueError
    except ValueError as exc:
        raise PowerInputError("检查日期范围无效", code="INVALID_MAPPING") from exc
    v2 = raw_meta.get("kind") == "gridcheck_v2"
    if not v2 and (raw_meta.get("kind") != "gridcheck_v1" or start or end):
        raise PowerInputError("多日表请指定 gridcheck_v2", code="INVALID_META")
    limit, max_rows = (MAX_TABLE_BYTES, MAX_TABLE_ROWS) if v2 else (MAX_CSV_BYTES, MAX_RECORDS)
    grouped = defaultdict(list)
    with _open_table(path, encoding, mapping.get("sheet"), limit) as table:
        _, sheet, rows, conventions, digest = table
        headers = next(([_text(v).strip() for v in row] for n, row in rows if n == header_row), [])
        if not any(headers):
            raise PowerInputError("工作表或表头为空", code="INVALID_FILE")
        columns = mapping["columns"]
        indices = column_indices(headers, columns)
        count = 0
        for number, row in rows:
            if not any(v is not None and v != "" for v in row):
                continue
            count += 1
            if count > max_rows:
                raise PowerLimitError(f"数据记录超过 {max_rows} 条", code="LIMIT_EXCEEDED")
            fields = [row[i] if i < len(row) else None for i in indices]
            for index, value in enumerate(fields[:3]):
                if isinstance(value, str) and value.startswith(("[公式未计算]", "[Excel错误 ")):
                    raise PowerInputError(f"第 {number} 行 {value}", code="BAD_NUMBER",
                                          details=[{"source_rows": [number],
                                                    "field": GRIDCHECK_COLUMNS[index]}])
            try:
                day = parse_date(fields[0])
            except ValueError as exc:
                raise PowerInputError(f"第 {number} 行交易日期无效", code="BAD_DATE",
                                      details=[{"source_rows": [number]}]) from exc
            if (start and day < start) or (end and day > end):
                raise PowerInputError(f"第 {number} 行超出检查日期范围", code="BAD_DATE")
            fields[0] = day.isoformat()
            grouped[day].append((number, dict(zip(GRIDCHECK_COLUMNS, map(_text, fields)))))
    if not grouped:
        raise PowerInputError("没有数据记录", code="INVALID_FILE")
    if v2 and "delivery_date" not in raw_meta:
        raw_meta = dict(raw_meta, delivery_date=min(grouped).isoformat())
    meta = validate_meta(raw_meta)
    if not v2 and set(grouped) != {date.fromisoformat(meta.delivery_date)}:
        raise PowerInputError("v1 仅接受元数据指定的交割日", code="BAD_DATE")
    check_units(columns, meta, conventions)
    options = canonical_json([columns, sheet, header_row, encoding, Path(path).suffix.lower()])
    version = "tabular-1/" + hashlib.sha256(options.encode()).hexdigest()
    results = []
    days = {}
    for day in sorted(grouped):
        daily = replace(meta, delivery_date=day.isoformat())
        presence, issues, observations = {}, [], []
        for number, raw in grouped.pop(day):
            observation = validate_gridcheck_row(number, raw, daily, presence, issues)
            observations.append(observation)
        series = list(dict.fromkeys(o.series_id for o in observations if o.series_id))
        days[day] = series
        results.append(finish_import(daily, digest, observations, issues, presence, series, version))
    missing_count, issues = _missing_days(days, start, end)
    return results, missing_count, issues
