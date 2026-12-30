"""业务报表的流式 Excel 输出和 Markdown 单元格转义。"""

from __future__ import annotations

from decimal import Decimal
from html import escape
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from powerkit.models import PowerInputError

MONEY = "#,##0.00;[Red](#,##0.00);0.00"
NUMBER = "#,##0.0000##;[Red](#,##0.0000##);0.0000"
PERCENT = "0.00%"
_HEAD = PatternFill("solid", fgColor="154B60")
_STRIPE = PatternFill("solid", fgColor="F0F6F8")
_ALERT = PatternFill("solid", fgColor="FDE6D8")
_WHITE = Font(name="Calibri", size=11, color="FFFFFF", bold=True)
_WRAP = Alignment(wrap_text=True, vertical="center")


def md_text(value):
    if value is None or value == "":
        return "—"
    text = escape(str(value)).replace("\n", " ").replace("\r", " ")
    for char in "|[]\\`":
        text = text.replace(char, f"&#{ord(char)};")
    return text


def numeric(value):
    if value is None:
        return None
    amount = Decimal(str(value))
    # Excel 的有效数字有限，超精度值以文本保留，避免静默改写金额。
    digits = amount.as_tuple().digits
    return str(value) if len(digits) > 15 else amount


def _cell(ws, value, fmt=None, *, header=False, fill=None, wrap=False):
    if isinstance(value, str):
        if len(value) > 32767 or ILLEGAL_CHARACTERS_RE.search(value):
            raise PowerInputError("报表中存在超长或含非法控制字符的文本", code="INVALID_PARAMS")
    cell = WriteOnlyCell(ws, value=value)
    if isinstance(value, str):
        # 强制作为普通文本保存，包括看似 Excel 公式、错误码或带前导零的编号。
        cell.data_type = "s"
    elif fmt:
        cell.number_format = fmt
    if header:
        cell.fill, cell.font, cell.alignment = _HEAD, _WHITE, _WRAP
    elif fill:
        cell.fill = fill
    if wrap:
        cell.alignment = _WRAP
    return cell


def table(book, title, columns, rows, *, freeze="B2", highlight=None):
    """列定义依次为 (字段名, 显示名, 宽度[, 数字格式])。"""
    sheet = book.create_sheet(title)
    sheet.freeze_panes = freeze
    sheet.sheet_view.showGridLines = False
    sheet.row_dimensions[1].height = 32
    for i, (_, _, width, *_) in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    sheet.append([_cell(sheet, col[1], header=True) for col in columns])
    size = 1
    for size, row in enumerate(rows, 2):
        fill = _ALERT if highlight and highlight(row) else (_STRIPE if size % 2 == 0 else None)
        cells = []
        for key, _, width, *formats in columns:
            value = row.get(key)
            fmt = formats[0] if formats else None
            if fmt:
                value = numeric(value)
            cells.append(_cell(sheet, value, fmt, fill=fill, wrap=width >= 42))
        sheet.append(cells)
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{size}"
    return sheet


def overview(book, title, entries):
    sheet = book.create_sheet(title)
    sheet.freeze_panes = "B2"
    sheet.sheet_view.showGridLines = False
    sheet.column_dimensions["A"].width = 34
    sheet.column_dimensions["B"].width = 78
    sheet.row_dimensions[1].height = 28
    sheet.append([_cell(sheet, text, header=True) for text in ("指标", "数值与说明")])
    for i, (label, value, *formats) in enumerate(entries, 2):
        if formats:
            value = numeric(value)
        fill = _STRIPE if i % 2 == 0 else None
        if isinstance(value, str) and len(value) > 36:
            sheet.row_dimensions[i].height = 17 * (1 + len(value) // 36)
        sheet.append(
            [
                _cell(sheet, label, fill=fill),
                _cell(sheet, value, formats[0] if formats else None, fill=fill, wrap=True),
            ]
        )


def workbook():
    return Workbook(write_only=True)


def save_bytes(book):
    with BytesIO() as buf:
        book.save(buf)
        return buf.getvalue()
