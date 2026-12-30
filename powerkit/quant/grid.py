"""行情研究使用同一条完整、单来源的 24/96 点时间轴。"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from decimal import localcontext

import numpy as np
import pandas as pd

from powerkit.datasource.base import validate_date_range
from powerkit.datasource.columns import MARKET_HEADERS, clean_header_key, price_multiplier
from powerkit.datasource.profiles import normalize_province
from powerkit.inputs import decimal_value, text_value
from powerkit.models import PowerInputError, PowerLimitError, PowerNotFoundError
from powerkit.settings import MAX_TABLE_ROWS as MAX_POINTS


def validate_query(province, start_date, end_date, **selectors):
    try:
        start, end = validate_date_range(start_date, end_date)
        code = normalize_province(province)
    except ValueError as exc:
        raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc
    for field, value in selectors.items():
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise PowerInputError(f"{field} 必须为非空字符串", code="INVALID_PARAMS")
    return code, start.isoformat(), end.isoformat()


def check_coverage(frame: pd.DataFrame, province: str, start: str, end: str) -> None:
    if frame.empty:
        raise PowerNotFoundError(f"未找到 {province} {start} 至 {end} 的现货电价记录")
    dates = frame["trade_date"]
    if dates.min() != start or dates.max() != end:
        raise PowerInputError(
            f"查询范围为 {start} 至 {end}，行情仅覆盖 {dates.min()} 至 {dates.max()}",
            code="INCOMPLETE_GRID",
        )


def coerce_numbers(values, column):
    try:
        return pd.to_numeric(values, errors="coerce").astype(float)
    except (OverflowError, ValueError, TypeError) as exc:
        raise PowerInputError(f"{column} 存在无法表示的数值", code="INVALID_PARAMS") from exc


def numeric_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if not isinstance(column, str) or not column or column not in frame.columns:
        raise PowerInputError(f"缺少数值列 {column!r}", code="INVALID_PARAMS")
    values = frame[column]
    if values.map(lambda v: isinstance(v, (bool, np.bool_))).any():
        raise PowerInputError(f"{column} 不接受布尔值", code="INVALID_PARAMS")
    parsed = coerce_numbers(values, column)
    invalid = ~np.isfinite(parsed)
    if invalid.any():
        row = int(np.argmax(invalid.to_numpy()))
        raise PowerInputError(
            f"{column} 第 {row + 1} 条记录缺失或非有限数，请先清洗",
            code="INVALID_PARAMS",
        )
    return parsed


def market_source(work, date_col, slots):
    """将表的时间轴与实际被选中的来源写进报告，保留推断时段的依据。"""
    return {
        "province": str(work["province"].iloc[0]) if "province" in work else None,
        "source_id": str(work["source_id"].iloc[0]) if "source_id" in work else None,
        "start_date": work[date_col].iloc[0],
        "end_date": work[date_col].iloc[-1],
        "row_count": len(work),
        "slots_per_day": slots,
        "time_basis": work.attrs["time_basis"],
        "time_label": work.attrs["time_label"],
        "column_mapping": work.attrs["column_mapping"],
        "scaled_from_kwh": work.attrs["scaled_from_kwh"],
    }


def canonical_column(work, name):
    """同一列的中英文名等价，不能借别名将实际电价用作预测。"""
    for key, original in work.attrs["column_mapping"].items():
        if original == name:
            return key
    return name


def mark_store_source(report, frame):
    """同一查询在下载前可能被重新入库，用数据版本避免导出另一批行情。"""
    digest = hashlib.sha256(repr(tuple(frame.columns)).encode())
    digest.update(pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes())
    report["source"]["data_version"] = digest.hexdigest()
    return report


def _market_columns(work):
    """保留原列供显式参数引用，同时为常用表头建立标准列。"""
    mapping, scaled = {}, []
    for name in list(work.columns):
        field = MARKET_HEADERS.get(clean_header_key(name))
        if field is None:
            continue
        text_value(name, "行情表头", required=True, limit=256)
        values = work[name]
        if field in ("timestamp", "point_id") and name in ("时间", "时段"):
            if values.astype("string").str.match(r"^\s*[0-9]{1,2}:").all():
                field = "time"
        if field in mapping:
            raise PowerInputError(
                f"{mapping[field]} 和 {name} 重复指向 {field}，请先确认保留哪一列",
                code="INVALID_PARAMS",
            )
        mapping[field] = name
        if field in ("da_price", "rt_price", "forecast_price"):
            try:
                factor = price_multiplier(name)
            except ValueError as exc:
                raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc
            if factor == 1000:
                with localcontext() as ctx:
                    ctx.prec = 64
                    values = values.map(lambda v: decimal_value(v, name) * 1000, na_action="ignore")
                work[name] = values
                scaled.append(name)
        if field == "baseline_load_mw" and "(" in name.replace("（", "("):
            if not name.lower().replace(" ", "").endswith(("(mw)", "（mw）", "(兆瓦)", "（兆瓦）")):
                raise PowerInputError("基线负荷的单位必须为 MW", code="INVALID_PARAMS")
        if field != name:
            work[field] = values
    work.attrs["column_mapping"] = {k: v for k, v in mapping.items() if k != v}
    work.attrs["scaled_from_kwh"] = scaled
    return mapping


def _clock_slots(work, column, dates, slots):
    """完整序列包含 24:00 时按终点解释。起止混用会产生越界或冲突。"""
    text = work[column].astype("string").str.strip()
    if column == "timestamp":
        text = text.str.replace(r"\+08:?00$", "", regex=True)
        day, clock = text.str[:10], text.str[11:]
        if not text.str[10].isin((" ", "T")).all():
            raise PowerInputError("时间戳与交易日不符", code="INCOMPLETE_GRID")
        different = day != dates
        if different.any():
            next_day = dates[different].map(
                lambda d: (
                    (date.fromisoformat(d) + timedelta(days=1)).isoformat() if d != "9999-12-31" else ""
                )
            )
            if (
                not (day[different] == next_day).all()
                or not clock[different]
                .str.fullmatch(
                    r"00:00(?::00(?:\.0+)?)?",
                    na=False,
                )
                .all()
            ):
                raise PowerInputError("时间戳与交易日不符", code="INCOMPLETE_GRID")
            clock = clock.mask(different, "24:00")
        text = clock
    if not text.str.fullmatch(
        r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::00(?:\.0+)?)?|24:00(?::00(?:\.0+)?)?", na=False
    ).all():
        raise PowerInputError(f"{column} 须为有效本地时刻，秒数应为零", code="INCOMPLETE_GRID")
    parts = text.str.split(":", n=2, expand=True)
    minutes = parts[0].astype(int) * 60 + parts[1].astype(int)
    interval = 1440 // slots
    if (minutes % interval).any():
        raise PowerInputError(f"{column} 未对齐到 {interval} 分钟", code="INCOMPLETE_GRID")
    end = (minutes == 1440).any()
    if end and (minutes == 0).any():
        raise PowerInputError("电价表混用时段起点与终点，请统一时间标签", code="INCOMPLETE_GRID")
    return minutes // interval + (0 if end else 1), "end" if end else "start"


def normalize_grid(
    df: pd.DataFrame,
    *,
    date_col: str = "trade_date",
    slot_col: str = "point_id",
) -> tuple[pd.DataFrame, int]:
    if not isinstance(df, pd.DataFrame) or df.empty:
        raise PowerInputError("输入电价数据为空", code="INVALID_PARAMS")
    if len(df) > MAX_POINTS:
        raise PowerLimitError("单次行情分析最多支持 150000 点")
    if df.columns.has_duplicates:
        raise PowerInputError("输入数据存在重名列", code="INVALID_PARAMS")
    work = df.reset_index(drop=True).copy()
    mapping = _market_columns(work)
    if date_col == "trade_date" and date_col not in work and "timestamp" in work:
        work[date_col] = work["timestamp"].astype("string").str.strip().str[:10]
    if date_col not in work:
        raise PowerInputError(f"缺少日期列 {date_col!r}", code="INVALID_PARAMS")
    for key in ("province", "source_id"):
        if key in work:
            values = work[key].astype("string").str.strip()
            if values.isna().any():
                raise PowerInputError(f"{key} 包含空值", code="INVALID_PARAMS")
            work[key] = values
            choices = values.unique()
            if len(choices) != 1:
                raise PowerInputError(
                    f"请指定单一 {key}，当前包含 {', '.join(sorted(choices)[:8])}",
                    code="AMBIGUOUS_SOURCE",
                )
            text_value(choices[0], key, required=True)

    # Excel 的纯日期单元格常由读取器转换成带午夜时刻的 ISO 日期时间。
    dates = (
        work[date_col]
        .astype("string")
        .str.strip()
        .str.replace(
            r"[T ]00:00:00(?:\.0+)?$",
            "",
            regex=True,
        )
    )
    days = pd.to_datetime(dates, format="%Y-%m-%d", errors="coerce")
    if days.isna().any() or not dates.str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}").all():
        raise PowerInputError(f"{date_col} 须为有效的 YYYY-MM-DD 日期", code="INVALID_PARAMS")
    work[date_col] = dates
    counts = work.groupby(date_col, sort=True).size()
    slots = int(counts.iloc[0])
    bad_counts = counts[(counts != slots) | ~counts.isin((24, 96))]
    if not bad_counts.empty:
        raise PowerInputError(
            f"{bad_counts.index[0]} 有 {bad_counts.iloc[0]} 条记录，要求每天完整且统一为 24 或 96 点",
            code="INCOMPLETE_GRID",
        )
    previous = None
    for day in counts.index:
        current = date.fromisoformat(day)
        if previous and (current - previous).days != 1:
            raise PowerInputError(
                f"行情缺少 {previous + timedelta(days=1)}，请补齐连续交易日",
                code="INCOMPLETE_GRID",
            )
        previous = current

    if slot_col not in work and slot_col != "point_id":
        raise PowerInputError(f"缺少指定的时段列 {slot_col!r}", code="INVALID_PARAMS")
    basis = mapping.get(slot_col, slot_col)
    label = None
    has_slot = slot_col in work
    if has_slot:
        points = numeric_series(work, slot_col)
        if (points % 1 != 0).any() or not points.between(1, 96).all():
            raise PowerInputError(f"{slot_col} 须为 1–96 的整数", code="INVALID_PARAMS")
        work[slot_col] = points.astype(int)

    for column in ("time", "timestamp"):
        if column not in work or column in (slot_col, date_col):
            continue
        time_slots, current_label = _clock_slots(work, column, dates, slots)
        if label is not None and current_label != label:
            raise PowerInputError("时刻与时间戳的起止口径不一致", code="INCOMPLETE_GRID")
        label = current_label
        if (
            has_slot
            and not (work[slot_col] == time_slots).all()
            and not (slots == 24 and (work[slot_col] == 4 * time_slots - 3).all())
        ):
            raise PowerInputError("时间戳与时段编号不一致", code="INCOMPLETE_GRID")
        work[slot_col] = time_slots.astype(int)
        has_slot = True
        basis = mapping[column]
    if not has_slot:
        # 无时间戳、无编号的文件以每个交易日的原始行序为准。
        work[slot_col] = work.groupby(date_col).cumcount() + 1
        basis = "row_order"

    work = work.sort_values([date_col, slot_col]).reset_index(drop=True)
    expected = np.tile(np.arange(1, slots + 1), len(counts))
    points = work[slot_col].to_numpy()
    if slots == 24 and np.array_equal(points, 4 * expected - 3):
        work[slot_col] = expected
    elif not np.array_equal(points, expected):
        index = int(np.argmax(points != expected))
        raise PowerInputError(
            f"{work.at[index, date_col]} 存在缺失、重复或错位时段，预期第 {expected[index]} 点",
            code="INCOMPLETE_GRID",
        )
    work.attrs["time_basis"] = basis
    work.attrs["time_label"] = label
    return work, slots
