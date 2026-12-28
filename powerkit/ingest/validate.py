"""元数据与 CSV 结构、完整性、数值和问题定位校验。"""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
import hashlib
import io
import re
from typing import Any

from powerkit.ingest import gridcheck, standard
from powerkit.ingest.mapping import parse_period
from powerkit.models import (
    DEMO_MODEL_ID,
    KIND_OPERATION,
    KINDS,
    LABELS,
    MARKETS,
    PRICE_UNITS,
    QUANTITY_UNITS,
    SOURCE_KINDS,
    DatasetMeta,
    ImportResult,
    Issue,
    Observation,
    PARSER_VERSION,
    PowerInputError,
    PowerLimitError,
    canonical_json,
    decimal_text,
)
from powerkit.settings import MAX_CSV_BYTES, MAX_RECORDS
from powerkit.timegrid import (
    SlotError,
    canonical_shanghai_text,
    delivery_midnight,
    parse_aware_datetime,
    parse_decimal_text,
    parse_slot,
    price_to_cny_per_mwh,
    quantity_to_mwh,
    slot_count,
)

_COMMON_REQUIRED = (
    "schema_version",
    "kind",
    "source_kind",
    "source_label",
    "market",
    "portfolio_id",
    "price_point",
    "delivery_date",
    "timezone",
    "interval_min",
    "label",
    "quantity_unit",
    "price_unit",
    "model_id",
    "available_at",
)
_OPTIONAL_FIELDS = ("source_url", "source_version")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_PORTFOLIO_RE = re.compile(r"^[\w\-]{1,64}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _detail(field: str, problem: str, message: str) -> dict[str, str]:
    return {"field": field, "problem": problem, "message": message}


def _preview(text: str, limit: int = 24) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[:limit] + "…"


def validate_meta(raw_meta: Any) -> DatasetMeta:
    if not isinstance(raw_meta, dict):
        raise PowerInputError("元数据必须是 JSON 对象", code="INVALID_META")

    raw_kind = raw_meta.get("kind")
    kind_known = isinstance(raw_kind, str) and raw_kind in KINDS
    if not kind_known:
        raise PowerInputError(
            "元数据校验失败",
            code="INVALID_META",
            details=[_detail("kind", "invalid", "kind 必须为 review_v1、plan_v1、gridcheck_v1 或 gridcheck_v2")],
        )

    kind = str(raw_kind)
    required = list(_COMMON_REQUIRED)
    if kind == "plan_v1":
        required.append("as_of")
    allowed = set(required) | set(_OPTIONAL_FIELDS)

    details: list[dict[str, str]] = []
    missing = sorted(field for field in required if field not in raw_meta)
    extra = sorted(field for field in raw_meta if field not in allowed)
    for field in missing:
        details.append(_detail(field, "missing", f"缺少必填字段 {field}"))
    for field in extra:
        details.append(_detail(field, "extra", f"未声明字段 {field}"))
    if details:
        raise PowerInputError(
            f"元数据校验失败：缺少 {missing or '无'}；多余 {extra or '无'}",
            code="INVALID_META",
            details=details,
            hint="请按 docs/power/DATA_DICTIONARY.md 声明的元数据字段精确填写。",
        )

    def bad(field: str, message: str) -> None:
        details.append(_detail(field, "invalid", message))

    schema_version = raw_meta.get("schema_version")
    if type(schema_version) is not int or schema_version != 1:
        bad("schema_version", "schema_version 必须为整数 1")

    source_kind = raw_meta.get("source_kind")
    if not isinstance(source_kind, str) or source_kind not in SOURCE_KINDS:
        bad("source_kind", f"source_kind 必须为 {' / '.join(SOURCE_KINDS)}")

    market = raw_meta.get("market")
    if not isinstance(market, str) or market not in MARKETS:
        bad("market", f"market 必须为 {' / '.join(MARKETS)}")

    label = raw_meta.get("label")
    if not isinstance(label, str) or label not in LABELS:
        bad("label", f"label 必须为 {' / '.join(LABELS)}")

    quantity_unit = raw_meta.get("quantity_unit")
    if not isinstance(quantity_unit, str) or quantity_unit not in QUANTITY_UNITS:
        bad("quantity_unit", f"quantity_unit 必须为 {' / '.join(QUANTITY_UNITS)}")

    price_unit = raw_meta.get("price_unit")
    if not isinstance(price_unit, str) or price_unit not in PRICE_UNITS:
        bad("price_unit", f"price_unit 必须为 {' / '.join(PRICE_UNITS)}")

    timezone = raw_meta.get("timezone")
    if timezone != "Asia/Shanghai":
        bad("timezone", "timezone 必须为 Asia/Shanghai")

    interval_min = raw_meta.get("interval_min")
    if type(interval_min) is not int or interval_min not in (60, 15):
        bad("interval_min", "interval_min 必须为整数 60 或 15")

    delivery_date = raw_meta.get("delivery_date")
    delivery_ok = False
    if isinstance(delivery_date, str) and _DATE_RE.fullmatch(delivery_date):
        try:
            date.fromisoformat(delivery_date)
            delivery_ok = True
        except ValueError:
            delivery_ok = False
    if not delivery_ok:
        bad("delivery_date", "delivery_date 必须为有效的 YYYY-MM-DD 日期")

    source_label = raw_meta.get("source_label")
    source_label_value = ""
    if not isinstance(source_label, str):
        bad("source_label", "source_label 必须为非空文本")
    else:
        source_label_value = source_label.strip()
        if (
            not source_label_value
            or len(source_label_value) > 200
            or _CONTROL_RE.search(source_label_value)
        ):
            bad("source_label", "source_label 必须为 1–200 个字符且不含控制字符")

    portfolio_id = raw_meta.get("portfolio_id")
    portfolio_value = ""
    if not isinstance(portfolio_id, str):
        bad("portfolio_id", "portfolio_id 必须为脱敏代号")
    else:
        portfolio_value = portfolio_id.strip()
        if not _PORTFOLIO_RE.fullmatch(portfolio_value):
            bad("portfolio_id", "portfolio_id 必须是 1–64 位字母、数字、下划线或连字符")

    price_point = raw_meta.get("price_point")
    price_point_value = ""
    if not isinstance(price_point, str):
        bad("price_point", "price_point 必须为非空文本")
    else:
        price_point_value = price_point.strip()
        if (
            not price_point_value
            or len(price_point_value) > 120
            or _CONTROL_RE.search(price_point_value)
        ):
            bad("price_point", "price_point 必须为 1–120 个字符且不含控制字符")

    model_id = raw_meta.get("model_id")
    expected_model = (
        gridcheck.GRIDCHECK_MODEL_ID if kind in ("gridcheck_v1", "gridcheck_v2") else DEMO_MODEL_ID
    )
    if not isinstance(model_id, str) or model_id != expected_model:
        bad("model_id", f"{kind} 的 model_id 必须为 {expected_model}")

    available_raw = raw_meta.get("available_at")
    available_text = ""
    available_dt = None
    try:
        available_dt = parse_aware_datetime(available_raw, field_label="available_at")
        available_text = canonical_shanghai_text(available_dt)
    except ValueError as exc:
        bad("available_at", str(exc))

    as_of_text: str | None = None
    as_of_dt = None
    if kind == "plan_v1":
        as_of_raw = raw_meta.get("as_of")
        try:
            as_of_dt = parse_aware_datetime(as_of_raw, field_label="as_of")
            as_of_text = canonical_shanghai_text(as_of_dt)
        except ValueError as exc:
            bad("as_of", str(exc))

    optional_values: dict[str, str | None] = {"source_url": None, "source_version": None}
    for field in _OPTIONAL_FIELDS:
        if field not in raw_meta:
            continue
        value = raw_meta.get(field)
        if not isinstance(value, str) or not value.strip():
            bad(field, f"{field} 必须为非空文本")
            continue
        cleaned = value.strip()
        limit = 2000 if field == "source_url" else 120
        if len(cleaned) > limit or _CONTROL_RE.search(cleaned):
            bad(field, f"{field} 长度不得超过 {limit} 且不能含控制字符")
            continue
        if field == "source_url" and not re.match(r"^https?://", cleaned):
            bad(field, "source_url 必须为 http:// 或 https:// 开头的地址")
            continue
        optional_values[field] = cleaned

    if source_kind == "public_file":
        for field in _OPTIONAL_FIELDS:
            if field not in raw_meta or optional_values[field] is None:
                if not any(item["field"] == field for item in details):
                    details.append(
                        _detail(field, "missing", f"公开资料需附 {field}")
                    )

    if kind in ("gridcheck_v1", "gridcheck_v2"):
        if price_point_value and price_point_value != gridcheck.GRIDCHECK_PRICE_POINT:
            bad("price_point", f"{kind} 的 price_point 必须为 by_node")
        if type(interval_min) is int and interval_min != 15:
            bad("interval_min", f"{kind} 仅支持 15 分钟粒度")
    if kind == "gridcheck_v1":
        if isinstance(label, str) and label != "end":
            bad("label", "gridcheck_v1 仅支持终点标签 end")
        if isinstance(quantity_unit, str) and quantity_unit != "MW":
            bad("quantity_unit", "gridcheck_v1 的 quantity_unit 必须为 MW")
        if isinstance(price_unit, str) and price_unit != "CNY/MWh":
            bad("price_unit", "gridcheck_v1 的 price_unit 必须为 CNY/MWh")

    if details:
        raise PowerInputError(
            "元数据校验失败，请检查字段取值",
            code="INVALID_META",
            details=details,
            hint="请按 docs/power/DATA_DICTIONARY.md 声明的枚举和格式填写。",
        )

    meta = DatasetMeta(
        schema_version=1,
        kind=kind,
        source_kind=str(source_kind),
        source_label=source_label_value,
        market=str(market),
        portfolio_id=portfolio_value,
        price_point=price_point_value,
        delivery_date=str(delivery_date),
        timezone="Asia/Shanghai",
        interval_min=int(interval_min),
        label=str(label),
        quantity_unit=str(quantity_unit),
        price_unit=str(price_unit),
        model_id=str(model_id),
        available_at=available_text,
        as_of=as_of_text,
        source_url=optional_values["source_url"],
        source_version=optional_values["source_version"],
    )

    if kind == "plan_v1":
        limit = delivery_midnight(meta.delivery_date)
        assert available_dt is not None and as_of_dt is not None
        if not (available_dt <= as_of_dt < limit):
            raise PowerInputError(
                "计划数据不满足事前时间约束",
                code="LOOKAHEAD",
                details=[
                    {
                        "field": "as_of",
                        "problem": "lookahead",
                        "message": "需满足 available_at ≤ as_of < 交付日当地零点",
                        "available_at": meta.available_at,
                        "as_of": meta.as_of,
                        "delivery_date": meta.delivery_date,
                    }
                ],
                hint="请使用交付日前可获得的预测与假设数据；不能接收实际量、实时价或事后修订。",
            )
    return meta


def _validate_header(header: list[str], expected: tuple[str, ...], kind: str) -> None:
    if not header:
        raise PowerInputError("CSV 缺少表头", code="INVALID_CSV")
    seen: set[str] = set()
    duplicates: list[str] = []
    for name in header:
        if name in seen and name not in duplicates:
            duplicates.append(name)
        seen.add(name)
    if duplicates:
        raise PowerInputError(
            "CSV 表头存在重复列名",
            code="INVALID_CSV",
            details=[{"problem": "duplicate", "columns": duplicates}],
        )
    if tuple(header) == expected:
        return
    missing = [name for name in expected if name not in header]
    extra = [name for name in header if name not in expected]
    if not missing and not extra:
        details = [
            {
                "problem": "order",
                "expected": list(expected),
                "actual": list(header),
            }
        ]
        message = f"{kind} 表头列顺序必须与标准一致"
    else:
        details = [
            {"problem": "missing", "columns": missing},
            {"problem": "extra", "columns": extra},
        ]
        message = f"{kind} 表头不一致：缺少 {missing}，多余 {extra}"
    raise PowerInputError(
        message,
        code="INVALID_CSV",
        details=details,
        hint=f"标准表头为 {','.join(expected)}；不接受未声明列、重复列或列顺序变化。",
    )


def _validate_standard_row(
    start_line: int,
    raw: dict[str, str],
    meta: DatasetMeta,
    presence: dict[tuple[str, int], list[int]],
    row_issues: list[Issue],
) -> Observation:
    series_id = meta.price_point
    slot_raw = raw["slot"]
    try:
        slot = parse_slot(slot_raw, meta.label, meta.interval_min)
    except SlotError as exc:
        row_issues.append(
            Issue(
                "BAD_SLOT",
                "error",
                series_id,
                None,
                (start_line,),
                "slot",
                f"第 {start_line} 行时段“{_preview(slot_raw)}”无法识别：{exc}",
                "请按索引或对齐的 HH:MM 填写时段；非法时段不占用合法格。",
            )
        )
        return Observation(start_line, series_id, None, raw, None)

    presence.setdefault((series_id, slot), []).append(start_line)
    q_fields, p_fields = standard.fields_for(meta.kind)
    normalized: dict[str, Any] = {"slot": slot}

    for field in standard.columns_for(meta.kind)[1:]:
        value_text = raw[field]
        try:
            parsed = parse_decimal_text(value_text, field_label=field)
        except ValueError as exc:
            row_issues.append(
                Issue(
                    "BAD_NUMBER",
                    "error",
                    series_id,
                    slot,
                    (start_line,),
                    field,
                    f"第 {start_line} 行 {field}：{exc}",
                    "请重填为最多 10 位整数、6 位小数的十进制数，不要带单位、千分位或科学计数法。",
                )
            )
            normalized[field] = None
            continue

        if field in q_fields:
            if parsed < 0:
                row_issues.append(
                    Issue(
                        "NEGATIVE_TOTAL",
                        "error",
                        series_id,
                        slot,
                        (start_line,),
                        field,
                        f"第 {start_line} 行 {field} 为负值（{decimal_text(parsed)}），电量或功率不得为负",
                        "请核对源数据，输入总量须非负；价格才允许零值和负值。",
                    )
                )
                normalized[field] = None
                continue
            converted = quantity_to_mwh(parsed, meta.quantity_unit, meta.interval_min)
            normalized[field] = decimal_text(converted)
            if parsed == 0:
                row_issues.append(
                    Issue(
                        "ZERO_VALUE",
                        "info",
                        series_id,
                        slot,
                        (start_line,),
                        field,
                        f"第 {start_line} 行 {field} 为零值，已保留",
                        "零值已保留；请确认该时段确实为零。",
                    )
                )
        else:
            converted = price_to_cny_per_mwh(parsed, meta.price_unit)
            normalized[field] = decimal_text(converted)
            if parsed == 0:
                row_issues.append(
                    Issue(
                        "ZERO_VALUE",
                        "info",
                        series_id,
                        slot,
                        (start_line,),
                        field,
                        f"第 {start_line} 行 {field} 为零价，已保留",
                        "零价已保留；请确认价格口径。",
                    )
                )
            elif parsed < 0:
                row_issues.append(
                    Issue(
                        "NEGATIVE_PRICE",
                        "info",
                        series_id,
                        slot,
                        (start_line,),
                        field,
                        f"第 {start_line} 行 {field} 为负价（{decimal_text(parsed)}），已保留",
                        "负价已保留并参与计算；请确认源文件实际值。",
                    )
                )

    return Observation(start_line, series_id, slot, raw, normalized)


def validate_gridcheck_row(
    start_line: int,
    raw: dict[str, str],
    meta: DatasetMeta,
    presence: dict[tuple[str, int], list[int]],
    row_issues: list[Issue],
) -> Observation:
    node_raw = raw[gridcheck.GRIDCHECK_NODE_FIELD]
    node = node_raw.strip()
    if not node or len(node) > 128 or _CONTROL_RE.search(node):
        row_issues.append(
            Issue(
                "BAD_TEXT",
                "error",
                None,
                None,
                (start_line,),
                gridcheck.GRIDCHECK_NODE_FIELD,
                f"第 {start_line} 行节点名称为空或无效",
                "请填写非空节点名称，且不超过 128 个字符。",
            )
        )
        return Observation(start_line, None, None, raw, None)

    series_id = node
    date_raw = raw[gridcheck.GRIDCHECK_DATE_FIELD].strip()
    date_ok = False
    parsed_date: date | None = None
    if _DATE_RE.fullmatch(date_raw):
        try:
            parsed_date = date.fromisoformat(date_raw)
            date_ok = True
        except ValueError:
            date_ok = False
    if not date_ok or parsed_date is None:
        row_issues.append(
            Issue(
                "BAD_DATE",
                "error",
                series_id,
                None,
                (start_line,),
                gridcheck.GRIDCHECK_DATE_FIELD,
                f"第 {start_line} 行交易日期“{_preview(date_raw)}”无效",
                "交易日期须为有效的 YYYY-MM-DD 日期，并与元数据交付日一致。",
            )
        )
        date_ok = False
    elif parsed_date.isoformat() != meta.delivery_date:
        row_issues.append(
            Issue(
                "MIXED_SCOPE",
                "error",
                series_id,
                None,
                (start_line,),
                gridcheck.GRIDCHECK_DATE_FIELD,
                f"第 {start_line} 行交易日期 {parsed_date.isoformat()} 与元数据交付日 {meta.delivery_date} 不一致",
                "同一批次只接受元数据声明的交付日；请按日拆分文件后重新导入。",
            )
        )
        date_ok = False

    slot_raw = raw[gridcheck.GRIDCHECK_SLOT_FIELD]
    slot: int | None = None
    slot_ok = False
    try:
        parser = parse_period if meta.kind == "gridcheck_v2" else parse_slot
        slot = parser(slot_raw, meta.label, meta.interval_min)
        slot_ok = True
    except SlotError as exc:
        row_issues.append(
            Issue(
                "BAD_SLOT",
                "error",
                series_id,
                None,
                (start_line,),
                gridcheck.GRIDCHECK_SLOT_FIELD,
                f"第 {start_line} 行时段“{_preview(slot_raw)}”无法识别：{exc}",
                ("请检查时段编号、时间标签方向及 15 分钟对齐。"
                 if meta.kind == "gridcheck_v2" else
                 "时段须为对齐到 15 分钟的终点标签（00:15–24:00）；非法时段不占用合法格。"),
            )
        )

    normalized: dict[str, Any] = {"node": node, "slot": slot}
    q_field = gridcheck.GRIDCHECK_Q_FIELD
    p_field = gridcheck.GRIDCHECK_P_FIELD
    energy_mwh: Decimal | None = None
    avg_load_mw: Decimal | None = None

    try:
        parsed_q = parse_decimal_text(raw[q_field], field_label=q_field)
    except ValueError as exc:
        row_issues.append(
            Issue(
                "BAD_NUMBER",
                "error",
                series_id,
                slot,
                (start_line,),
                q_field,
                f"第 {start_line} 行 {q_field}：{exc}"
                + (raw[q_field] if raw[q_field].startswith(("[公式未计算]", "[Excel错误 ")) else ""),
                "请重填为最多 10 位整数、6 位小数的十进制数，不要带单位、千分位或科学计数法。",
            )
        )
        normalized["energy_mwh"] = None
        normalized["avg_load_mw"] = None
    else:
        if parsed_q < 0:
            row_issues.append(
                Issue(
                    "NEGATIVE_TOTAL",
                    "error",
                    series_id,
                    slot,
                    (start_line,),
                    q_field,
                    f"第 {start_line} 行 {q_field} 为负值（{decimal_text(parsed_q)}），平均负荷不得为负",
                    "请核对源数据，平均负荷须非负。",
                )
            )
            normalized["energy_mwh"] = None
            normalized["avg_load_mw"] = None
        else:
            energy_mwh = quantity_to_mwh(parsed_q, meta.quantity_unit, meta.interval_min)
            avg_load_mw = energy_mwh * Decimal(60) / Decimal(meta.interval_min)
            normalized["energy_mwh"] = decimal_text(energy_mwh)
            normalized["avg_load_mw"] = decimal_text(avg_load_mw)
            if parsed_q == 0:
                row_issues.append(
                    Issue(
                        "ZERO_VALUE",
                        "info",
                        series_id,
                        slot,
                        (start_line,),
                        q_field,
                        f"第 {start_line} 行 {q_field} 为零值，已保留",
                        "零负荷已保留；请确认该时段确实为零。",
                    )
                )

    try:
        parsed_p = parse_decimal_text(raw[p_field], field_label=p_field)
    except ValueError as exc:
        row_issues.append(
            Issue(
                "BAD_NUMBER",
                "error",
                series_id,
                slot,
                (start_line,),
                p_field,
                f"第 {start_line} 行 {p_field}：{exc}"
                + (raw[p_field] if raw[p_field].startswith(("[公式未计算]", "[Excel错误 ")) else ""),
                "请重填为最多 10 位整数、6 位小数的十进制数，不要带单位、千分位或科学计数法。",
            )
        )
        normalized["price"] = None
    else:
        price = price_to_cny_per_mwh(parsed_p, meta.price_unit)
        normalized["price"] = decimal_text(price)
        if parsed_p == 0:
            row_issues.append(
                Issue(
                    "ZERO_VALUE",
                    "info",
                    series_id,
                    slot,
                    (start_line,),
                    p_field,
                    f"第 {start_line} 行 {p_field} 为零价，已保留",
                    "零价已保留；请确认价格口径。",
                )
            )
        elif parsed_p < 0:
            row_issues.append(
                Issue(
                    "NEGATIVE_PRICE",
                    "info",
                    series_id,
                    slot,
                    (start_line,),
                    p_field,
                    f"第 {start_line} 行 {p_field} 为负价（{decimal_text(parsed_p)}），已保留",
                    "负价已保留并参与计算；请确认源文件实际值。",
                )
            )

    if date_ok and slot_ok and slot is not None:
        presence.setdefault((series_id, slot), []).append(start_line)
    return Observation(start_line, series_id, slot, raw, normalized)


def validate_import(raw_meta: Any, csv_text: Any) -> ImportResult:
    meta = validate_meta(raw_meta)
    if meta.kind == "gridcheck_v2":
        raise PowerInputError("gridcheck_v2 请使用 ingest-table", code="INVALID_META")
    if not isinstance(csv_text, str):
        raise PowerInputError("CSV 内容必须是文本", code="INVALID_CSV")
    try:
        raw_bytes = csv_text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PowerInputError("CSV 内容不是有效的 UTF-8 文本", code="INVALID_CSV") from exc
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise PowerLimitError(
            f"CSV 文件超过 {MAX_CSV_BYTES // (1024 * 1024)} MiB 上限",
            code="LIMIT_EXCEEDED",
        )

    digest_text = csv_text
    if digest_text.startswith("\ufeff"):
        digest_text = digest_text[1:]
    digest_text = digest_text.replace("\r\n", "\n").replace("\r", "\n")
    source_digest = hashlib.sha256(digest_text.encode("utf-8")).hexdigest()

    expected = (
        gridcheck.GRIDCHECK_COLUMNS
        if meta.kind == "gridcheck_v1"
        else standard.columns_for(meta.kind)
    )
    reader = csv.reader(
        io.StringIO(digest_text, newline=""),
        delimiter=",",
        quotechar='"',
        doublequote=True,
        strict=True,
        skipinitialspace=False,
    )
    try:
        header = next(reader)
    except StopIteration as exc:
        raise PowerInputError("CSV 为空，缺少表头", code="INVALID_CSV") from exc
    except csv.Error as exc:
        raise PowerInputError(
            "CSV 引号或字段格式错误", code="INVALID_CSV"
        ) from exc
    _validate_header(header, expected, meta.kind)

    observations: list[Observation] = []
    row_issues: list[Issue] = []
    presence: dict[tuple[str, int], list[int]] = {}
    series_ids: list[str] = []
    seen_series: set[str] = set()

    def register_series(series_id: str) -> None:
        if series_id not in seen_series:
            seen_series.add(series_id)
            series_ids.append(series_id)

    if meta.kind != "gridcheck_v1":
        register_series(meta.price_point)

    row_count = 0
    prev_line = reader.line_num
    while True:
        start_line = prev_line + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            raise PowerInputError(
                "CSV 引号或字段格式错误",
                code="INVALID_CSV",
                details=[{"row": start_line}],
                hint="请检查未闭合的引号或引号后的多余字符，保持严格 CSV 格式。",
            ) from exc
        prev_line = reader.line_num
        row_count += 1
        if row_count > MAX_RECORDS:
            raise PowerLimitError(
                f"数据记录超过 {MAX_RECORDS} 条上限", code="LIMIT_EXCEEDED"
            )

        if len(row) != len(expected):
            series_id = None if meta.kind == "gridcheck_v1" else meta.price_point
            row_issues.append(
                Issue(
                    "BAD_ROW",
                    "error",
                    series_id,
                    None,
                    (start_line,),
                    None,
                    f"第 {start_line} 行列数为 {len(row)}，应为 {len(expected)}",
                    "请检查逗号、引号与缺失字段；修正后重新导入。",
                )
            )
            observations.append(
                Observation(start_line, series_id, None, {"__row__": row}, None)
            )
            continue

        raw = dict(zip(header, row))
        if meta.kind == "gridcheck_v1":
            if node_raw := raw[gridcheck.GRIDCHECK_NODE_FIELD].strip():
                if (
                    len(node_raw) <= 128
                    and not _CONTROL_RE.search(node_raw)
                    and node_raw not in seen_series
                ):
                    register_series(node_raw)
            observation = validate_gridcheck_row(
                start_line, raw, meta, presence, row_issues
            )
        else:
            observation = _validate_standard_row(
                start_line, raw, meta, presence, row_issues
            )
        observations.append(observation)

    if row_count == 0:
        row_issues.append(
            Issue(
                "EMPTY_DATA",
                "error",
                meta.price_point if meta.kind != "gridcheck_v1" else None,
                None,
                (),
                None,
                "CSV 只有表头，没有数据记录",
                "请导入包含至少一条数据记录的 CSV。",
            )
        )

    return finish_import(meta, source_digest, observations, row_issues, presence, series_ids)


def finish_import(
    meta: DatasetMeta,
    source_digest: str,
    observations: list[Observation],
    row_issues: list[Issue],
    presence: dict[tuple[str, int], list[int]],
    series_ids: list[str],
    parser_version: str = PARSER_VERSION,
) -> ImportResult:
    row_count = len(observations)
    series_order = {series_id: index for index, series_id in enumerate(series_ids)}
    for (series_id, slot), rows in sorted(
        presence.items(), key=lambda item: (series_order.get(item[0][0], 0), item[0][1])
    ):
        if len(rows) > 1:
            row_text = ", ".join(str(row) for row in rows)
            row_issues.append(
                Issue(
                    "DUPLICATE_SLOT",
                    "error",
                    series_id,
                    slot,
                    tuple(rows),
                    "slot",
                    f"{series_id} 第 {slot} 时段重复出现 {len(rows)} 行（源行 {row_text}）",
                    "同一日期、节点、时段只能保留一行；即使金额一致也不会自动删除，请修正后重新导入。",
                )
            )

    if row_count > 0:
        total_slots = slot_count(meta.interval_min)
        for series_id in series_ids:
            for slot in range(1, total_slots + 1):
                if (series_id, slot) not in presence:
                    row_issues.append(
                        Issue(
                            "MISSING_SLOT",
                            "error",
                            series_id,
                            slot,
                            (),
                            "slot",
                            f"{series_id} 缺少第 {slot} 时段记录",
                            "请补齐缺失时段后重新导入；不会自动补零、插值或沿用上一批次。",
                        )
                    )

    issues = tuple(row_issues)
    status = (
        "invalid"
        if any(issue.severity == "error" for issue in issues)
        else "valid"
    )
    canonical_meta = canonical_json(meta.to_dict())
    fingerprint = hashlib.sha256(
        f"{source_digest}\n{canonical_meta}\n{parser_version}".encode("utf-8")
    ).hexdigest()
    allowed_operations = (KIND_OPERATION[meta.kind],) if status == "valid" else ()
    return ImportResult(
        meta=meta,
        source_digest=source_digest,
        fingerprint=fingerprint,
        parser_version=parser_version,
        status=status,
        row_count=row_count,
        observations=tuple(observations),
        issues=issues,
        series_ids=tuple(series_ids),
        allowed_operations=allowed_operations,
    )
