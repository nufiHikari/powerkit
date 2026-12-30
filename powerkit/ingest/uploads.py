"""工作台上传只读内存中的文件内容，不接受服务端文件路径。"""

import base64
import binascii
from pathlib import Path

from powerkit.inputs import parse_json
from powerkit.models import PowerInputError, PowerLimitError

EXAMPLES = ("prices.csv", "expected.csv", "statement.csv", "portfolio.json", "bills.csv", "storage.json")


def parse_upload(payload):
    name = payload.get("name")
    encoded = payload.get("data")
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 255
        or "/" in name
        or "\\" in name
        or not isinstance(encoded, str)
        or not encoded
    ):
        raise PowerInputError("请提交文件名和文件内容", code="INVALID_FILE")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise PowerInputError("文件内容编码无效", code="INVALID_FILE") from exc
    if len(content) > 8 * 1024**2:
        raise PowerLimitError("工作台单文件上限为 8 MiB")
    encoding = payload.get("encoding", "utf-8-sig")
    if encoding not in ("utf-8-sig", "gbk", "gb18030"):
        raise PowerInputError("文件编码须为 UTF-8、GBK 或 GB18030", code="INVALID_FILE")
    if Path(name).suffix.lower() == ".json":
        header = payload.get("header", 1)
        if payload.get("sheet") is not None or type(header) is not int or header != 1:
            raise PowerInputError("JSON 不支持工作表或表头行参数", code="INVALID_PARAMS")
        return {"data": parse_json(content, encoding, browser=True)}
    from powerkit.ingest.tabular import table_records

    sheet = payload.get("sheet")
    if sheet is not None and not isinstance(sheet, str):
        raise PowerInputError("工作表名称须为文本", code="INVALID_PARAMS")
    records = []
    for number, row in table_records(
        name,
        content=content,
        encoding=encoding,
        sheet=sheet,
        header=payload.get("header", 1),
    ):
        records.append({**row, "_source_row": number})
    if not records:
        raise PowerInputError("表格没有数据行", code="INVALID_FILE")
    return {"data": records}
