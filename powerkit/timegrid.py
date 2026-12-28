"""时间标签、时段编号、计量单位与十进制文本解析。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, localcontext
import re
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
_NUMBER_RE = re.compile(r"^[+-]?[0-9]{1,10}(?:\.[0-9]{1,6})?$")
_HHMM_RE = re.compile(r"^([0-9]{2}):([0-9]{2})$")
_INDEX_RE = re.compile(r"^[0-9]+$")


class SlotError(ValueError):
    pass


def slot_count(interval_min: int) -> int:
    if type(interval_min) is not int or interval_min not in (60, 15):
        raise ValueError("interval_min 只支持 60 或 15")
    return 1440 // interval_min


def parse_decimal_text(text: object, *, field_label: str = "数值") -> Decimal:
    if not isinstance(text, str):
        raise ValueError(f"{field_label}必须是文本")
    stripped = text.strip()
    if not stripped:
        raise ValueError(f"{field_label}不能为空")
    if not _NUMBER_RE.fullmatch(stripped):
        raise ValueError(
            f"{field_label}格式无效；仅接受最多 10 位整数、6 位小数的十进制数，"
            "不接受科学计数法、千分位、非有限数或带单位文本"
        )
    return Decimal(stripped)


def parse_decimal_param(value: object, *, field_label: str = "参数") -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field_label}必须是十进制字符串或整数")
    if isinstance(value, int):
        return parse_decimal_text(str(value), field_label=field_label)
    if isinstance(value, str):
        return parse_decimal_text(value, field_label=field_label)
    raise ValueError(f"{field_label}必须是十进制字符串或整数，不接受浮点数或对象")


def parse_aware_datetime(text: object, *, field_label: str = "时间") -> datetime:
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{field_label}必须是带时区的 ISO 时间字符串")
    raw = text.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field_label}不是有效的 ISO 时间") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_label}必须带时区")
    return parsed


def canonical_shanghai_text(value: datetime) -> str:
    try:
        return value.astimezone(SHANGHAI).isoformat()
    except OverflowError as exc:
        raise ValueError("转换为上海时间后超出有效日期范围") from exc


def delivery_midnight(delivery_date: str) -> datetime:
    parsed = date.fromisoformat(delivery_date)
    return datetime(parsed.year, parsed.month, parsed.day, tzinfo=SHANGHAI)


def parse_slot(text: object, label: str, interval_min: int) -> int:
    if not isinstance(text, str):
        raise SlotError("时段必须是文本")
    raw = text.strip()
    if not raw:
        raise SlotError("时段为空")
    if label not in ("index", "start", "end"):
        raise SlotError("未知的时段标签类型")
    try:
        n = slot_count(interval_min)
    except ValueError as exc:
        raise SlotError(str(exc)) from exc
    if label == "index":
        if not _INDEX_RE.fullmatch(raw):
            raise SlotError("索引时段必须是不带符号的整数")
        digits = raw.lstrip("0") or "0"
        if len(digits) > len(str(n)):
            raise SlotError(f"索引时段必须在 1–{n} 之间")
        slot = int(digits)
        if not 1 <= slot <= n:
            raise SlotError(f"索引时段必须在 1–{n} 之间")
        return slot

    match = _HHMM_RE.fullmatch(raw)
    if not match:
        raise SlotError("时间标签必须为 HH:MM")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if minute > 59 or hour > 24 or (hour == 24 and minute != 0):
        raise SlotError("时间标签超出 00:00–24:00 范围")
    minutes = hour * 60 + minute
    if minutes % interval_min != 0:
        raise SlotError(f"时间标签需对齐到 {interval_min} 分钟")
    if label == "start":
        if minutes == 1440:
            raise SlotError("起点标签不接受 24:00")
        if minutes > 1440 - interval_min:
            raise SlotError("起点标签超出当日可用范围")
        return minutes // interval_min + 1
    if minutes == 0:
        raise SlotError("终点标签不接受 00:00")
    if minutes < interval_min:
        raise SlotError("终点标签必须晚于起点")
    return minutes // interval_min


def slot_time_range(slot: int, interval_min: int) -> tuple[str, str]:
    n = slot_count(interval_min)
    if not 1 <= slot <= n:
        raise ValueError(f"时段必须在 1–{n} 之间")

    def _fmt(total_minutes: int) -> str:
        return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"

    start = (slot - 1) * interval_min
    end = slot * interval_min
    return _fmt(start), _fmt(end)


def quantity_to_mwh(value: Decimal, unit: str, interval_min: int) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 64
        if unit == "MWh":
            return value
        if unit == "kWh":
            return value / Decimal(1000)
        if unit == "MW":
            return value * Decimal(interval_min) / Decimal(60)
        if unit == "kW":
            return value * Decimal(interval_min) / Decimal(60) / Decimal(1000)
    raise ValueError(f"未知电量单位：{unit}")


def price_to_cny_per_mwh(value: Decimal, unit: str) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 64
        if unit == "CNY/MWh":
            return value
        if unit == "CNY/kWh":
            return value * Decimal(1000)
    raise ValueError(f"未知价格单位：{unit}")
