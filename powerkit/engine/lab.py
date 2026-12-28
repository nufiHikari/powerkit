"""实验输入与十进制输出约定。"""

from decimal import Decimal

from powerkit.models import PowerInputError, decimal_text
from powerkit.timegrid import parse_decimal_text

NOTICE = "教学实验，非结算结果"


def require(condition, message, code="INVALID_PARAMS"):
    if not condition:
        raise PowerInputError(message, code=code)


def number(value, field):
    require(isinstance(value, (str, int, Decimal)), f"{field} 需要十进制数")
    try:
        return parse_decimal_text(str(value), field_label=field)
    except ValueError as exc:
        raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc


def result(data):
    if isinstance(data, Decimal):
        return decimal_text(data)
    if isinstance(data, dict):
        return {k: result(v) for k, v in data.items()}
    if isinstance(data, list):
        return [result(v) for v in data]
    return data
