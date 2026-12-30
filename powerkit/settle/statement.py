"""本地账单读取、单位归一和原始行定位。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from powerkit.inputs import decimal_value, read_json, text_value
from powerkit.models import PowerInputError, PowerLimitError
from powerkit.settings import MAX_TABLE_ROWS

# 明确标注 kWh 的列才折算。未标单位的 qty / price 约定为 MWh 和 元/MWh。
_ALIASES = {
    "account_id": ("account_id", "客户编号", "户号", "用户编号"),
    "trade_date": ("trade_date", "delivery_date", "交易日", "交割日", "日期"),
    "slot": ("slot", "point_id", "时段", "时段编号"),
    "item_code": ("item_code", "code", "科目编码", "科目代码", "费用编码"),
    "item_name": ("item_name", "name", "科目名称", "费用名称"),
    "quantity_mwh": ("quantity_mwh", "qty", "电量(MWh)", "结算电量(MWh)", "电量(兆瓦时)"),
    "quantity_kwh": ("quantity_kwh", "电量(kWh)", "结算电量(kWh)", "电量(千瓦时)"),
    "price_cny_mwh": ("price_cny_mwh", "price", "单价(元/MWh)", "电价(元/MWh)", "单价(元/兆瓦时)"),
    "price_cny_kwh": ("price_cny_kwh", "单价(元/kWh)", "电价(元/kWh)", "单价(元/千瓦时)"),
    "amount_cny": ("amount_cny", "amount", "金额", "金额(元)", "结算金额(元)", "电费(元)"),
}


def _header(text):
    return str(text).replace("（", "(").replace("）", ")").replace(" ", "").lower()


_KEYS = {_header(alias): key for key, aliases in _ALIASES.items() for alias in aliases}


def load_statement_records(
    path: str | Path,
    *,
    encoding: str = "utf-8-sig",
    sheet: str | None = None,
    header: int = 1,
) -> list[dict[str, Any]]:
    """从 JSON、CSV、TSV 或 XLSX 读取，保留文件行号。"""
    if Path(path).suffix.lower() == ".json":
        if sheet is not None or header != 1:
            raise PowerInputError("JSON 不支持工作表或表头行参数", code="INVALID_PARAMS")
        data = read_json(path, encoding=encoding)
        rows = data.get("items") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise PowerInputError("JSON 结算单须为数组或含 items 数组的对象", code="INVALID_FILE")
        return rows
    from powerkit.ingest.tabular import table_records

    return [
        {**record, "_source_row": number}
        for number, record in table_records(path, encoding=encoding, sheet=sheet, header=header)
    ]


@dataclass(frozen=True, slots=True)
class Line:
    account_id: str
    trade_date: str
    slot: int | None
    code: str
    name: str
    qty: Decimal | None
    price: Decimal | None
    amount: Decimal
    source_row: int
    amount_derived: bool

    @property
    def key(self):
        return self.account_id, self.trade_date, self.slot or 0, self.code

    @property
    def product_diff(self):
        """只有原表独立给出金额、量、价时，乘积才可用作交叉检查。"""
        if self.amount_derived or self.qty is None or self.price is None:
            return None
        return self.amount - self.qty * self.price


def _text(value, label):
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise PowerInputError(f"{label} 必须为文本或整数", code="INVALID_PARAMS")
    return text_value(str(value), label)


def _normalize(raw, index, source):
    if not isinstance(raw, dict):
        raise PowerInputError(f"{source} 第 {index} 行必须为对象", code="INVALID_PARAMS")
    row = raw.get("_source_row", index)
    if type(row) is not int or row < 1:
        raise PowerInputError(f"{source} 第 {index} 行的源行号无效", code="INVALID_PARAMS")
    label = f"{source} 第 {row} 行"
    fields = {}
    for key, value in raw.items():
        name = _KEYS.get(_header(key))
        if name is None or value is None or (isinstance(value, str) and not value.strip()):
            continue
        if name in fields:
            raise PowerInputError(f"{label} 重复提供 {name}", code="INVALID_PARAMS")
        fields[name] = value

    code = _text(fields.get("item_code"), label)
    slot = None
    if "slot" in fields:
        raw_slot = _text(fields["slot"], label)
        if not raw_slot.isascii() or not raw_slot.isdigit() or not 1 <= int(raw_slot) <= 96:
            raise PowerInputError(f"{label} slot 须为 1–96", code="INVALID_PARAMS")
        if not code:
            code = raw_slot  # 兼容旧版用 slot 作为唯一科目名的账单。
        else:
            slot = int(raw_slot)
    if not code:
        raise PowerInputError(f"{label} 缺少 item_code（科目编码）", code="INVALID_PARAMS")
    name = _text(fields.get("item_name"), label) or code
    account = _text(fields.get("account_id"), label)
    day = _text(fields.get("trade_date"), label)
    if day:
        try:
            day = date.fromisoformat(day.removesuffix("T00:00:00")).isoformat()
        except ValueError as exc:
            raise PowerInputError(f"{label} 日期无效", code="INVALID_PARAMS") from exc

    def number(field):
        if field not in fields:
            return None
        return decimal_value(fields[field], f"{label} {code}.{field}", grouped=True)

    qty, price = number("quantity_mwh"), number("price_cny_mwh")
    if "quantity_kwh" in fields:
        if qty is not None:
            raise PowerInputError(f"{label} 同时提供 kWh 和 MWh 电量", code="INVALID_PARAMS")
        qty = number("quantity_kwh") / 1000
    if "price_cny_kwh" in fields:
        if price is not None:
            raise PowerInputError(f"{label} 同时提供两种单位的单价", code="INVALID_PARAMS")
        price = number("price_cny_kwh") * 1000
    amount = number("amount_cny")
    derived = amount is None
    if amount is None:
        if qty is None or price is None:
            raise PowerInputError(f"{label} {code} 缺少金额或完整的电量和单价", code="INVALID_PARAMS")
        amount = qty * price
    return Line(account, day, slot, code, name, qty, price, amount, row, derived)


def index_items(items, source):
    if not isinstance(items, list):
        raise PowerInputError(f"{source} 必须为数组", code="INVALID_PARAMS")
    if len(items) > MAX_TABLE_ROWS:
        raise PowerLimitError("每侧对账记录不超过 15 万条")
    lines = {}
    for i, raw in enumerate(items, 1):
        line = _normalize(raw, i, source)
        if line.key in lines:
            previous = lines[line.key]
            raise PowerInputError(
                f"{source} 第 {previous.source_row} 和 {line.source_row} 行客户、交易日、时段及科目 {line.code} 重复",
                code="INVALID_PARAMS",
            )
        lines[line.key] = line
    return lines
