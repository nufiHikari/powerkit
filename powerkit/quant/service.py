"""CLI 和 Web 共用的行情输入选择与计算入口。"""

from __future__ import annotations

from typing import Any

from powerkit.inputs import require_fields
from powerkit.models import PowerInputError, PowerLimitError, PowerNotFoundError
from powerkit.quant.fields import BACKTEST_FIELDS, QUERY_FIELDS, STORAGE_FIELDS, STORE_STORAGE_FIELDS
from powerkit.settings import MAX_TABLE_CELLS, MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, Settings


def _query(settings, payload):
    if not all(payload.get(k) for k in QUERY_FIELDS):
        raise PowerInputError("从库读取需同时提供 province、start_date、end_date", code="INVALID_PARAMS")
    from powerkit.datasource.store import MarketDataStore

    path = settings.home / "market_data.sqlite3"
    if not path.is_file():
        raise PowerNotFoundError("本机行情库尚无数据，请先导入行情或直接选择电价表")
    store = MarketDataStore(path)
    return (store, *(payload[k] for k in QUERY_FIELDS))


def _frame(records):
    if not isinstance(records, list) or not records or not all(isinstance(r, dict) for r in records):
        raise PowerInputError("records 必须为非空记录对象数组", code="INVALID_PARAMS")
    if len(records) > MAX_TABLE_ROWS:
        raise PowerLimitError("单次行情分析最多支持 150000 点")
    # 稀疏 JSON 可能每行都有不同字段，先约束展开后的行列规模再分配矩阵。
    columns = set()
    for row in records:
        columns.update(row)
        if len(columns) > MAX_TABLE_COLUMNS or len(columns) * len(records) > MAX_TABLE_CELLS:
            raise PowerLimitError("行情表最多支持 256 列和 800 万个单元格")
        if any(isinstance(value, (list, dict)) for value in row.values()):
            raise PowerInputError("行情表的单元格不可包含数组或对象", code="INVALID_PARAMS")
    import pandas as pd

    # pandas 2.x 建表时会尝试把整列转成 float，可能在字段检查前溢出或丢失精度。
    try:
        return pd.DataFrame(records, dtype=object)
    except (ValueError, TypeError, OverflowError) as exc:
        raise PowerInputError("行情记录格式或数值范围无效", code="INVALID_PARAMS") from exc


def storage_analysis(settings: Settings, payload: dict[str, Any]):
    from powerkit.quant.storage_economics import (
        analyze_storage_economics,
        analyze_storage_frame,
        analyze_storage_from_store,
    )

    require_fields(payload, (*STORAGE_FIELDS, *STORE_STORAGE_FIELDS), "储能参数")
    if "records" in payload:
        if any(k in payload for k in (*QUERY_FIELDS, "source_id")):
            raise PowerInputError("records 和库内查询参数不可混用", code="INVALID_PARAMS")
        options = {k: v for k, v in payload.items() if k != "records"}
        return analyze_storage_frame(_frame(payload["records"]), **options)
    if not any(k in payload for k in STORE_STORAGE_FIELDS):
        return analyze_storage_economics(payload)
    options = {k: v for k, v in payload.items() if k not in QUERY_FIELDS}
    return analyze_storage_from_store(*_query(settings, payload), **options)


def price_backtest(settings: Settings, payload: dict[str, Any]):
    from powerkit.quant.price_forecast import backtest_prices_from_store, rolling_price_backtest

    require_fields(payload, BACKTEST_FIELDS, "回测参数")
    options = {k: v for k, v in payload.items() if k not in (*QUERY_FIELDS, "records")}
    if "records" not in payload:
        return backtest_prices_from_store(*_query(settings, payload), **options)
    if any(k in payload for k in (*QUERY_FIELDS, "spot_source_id", "station_tag")):
        raise PowerInputError("records 和库内查询参数不可混用", code="INVALID_PARAMS")
    return rolling_price_backtest(_frame(payload["records"]), **options)
