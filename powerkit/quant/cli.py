"""行情研究命令。仅执行命令时才加载 pandas 和计算引擎。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from powerkit.inputs import read_json
from powerkit.models import PowerInputError, PowerLimitError
from powerkit.settings import MAX_TABLE_CELLS, MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, Settings


def register(sub: argparse._SubParsersAction) -> None:
    storage = sub.add_parser("quant-storage-analyze", help="储能调度、磨损与收益测算")
    storage.add_argument("--input", help="参数 JSON，直接给出 prices 或配合库内查询使用")
    storage.add_argument("--file", help="直接测算连续 24/96 点 CSV / TSV / XLSX / JSON 电价表")
    storage.add_argument("--price-col")
    storage.add_argument("--forecast-col", help="默认 da_price，传 none 明确按事后上限测算")
    storage.add_argument("--capex-kwh", help="单位能量造价（元/kWh）")
    storage.add_argument("--vat-rate")
    storage.add_argument("--mode", choices=("daily", "horizon"))
    storage.add_argument("--include-periods", action="store_true", default=None)
    storage.set_defaults(handler=_run_storage)

    backtest = sub.add_parser("quant-price-backtest", help="逐日电价滚动回测和储能回放")
    backtest.add_argument("--file", help="CSV / TSV / XLSX / JSON 行情特征文件")
    backtest.add_argument("--station-tag")
    backtest.add_argument("--target-col", default="rt_price")
    backtest.add_argument("--date-col", default="trade_date")
    backtest.add_argument("--slot-col", default="point_id")
    backtest.add_argument("--train-days", type=int, default=14)
    backtest.add_argument("--models", nargs="+")
    backtest.add_argument("--benchmark-model", help="相对 MAE 和 DM 比较基准，默认 lag_1d")
    backtest.add_argument("--ridge-alpha", help="岭回归正则系数")
    backtest.add_argument("--similar-decay", help="相似日权重衰减系数")
    backtest.add_argument("--min-calib-residuals", type=int, help="启用区间预测所需的历史样本外残差点数")
    backtest.add_argument("--exog-cols", nargs="*", help="预测时已知的外生列，传空列表关闭外生变量")
    backtest.add_argument("--include-predictions", action="store_true")
    backtest.add_argument("--storage-model", help="指定回放用的事前模型")
    backtest.add_argument("--storage-input", help="回放用储能参数 JSON，无需电价数组")
    backtest.set_defaults(handler=_run_backtest)

    for parser in (storage, backtest):
        parser.add_argument("--sheet", help="电价表的 Excel 工作表名称")
        parser.add_argument("--header", type=int, default=1, help="表头行号，从 1 开始")
        parser.add_argument("--encoding", default="utf-8-sig", help="电价表文本编码")
        parser.add_argument("--province", help="从本地行情库读取的省份")
        parser.add_argument("--start", help="起始日期 YYYY-MM-DD")
        parser.add_argument("--end", help="结束日期 YYYY-MM-DD")
        parser.add_argument("--source-id", help="同一区间存在多个行情来源时需指定")
        parser.add_argument("--out", help="导出 .xlsx 研究报告")
        parser.add_argument("--overwrite", action="store_true", help="允许替换已有报告")
        parser.add_argument("--json", action="store_true")


def _options(args, *, storage=False):
    keys = {
        "province": args.province,
        "start_date": args.start,
        "end_date": args.end,
        "source_id" if storage else "spot_source_id": args.source_id,
    }
    return {k: v for k, v in keys.items() if v is not None}


def _settings():
    try:
        return Settings.from_env()
    except ValueError as exc:
        raise PowerInputError(str(exc), code="INVALID_CONFIG") from exc


def _output(result, args, render_name):
    if args.out:
        from powerkit.quant.exports import backtest_xlsx, storage_xlsx
        from powerkit.reports import write_business_report

        render = storage_xlsx if render_name == "storage" else backtest_xlsx
        result["out_path"] = write_business_report(
            args.out,
            lambda fmt: render(result),
            formats=("xlsx",),
            overwrite=args.overwrite,
            sources=(args.file, getattr(args, "input", None), getattr(args, "storage_input", None)),
        )
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            sort_keys=args.json,
            indent=None if args.json else 2,
            allow_nan=False,
        )
    )
    return 0


def _read_market(args):
    path = Path(args.file)
    if path.suffix.lower() != ".json":
        from powerkit.ingest.tabular import table_records

        return [
            r
            for _, r in table_records(path, encoding=args.encoding, sheet=args.sheet, header=args.header)
        ]
    if args.sheet is not None or args.header != 1:
        raise PowerInputError("JSON 不支持工作表或表头行参数", code="INVALID_PARAMS")
    data = read_json(path, encoding=args.encoding)
    if isinstance(data, dict) and "records" in data:
        return data["records"]
    if isinstance(data, dict):
        # 兼容按列保存的 JSON 表格。避免把稀疏对象当成全量宽表。
        if len(data) > MAX_TABLE_COLUMNS or not all(isinstance(v, (list, dict)) for v in data.values()):
            raise PowerInputError("无效的 JSON 行情表", code="INVALID_FILE")
        size = max(map(len, data.values()), default=0)
        indices = set()
        for column in data.values():
            if isinstance(column, dict):
                indices.update(column)
                size = max(size, len(indices))
            if size > MAX_TABLE_ROWS or len(data) * size > MAX_TABLE_CELLS:
                raise PowerLimitError("行情表最多支持 15 万行和 800 万个单元格")
        import pandas as pd

        try:
            data = pd.DataFrame(data, dtype=object).to_dict("records")
        except (ValueError, TypeError, OverflowError) as exc:
            raise PowerInputError("无效的 JSON 行情表", code="INVALID_FILE") from exc
    return data


def _run_storage(args):
    from powerkit.quant.service import storage_analysis

    params = read_json(args.input) if args.input else {}
    if not isinstance(params, dict):
        raise PowerInputError("参数文件须为 JSON 对象", code="INVALID_PARAMS")
    params.update(_options(args, storage=True))
    if args.file:
        if "records" in params:
            raise PowerInputError("参数中已有 records，不可重复传入 --file", code="INVALID_PARAMS")
        params["records"] = _read_market(args)
    options = {
        "price_col": args.price_col,
        "forecast_col": args.forecast_col,
        "capex_cny_per_kwh": args.capex_kwh,
        "vat_rate": args.vat_rate,
        "mode": args.mode,
        "include_periods": args.include_periods,
    }
    params.update({k: v for k, v in options.items() if v is not None})
    if args.forecast_col == "none":
        params["forecast_col"] = None
    return _output(storage_analysis(_settings(), params), args, "storage")


def _run_backtest(args):
    from powerkit.quant.service import price_backtest

    params = _options(args)
    params.update(
        target_col=args.target_col,
        train_days=args.train_days,
        include_predictions=args.include_predictions,
    )
    for key in (
        "models",
        "station_tag",
        "exog_cols",
        "storage_model",
        "date_col",
        "slot_col",
        "benchmark_model",
        "ridge_alpha",
        "similar_decay",
        "min_calib_residuals",
    ):
        if getattr(args, key) is not None:
            params[key] = getattr(args, key)
    if args.storage_input:
        params["storage_params"] = read_json(args.storage_input)
    if args.file:
        params["records"] = _read_market(args)
    return _output(price_backtest(_settings(), params), args, "backtest")
