"""业务接口共用的数值、JSON 校验。原始小数不经过二进制浮点数。"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from powerkit.models import PowerInputError, PowerLimitError
from powerkit.settings import MAX_JSON_BYTES

_GROUPED = re.compile(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
_INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def text_value(value: Any, field: str, *, limit=1024, required=False) -> str:
    """对需要展示、下载或用作业务键的文本统一校验。"""
    if not isinstance(value, str):
        raise PowerInputError(f"{field} 须为文本", code="INVALID_PARAMS")
    text = value.strip()
    if required and not text:
        raise PowerInputError(f"{field} 不能为空", code="INVALID_PARAMS")
    if len(text) > limit or _INVALID_TEXT.search(text):
        raise PowerInputError(f"{field} 过长或含不可打印字符", code="INVALID_PARAMS")
    return text


def decimal_value(
    value: Any,
    field: str,
    *,
    default: Decimal | None = None,
    grouped: bool = False,
) -> Decimal:
    if value is None and default is not None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise PowerInputError(f"{field} 需要数值", code="INVALID_PARAMS")
    text = str(value).strip()
    if grouped and _GROUPED.fullmatch(text):
        text = text.replace(",", "")
    try:
        if len(text) > 96 or "_" in text:
            raise InvalidOperation
        result = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise PowerInputError(f"{field} 数值格式无效", code="INVALID_PARAMS") from exc
    # 限定指数，避免格式化时把短科学计数法展开成超长字符串。
    if not result.is_finite() or result.adjusted() > 23 or result.as_tuple().exponent < -18:
        raise PowerInputError(f"{field} 须为有限数，最多 24 位整数、18 位小数", code="INVALID_PARAMS")
    return result


def integer_value(value: Any, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise PowerInputError(f"{field} 须为不小于 {minimum} 的整数", code="INVALID_PARAMS")
    return value


def require_fields(data: dict, allowed, label: str) -> None:
    unknown = data.keys() - set(allowed)
    if unknown:
        fields = ", ".join(sorted(map(str, unknown)))
        raise PowerInputError(f"{label} 包含未知字段 {fields}", code="INVALID_PARAMS")


def unique_object(pairs: list[tuple[str, Any]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"JSON 字段重复 {key!r}")
        obj[key] = value
    return obj


def _nonfinite(text):
    raise ValueError(f"无效 JSON 数值 {text}")


def _browser_integer(text):
    # 浏览器的 Number 无法无损传递超出此范围的整型户号或整笔金额。
    return int(text) if len(text) < 16 or (len(text) <= 17 and abs(int(text)) < 2**53) else text


def parse_json(data: bytes, encoding="utf-8-sig", *, browser=False):
    if len(data) > MAX_JSON_BYTES:
        raise PowerLimitError(f"JSON 文件超过 {MAX_JSON_BYTES // 1024**2} MiB")
    try:
        result = json.loads(
            data.decode(encoding),
            parse_float=str,
            parse_int=_browser_integer if browser else int,
            object_pairs_hook=unique_object,
            parse_constant=_nonfinite,
        )
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return result
    except (LookupError, ValueError, RecursionError) as exc:
        raise PowerInputError(f"无法解析 JSON（{exc}）", code="INVALID_FILE") from exc


def read_json(path: str | Path, *, encoding: str = "utf-8-sig") -> Any:
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_JSON_BYTES + 1)
        return parse_json(data, encoding)
    except (OSError, ValueError) as exc:
        raise PowerInputError(f"无法读取 JSON 文件 {path}（{exc}）", code="INVALID_FILE") from exc
