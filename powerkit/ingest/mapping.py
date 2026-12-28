"""表头映射和 GridCheck 多日表的日期、时段、单位口径。"""

from datetime import date, datetime, time
from decimal import Decimal
import re

from powerkit.models import PowerInputError
from powerkit.timegrid import SlotError, parse_slot

ALIASES = {
    "delivery_date": ("交易日期", "交易日", "日期", "交割日", "date", "delivery_date"),
    "slot": ("时段编号", "时段", "时段标签", "时间", "period", "slot"),
    "series_id": ("节点", "序列", "节点名称", "series", "series_id", "node"),
    "quantity": ("换算电量 MWh", "平均负荷", "负荷", "电量", "数值", "quantity", "value", "energy_mwh"),
    "price": ("结算价格", "价格（所选单位）", "电价", "价格", "price"),
}


def suggest_mapping(headers):
    return {key: next((name for name in choices if headers.count(name) == 1), None)
            for key, choices in ALIASES.items()}


def column_indices(headers, columns):
    if not isinstance(columns, dict) or set(columns) != set(ALIASES):
        raise PowerInputError("请完整映射 " + ", ".join(ALIASES), code="INVALID_MAPPING")
    indices = []
    for key in ALIASES:
        name = columns[key]
        if not isinstance(name, str) or not name or headers.count(name) != 1:
            raise PowerInputError(f"{key} 映射列缺失或重名", code="INVALID_MAPPING")
        indices.append(headers.index(name))
    if len(set(indices)) != len(indices):
        raise PowerInputError("不同字段不能共用一列", code="INVALID_MAPPING")
    return indices


def check_units(columns, meta, conventions):
    quantity = columns["quantity"]
    price = columns["price"]
    # GridCheck 的 value 口径只描述原始数值，换算电量列具有独立口径。
    q_match = re.search(r"(MWh|kWh|MW|kW)", quantity, re.I)
    p_match = re.search(r"(?:元|CNY)/(MWh|kWh)", price, re.I)
    q_units = [q_match[0]] if q_match else []
    p_units = ["CNY/" + p_match[1]] if p_match else []
    if conventions is not None:
        for row in conventions:
            key = row[0].strip()
            if key in ("value", "数值", "电量", "平均负荷", quantity) and not (
                quantity == "换算电量 MWh" and key != quantity
            ):
                q_units.append(row[-1].split("：")[-1].strip())
            if key in ("price", "价格", "结算价格", price):
                p_units.append(row[-1].split("：")[-1].strip().replace("元/", "CNY/"))
        if not q_units or not p_units:
            raise PowerInputError("字段口径缺少单位，请核对标准化底稿", code="INVALID_MAPPING")
    for units, expected in ((q_units, meta.quantity_unit), (p_units, meta.price_unit)):
        if any(unit.lower() != expected.lower() for unit in units):
            raise PowerInputError(f"所选列单位 {units} 与元数据 {expected} 不符", code="UNIT_MISMATCH")


def parse_date(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ValueError("日期不能带时区")
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if re.fullmatch(r"[0-9]{4}([-/])[0-9]{2}\1[0-9]{2}", raw):
        return date.fromisoformat(raw.replace("/", "-"))
    match = re.fullmatch(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日", raw)
    if match:
        return date(*map(int, match.groups()))
    raise ValueError("交易日期格式无效")


def parse_period(value, label="end", interval_min=15):
    if isinstance(value, time):
        if value.second or value.microsecond or value.tzinfo:
            raise SlotError("时段不能带非零秒或时区")
        raw = value.strftime("%H:%M")
    else:
        raw = str(value).strip()
    numbered = re.fullmatch(r"第\s*([0-9]+)\s*时段", raw)
    if numbered:
        return parse_slot(numbered[1], "index", interval_min)
    if re.fullmatch(r"0(?:\.[0-9]+)?", raw):
        minutes = Decimal(raw) * 1440
        rounded = round(minutes)
        # 容纳 Excel 序列化分数日时的末位误差。
        if abs(minutes - rounded) > Decimal("0.000001") or rounded == 1440:
            raise SlotError("小数日未对齐到分钟")
        raw = f"{rounded // 60:02d}:{rounded % 60:02d}"
    elif raw.isascii() and raw.isdigit():
        return parse_slot(raw, "index", interval_min)
    if re.fullmatch(r"\d{2}:\d{2}:00", raw):
        raw = raw[:5]
    return parse_slot(raw, label, interval_min)
