"""PowerDesk 命令行入口。Web 与服务模块延迟加载。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import socket
import sys
from typing import Any

from powerkit import PRODUCT_NAME, __version__
from powerkit.settings import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    MAX_CSV_BYTES,
    MAX_JSON_BYTES,
    Settings,
)


def _print_error(message: str) -> None:
    print(message, file=sys.stderr)


def _json_dump(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()


def _port_in_use(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return True
    return False


def _run_web(args: argparse.Namespace) -> int:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        _print_error(str(exc))
        return 2
    host = args.host or settings.host
    port = args.port if args.port is not None else settings.port
    if not 1 <= port <= 65535:
        _print_error("端口必须在 1–65535 之间")
        return 2
    if _port_in_use(host, port):
        _print_error(
            f"端口 {host}:{port} 已被占用，请更换 --port 或释放该端口；不会结束占用进程。"
        )
        return 1

    from powerkit.web import create_app
    import uvicorn

    app = create_app(Settings(home=settings.home, host=host, port=port))
    _print_error(f"{PRODUCT_NAME} {__version__} 已启动: http://{host}:{port}")
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        _print_error(f"启动失败：{exc}。请确认端口 {host}:{port} 未被占用后重试。")
        return 1
    return 0


def _read_text_file(path_text: str, max_bytes: int, label: str) -> str:
    from powerkit.models import PowerInputError, PowerLimitError

    try:
        data = Path(path_text).read_bytes()
    except OSError as exc:
        raise PowerInputError(f"无法读取{label}", code="INVALID_FILE") from exc
    if len(data) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise PowerLimitError(
            f"{label}超过 {limit_mb} MiB 上限", code="LIMIT_EXCEEDED"
        )
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PowerInputError(
            f"{label}不是有效的 UTF-8 文本", code="INVALID_FILE"
        ) from exc


def _load_json_file(
    path_text: str, label: str, *, error_code: str = "INVALID_META", decimal_text=False
) -> Any:
    from powerkit.models import PowerInputError

    text = _read_text_file(path_text, MAX_JSON_BYTES, label)
    try:
        return json.loads(text, parse_float=str if decimal_text else float)
    except ValueError as exc:
        raise PowerInputError(f"{label}不是有效的 JSON", code=error_code) from exc


def _service():
    from powerkit.service import PowerService

    try:
        settings = Settings.from_env()
    except ValueError as exc:
        from powerkit.models import PowerInputError

        raise PowerInputError(str(exc), code="INVALID_CONFIG") from exc
    return PowerService(settings)


def _sim_service():
    from powerkit.sim_service import SimulationService

    try:
        settings = Settings.from_env()
    except ValueError as exc:
        from powerkit.models import PowerInputError

        raise PowerInputError(str(exc), code="INVALID_CONFIG") from exc
    return SimulationService(settings=settings)


def _format_issue_line(issue: dict[str, Any]) -> str:
    rows = ",".join(str(row) for row in issue.get("source_rows") or []) or "-"
    return (
        f"[{issue['severity']}] {issue['code']} "
        f"slot={issue['slot']} rows={rows} field={issue.get('field')} "
        f"{issue['message']}"
    )


def _print_outcome(payload: dict[str, Any]) -> None:
    print(
        f"运行 {payload['run_id']} | 数据集 {payload['dataset_id']} | "
        f"操作 {payload['operation']} | 模型 {payload['model_id']}（模拟）"
    )
    result = payload["result"]
    operation = payload["operation"]
    if operation == "review":
        summary = result["summary"]
        display = summary["display"]
        print(
            f"实际用电 {summary['q_actual']} MWh | 购电成本 {display['total_cost']} 元 | "
            f"实时偏差费用 {display['rt_deviation_cost']} 元 | 价差效应 {display['spread_effect']} 元"
        )
        print(
            f"合约 {display['contract_cost']} 元 | 日前调整 {display['da_adjust_cost']} 元 | "
            f"参考成本 {display['ref_cost']} 元 | 均价 {display['avg_cost']} 元/MWh"
        )
    elif operation == "compare":
        for scenario in result["scenarios"]:
            display = scenario["display"]
            print(
                f"情景 {scenario['id']}: A {display['cost_a']} 元 | "
                f"B {display['cost_b']} 元 | B−A {display['delta_b_minus_a']} 元 | "
                f"净缺口 A {scenario['net_a']} / B {scenario['net_b']} MWh | "
                f"绝对敞口 A {scenario['abs_a']} / B {scenario['abs_b']} MWh"
            )
    elif operation == "check":
        for series in result["series"]:
            print(
                f"节点 {series['node']}: 电量 {series['total_mwh']} MWh | "
                f"金额 {series['display']['total_amount']} 元"
            )
        print(result["notice"])


def _table(args: argparse.Namespace) -> int:
    from powerkit.ingest.tabular import inspect_file

    if args.command == "inspect-file":
        result = inspect_file(args.file, args.encoding or "utf-8-sig", args.sheet)
    else:
        mapping = _load_json_file(args.mapping, "映射文件", error_code="INVALID_MAPPING")
        meta = _load_json_file(args.meta, "元数据文件")
        result = _service().ingest_table(args.file, mapping, meta, args.encoding)
    if args.json:
        _json_dump(result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 3 if result.get("status") == "invalid" else 0


def _run_ingest(args: argparse.Namespace) -> int:
    meta = _load_json_file(args.meta, "元数据文件")
    csv_text = _read_text_file(args.csv, MAX_CSV_BYTES, "CSV 文件")
    service = _service()
    summary = service.import_dataset(meta, csv_text)
    issues_page = service.list_issues(summary["dataset_id"], limit=500)
    payload = {
        **summary,
        "issues": issues_page["items"],
        "issue_total": issues_page["total"],
    }
    if args.json:
        _json_dump(payload)
    else:
        print(
            f"数据集 {summary['dataset_id']} 状态 {summary['status']}，"
            f"记录 {summary['row_count']}，错误 {summary['error_count']}，"
            f"提示 {summary['info_count']}"
        )
        for issue in issues_page["items"]:
            print(_format_issue_line(issue))
    return 0 if summary["status"] == "valid" else 3


def _run_run(args: argparse.Namespace) -> int:
    params = (
        _load_json_file(args.params, "参数文件", error_code="INVALID_PARAMS")
        if args.params
        else None
    )
    service = _service()
    outcome = service.run(args.dataset, args.operation, params)
    if args.json:
        _json_dump(outcome)
    else:
        _print_outcome(outcome)
    return 0


def _run_demo(args: argparse.Namespace) -> int:
    service = _service()
    payload = service.demo_sample(args.name)
    if args.json:
        _json_dump(payload)
    elif payload.get("status") == "invalid":
        print(
            f"样例 {args.name} 状态 invalid，数据集 {payload['dataset_id']}，"
            f"错误 {payload['error_count']}，提示 {payload['warning_count']}"
        )
        for issue in payload["issues"]:
            print(_format_issue_line(issue))
    else:
        _print_outcome(payload)
    return 3 if payload.get("status") == "invalid" else 0


def _query(args: argparse.Namespace) -> int:
    from powerkit.models import PowerInputError

    service = _service()
    options = {k: v for k, v in vars(args).items()
               if k not in ("command", "handler", "json") and v is not None}
    for key in ("offset", "limit", "slot"):
        if key in options:
            try:
                options[key] = int(options[key])
            except ValueError as exc:
                raise PowerInputError(f"{key} 必须是整数", code="INVALID_PARAMS") from exc
    if args.command == "samples":
        items = service.list_samples()
        payload = {"items": items, "total": len(items)}
    else:
        methods = {
            "forecast": service.forecast, "backtest": service.backtest,
            "rule-check": service.resolve_rule,
            "datasets": service.list_datasets, "dataset": service.get_dataset,
            "issues": service.list_issues, "rows": service.list_rows,
            "runs": service.list_runs, "run-show": service.get_run,
        }
        payload = methods[args.command](**options)
    if args.json:
        _json_dump(payload)
    elif args.command == "run-show":
        _print_outcome(payload)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _aggregate(args: argparse.Namespace) -> int:
    result = _service().aggregate_review(
        market=args.market, portfolio_id=args.portfolio_id, price_point=args.price_point,
        start=args.start, end=args.end, run_ids=args.run_ids, selection_policy=args.selection_policy,
    )
    if args.out:
        from powerkit.reports import render_summary, write_report

        _, data = render_summary(result)
        write_report(Path(args.out), data, args.overwrite)
    if args.json:
        _json_dump(result)
    else:
        print(result["notice"])
        print(f"{args.start} 至 {args.end}  覆盖 {result['days_covered']}/{result['days_expected']} 天")
        print(f"实际用电 {result['q_actual']} MWh  总成本 {result['total_cost']} 元")
        print(f"加权均价 {result['weighted_avg_cost'] or '—'} 元/MWh")
        print("缺日 " + (", ".join(result["missing_dates"]) or "无"))
        if args.out:
            print(f"已导出 {args.out}")
    return 0


def _export(args: argparse.Namespace) -> int:
    from powerkit.reports import render_report, write_report

    _, data = render_report(_service(), args.run, args.format)
    write_report(Path(args.out), data, args.overwrite)
    print(args.out)
    return 0


def _lab(args):
    from powerkit.engine.clearing import export_pypsa_script, solve_market
    from powerkit.engine.storage_dispatch import simulate_storage
    from powerkit.models import PowerInputError

    if args.command == "learn-clearing":
        data = solve_market({"preset": args.preset})
        if args.export_pypsa:
            try:
                with Path(args.export_pypsa).open("x", encoding="utf-8") as out:
                    out.write(export_pypsa_script(data["params"]))
            except OSError as exc:
                raise PowerInputError(f"无法新建导出脚本：{exc}") from exc
    else:
        data = simulate_storage(_load_json_file(
            args.input, "储能参数", error_code="INVALID_PARAMS", decimal_text=True
        ))
    if args.json:
        _json_dump(data)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _run_mcp(args: argparse.Namespace) -> int:
    from powerkit.mcp_server import build_server

    build_server(Settings.from_env().db_path).run(transport=args.transport)
    return 0


def _parse_cli_int(raw: object, label: str) -> int:
    from powerkit.models import PowerInputError

    if isinstance(raw, bool):
        raise PowerInputError(f"{label}必须为整数", code="INVALID_PARAMS")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and (
            stripped.isdigit()
            or (stripped[0] in "+-" and len(stripped) > 1 and stripped[1:].isdigit())
        ) and stripped.isascii():
            return int(stripped)
    raise PowerInputError(f"{label}必须为整数", code="INVALID_PARAMS")


def _sim(args: argparse.Namespace) -> int:
    service = _sim_service()
    cmd = args.command
    if cmd == "sim-scenarios":
        payload = service.list_scenarios()
    elif cmd == "sim-sessions":
        payload = service.list_sessions()
    elif cmd == "sim-start":
        nodes = _parse_cli_int(args.nodes, "节点数")
        payload = service.create_session(
            args.scenario, args.role, node_count=nodes
        )
    elif cmd == "sim-show":
        payload = service.get_session(args.session_id)
    elif cmd == "sim-view":
        views = {
            "assets": service.assets,
            "market": service.market,
            "central": service.central,
            "rolling": service.rolling,
            "day-ahead": service.day_ahead,
            "settlement": service.settlement,
        }
        payload = views[args.view](args.session_id)
    elif cmd == "sim-central-bid":
        seg = _parse_cli_int(args.segment, "分段号")
        payload = service.add_central_bid(
            args.session_id,
            args.asset,
            args.period,
            seg,
            args.quantity,
            args.price,
        )
    elif cmd == "sim-central-cancel":
        payload = service.cancel_central_bid(args.session_id, args.bid)
    elif cmd == "sim-central-clear":
        payload = service.clear_central(args.session_id)
    elif cmd == "sim-rolling-order":
        payload = service.add_rolling_order(
            args.session_id,
            args.asset,
            args.period,
            args.direction,
            args.quantity,
            args.price,
        )
    elif cmd == "sim-rolling-cancel":
        payload = service.cancel_rolling_order(args.session_id, args.order)
    elif cmd == "sim-rolling-tick":
        payload = service.tick_rolling(args.session_id)
    elif cmd == "sim-rolling-close":
        payload = service.close_rolling(args.session_id)
    elif cmd == "sim-day-ahead-submit":
        body = _load_json_file(
            args.input,
            "日前申报",
            error_code="INVALID_PARAMS",
            decimal_text=False,
        )
        payload = service.submit_day_ahead(args.session_id, body)
    elif cmd == "sim-day-ahead-clear":
        payload = service.clear_day_ahead(args.session_id)
    elif cmd == "sim-settlement":
        payload = service.settlement(args.session_id)
    elif cmd == "sim-settlement-calc":
        payload = service.calculate_settlement(args.session_id)
    elif cmd == "sim-demo":
        nodes = _parse_cli_int(args.nodes, "节点数")
        payload = service.run_demo(args.role, node_count=nodes)
    else:  # pragma: no cover
        raise ValueError(f"未知命令：{cmd}")

    if args.json:
        _json_dump(payload)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _datasource_store(db_path: str | None):
    from powerkit.datasource.store import MarketDataStore

    return MarketDataStore(db_path=db_path)


def _ds_handler(args: argparse.Namespace) -> int:
    store = _datasource_store(getattr(args, "db", None))
    cmd = args.command
    if cmd == "ds-ingest-csv":
        from powerkit.datasource.adapters.local_csv import LocalCSVAdapter

        adapter = LocalCSVAdapter(
            store=store,
            file_path=args.file,
            dataset_type=args.dataset_type,
            source_id=args.source_id,
            price_unit=args.price_unit,
            hourly_mode=args.hourly_mode,
            encoding=args.encoding,
            sheet_name=args.sheet if args.sheet is not None else 0,
        )
        payload = adapter.run_pipeline(args.province, args.start, args.end)
        exit_code = 3 if payload["status"] == "FAILED" else 0
    elif cmd == "ds-fetch-weather":
        from powerkit.datasource.adapters.open_meteo import OpenMeteoAdapter

        adapter = OpenMeteoAdapter(
            store=store,
            station_tag=args.station_tag,
            latitude=args.latitude,
            longitude=args.longitude,
            resample_to_15min=not args.no_resample_15m,
        )
        kwargs: dict[str, Any] = {}
        if args.raw_json:
            kwargs["raw_json_path"] = args.raw_json
        payload = adapter.run_pipeline(args.province, args.start, args.end, **kwargs)
        exit_code = 3 if payload["status"] == "FAILED" else 0
    elif cmd == "ds-sync-calendar":
        from powerkit.datasource.adapters.macro import TradingCalendarAdapter

        adapter = TradingCalendarAdapter(store=store)
        kwargs = {"file_path": args.file} if args.file else {}
        payload = adapter.run_pipeline("GD", args.start, args.end, **kwargs)
        exit_code = 3 if payload["status"] == "FAILED" else 0
    elif cmd == "ds-ledger":
        items = store.list_tasks(
            adapter_name=args.adapter,
            target_date=args.target_date,
            status=args.status,
            limit=args.limit,
        )
        payload = {"items": items, "total": len(items)}
        exit_code = 0
    elif cmd == "ds-crawl-news":
        import pandas as pd
        from powerkit.datasource.adapters.news_crawler import (
            NEWS_SOURCE_PRESETS,
            PowerNewsCrawlerAdapter,
            list_news_presets,
            sync_news_to_notices,
        )
        from powerkit.datasource.base import validate_date_range
        from powerkit.datasource.profiles import normalize_news_scope
        from powerkit.models import PowerInputError

        if args.list_presets:
            presets = list_news_presets()
            payload = {"presets": presets, "total": len(presets)}
            exit_code = 0
        else:
            chosen_modes = sum(bool(x) for x in (args.preset, args.url, args.raw_file))
            if chosen_modes == 0:
                raise PowerInputError(
                    "必须指定 --preset、--url 或 --raw-file 之一（或使用 --list-presets 查看预设）",
                    code="INVALID_PARAMS",
                )
            if chosen_modes > 1:
                raise PowerInputError(
                    "--preset、--url 与 --raw-file 互斥，请仅指定一种来源",
                    code="INVALID_PARAMS",
                )
            if args.max_detail < 0:
                raise PowerInputError("--max-detail 不能为负数", code="INVALID_PARAMS")
            try:
                scope = normalize_news_scope(args.province)
                start_dt, end_dt = validate_date_range(
                    args.start or "2000-01-01",
                    args.end or "2099-12-31",
                )
            except ValueError as exc:
                raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

            start_str, end_str = start_dt.isoformat(), end_dt.isoformat()
            keywords = [k for k in (args.keyword or []) if k and k.strip()]

            if args.preset:
                raw_preset = args.preset.strip()
                if raw_preset.lower() == "all":
                    preset_ids = list(NEWS_SOURCE_PRESETS.keys())
                else:
                    preset_ids = [p.strip() for p in raw_preset.split(",") if p.strip()]
                if not preset_ids:
                    raise PowerInputError("--preset 不能为空", code="INVALID_PARAMS")
                unknown = [p for p in preset_ids if p not in NEWS_SOURCE_PRESETS]
                if unknown:
                    known = ", ".join(sorted(NEWS_SOURCE_PRESETS))
                    raise PowerInputError(
                        f"未知资讯预设 {unknown}；可选：{known} 或 all",
                        code="INVALID_PARAMS",
                    )
                if len(preset_ids) > 1 and args.source_id:
                    raise PowerInputError(
                        "多预设批量抓取不支持指定单一 --source-id",
                        code="INVALID_PARAMS",
                    )
                results: list[dict[str, Any]] = []
                frames: list[pd.DataFrame] = []
                for pid in preset_ids:
                    adapter = PowerNewsCrawlerAdapter(
                        store=store,
                        preset=pid,
                        source_id=args.source_id if len(preset_ids) == 1 else None,
                        province_filter=scope,
                        include_national=args.include_national,
                        category_filter=args.category,
                        keywords=keywords,
                        fetch_detail=args.fetch_detail,
                        max_detail_items=args.max_detail,
                    )
                    res = adapter.run_pipeline(scope, start_str, end_str)
                    results.append(res)
                    if adapter.last_df is not None and not adapter.last_df.empty:
                        frames.append(adapter.last_df)
                if len(results) == 1:
                    payload = results[0]
                    exit_code = 3 if payload["status"] == "FAILED" else 0
                else:
                    statuses = [r["status"] for r in results]
                    if all(s == "FAILED" for s in statuses):
                        overall_status = "FAILED"
                        exit_code = 3
                    elif any(s in ("FAILED", "PARTIAL") for s in statuses):
                        overall_status = "PARTIAL"
                        exit_code = 0
                    else:
                        overall_status = "SUCCESS"
                        exit_code = 0
                    payload = {
                        "status": overall_status,
                        "total_sources": len(results),
                        "total_records": sum(int(r["record_count"]) for r in results),
                        "results": results,
                    }
                collected = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            else:
                adapter = PowerNewsCrawlerAdapter(
                    store=store,
                    url=args.url,
                    raw_file_path=args.raw_file,
                    source_id=args.source_id,
                    province_filter=scope,
                    include_national=args.include_national,
                    category_filter=args.category,
                    keywords=keywords,
                    fetch_detail=args.fetch_detail,
                    max_detail_items=args.max_detail,
                )
                payload = adapter.run_pipeline(scope, start_str, end_str)
                exit_code = 3 if payload["status"] == "FAILED" else 0
                collected = adapter.last_df if adapter.last_df is not None else pd.DataFrame()

            if args.sync_notices:
                from powerkit.storage import PowerStorage

                teaching_storage = PowerStorage(Settings.from_env().home)
                payload["synced_notices"] = sync_news_to_notices(collected, teaching_storage)
    elif cmd == "ds-news":
        import pandas as pd
        from powerkit.datasource.profiles import normalize_news_scope
        from powerkit.models import PowerInputError

        if args.limit < 1:
            raise PowerInputError("--limit 必须为正整数", code="INVALID_PARAMS")
        try:
            prov_arg = normalize_news_scope(args.province) if args.province else None
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

        df = store.query_news(
            province=prov_arg,
            start_date=args.start,
            end_date=args.end,
            category=args.category,
            keyword=args.keyword,
            source_id=args.source_id,
            include_national=args.include_national,
            limit=args.limit,
        )
        out_path: str | None = None
        if args.out:
            dest = Path(args.out)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.suffix.lower() == ".json":
                df.to_json(dest, orient="records", force_ascii=False, indent=2)
            else:
                df.to_csv(dest, index=False, encoding="utf-8-sig")
            out_path = str(dest)
        items = [
            {k: (None if pd.isna(v) else v) for k, v in rec.items()}
            for rec in df.to_dict(orient="records")
        ]
        payload = {"items": items, "total": len(items), "out_path": out_path}
        exit_code = 0
    else:
        from powerkit.datasource.features import build_feature_wide_table

        df = build_feature_wide_table(
            store,
            args.province,
            args.start,
            args.end,
            station_tag=args.station_tag,
        )
        out_path: str | None = None
        if args.out:
            dest = Path(args.out)
            dest.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(dest, index=False, encoding="utf-8-sig")
            out_path = str(dest)
        payload = {
            "province": args.province,
            "start": args.start,
            "end": args.end,
            "row_count": int(len(df)),
            "columns": list(df.columns),
            "negative_count": int(df["is_negative"].sum()) if "is_negative" in df.columns else 0,
            "spike_count": int(df["is_spike"].sum()) if "is_spike" in df.columns else 0,
            "out_path": out_path,
        }
        exit_code = 0

    if args.json:
        _json_dump(payload)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="powerkit",
        description=f"{PRODUCT_NAME} · 本地电力交易工作台（教学测算）",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    from powerkit.cleaner.cli import register
    from powerkit.quant.cli import register as register_quant
    from powerkit.settle.cli import register as register_settle

    register(sub)
    register_quant(sub)
    register_settle(sub)
    mcp = sub.add_parser("mcp", help="启动本地只读 MCP 服务")
    mcp.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    mcp.set_defaults(handler=_run_mcp)

    ds_ingest = sub.add_parser("ds-ingest-csv", help="导入现货或分时电价 CSV/TSV/XLSX/JSON 到数据源库")
    ds_ingest.add_argument("--province", required=True)
    ds_ingest.add_argument("--start", required=True)
    ds_ingest.add_argument("--end", required=True)
    ds_ingest.add_argument("--file", required=True)
    ds_ingest.add_argument("--dataset-type", choices=("auto", "spot", "tou"), default="auto")
    ds_ingest.add_argument("--source-id", default=None)
    ds_ingest.add_argument("--price-unit", choices=("CNY/MWh", "CNY/kWh"), default=None)
    ds_ingest.add_argument("--hourly-mode", choices=("expand_96", "keep_hourly"), default="expand_96",
                           help="将小时行情扩成 96 点，或保留原始 24 点用于研究")
    ds_ingest.add_argument("--sheet", help="Excel 工作表名称，默认首张")
    ds_ingest.add_argument("--encoding", choices=("utf-8-sig", "gb18030", "gbk"), help="文本编码，默认自动尝试")

    ds_weather = sub.add_parser("ds-fetch-weather", help="拉取或离线导入 Open-Meteo 气象边界特征")
    ds_weather.add_argument("--province", required=True)
    ds_weather.add_argument("--start", required=True)
    ds_weather.add_argument("--end", required=True)
    ds_weather.add_argument("--station-tag", default=None)
    ds_weather.add_argument("--latitude", type=float, default=None)
    ds_weather.add_argument("--longitude", type=float, default=None)
    ds_weather.add_argument("--raw-json", default=None)
    ds_weather.add_argument("--no-resample-15m", action="store_true")

    ds_cal = sub.add_parser("ds-sync-calendar", help="生成或导入中国电力市场交易日历")
    ds_cal.add_argument("--start", required=True)
    ds_cal.add_argument("--end", required=True)
    ds_cal.add_argument("--file", default=None)

    ds_ledger = sub.add_parser("ds-ledger", help="查询数据源采集任务与质量审计账本")
    ds_ledger.add_argument("--adapter", default=None)
    ds_ledger.add_argument("--target-date", default=None)
    ds_ledger.add_argument("--status", choices=("SUCCESS", "PARTIAL", "FAILED"), default=None)
    ds_ledger.add_argument("--limit", type=int, default=100)

    ds_feat = sub.add_parser("ds-features", help="导出 15 分钟现货+气象+日历+煤价标准特征宽表")
    ds_feat.add_argument("--province", required=True)
    ds_feat.add_argument("--start", required=True)
    ds_feat.add_argument("--end", required=True)
    ds_feat.add_argument("--station-tag", default=None)
    ds_feat.add_argument("--out", default=None)

    ds_crawl = sub.add_parser("ds-crawl-news", help="采集公开电力市场资讯与政策公告到数据源库")
    ds_crawl.add_argument("--preset", default=None, help="内置预设名、逗号分隔列表或 all")
    ds_crawl.add_argument("--list-presets", action="store_true", help="列出全部内置公开资讯源预设（不联网）")
    ds_crawl.add_argument("--url", default=None, help="自定义公开 HTML/RSS/Atom/JSON 列表地址")
    ds_crawl.add_argument("--raw-file", default=None, help="本地 HTML/XML/JSON 资讯文件（离线模式）")
    ds_crawl.add_argument("--source-id", default=None)
    ds_crawl.add_argument("--province", default="ALL", help="过滤省份编码/名称、NATIONAL 或 ALL")
    ds_crawl.add_argument("--include-national", action="store_true", help="按省份筛选时同时保留全国范围资讯")
    ds_crawl.add_argument("--start", default=None, help="起始发布日期 YYYY-MM-DD")
    ds_crawl.add_argument("--end", default=None, help="结束发布日期 YYYY-MM-DD")
    ds_crawl.add_argument("--category", choices=("spot", "policy", "notice", "industry"), default=None)
    ds_crawl.add_argument("--keyword", action="append", default=None, help="关键词过滤（可重复指定）")
    ds_crawl.add_argument("--fetch-detail", action="store_true", help="继续抓取详情页正文（遇反爬自动跳过）")
    ds_crawl.add_argument("--max-detail", type=int, default=10, help="单次最多抓取详情页条数")
    ds_crawl.add_argument("--sync-notices", action="store_true", help="将本批次政策/公告同步到教学库 notices 表")

    ds_news = sub.add_parser("ds-news", help="查询或导出已采集的电力市场资讯与政策公告")
    ds_news.add_argument("--province", default=None, help="省份编码/名称、NATIONAL 或 ALL")
    ds_news.add_argument("--include-national", action="store_true", help="按省份筛选时同时保留全国范围资讯")
    ds_news.add_argument("--start", default=None, help="起始发布日期 YYYY-MM-DD")
    ds_news.add_argument("--end", default=None, help="结束发布日期 YYYY-MM-DD")
    ds_news.add_argument("--category", choices=("spot", "policy", "notice", "industry"), default=None)
    ds_news.add_argument("--keyword", default=None, help="标题/摘要/文号/正文关键词")
    ds_news.add_argument("--source-id", default=None)
    ds_news.add_argument("--limit", type=int, default=50)
    ds_news.add_argument("--out", default=None, help="导出路径（.csv 或 .json）")

    for ds_cmd in (ds_ingest, ds_weather, ds_cal, ds_ledger, ds_feat, ds_crawl, ds_news):
        ds_cmd.add_argument("--db", default=None, help="自定义数据源 SQLite 路径（默认 $POWER_HOME/market_data.sqlite3）")
        ds_cmd.add_argument("--json", action="store_true", help="输出单个 JSON 对象")
        ds_cmd.set_defaults(handler=_ds_handler)

    from powerkit.engine.rules import QUERY_FIELDS

    check = sub.add_parser("rule-check", help="检查已核验省级规则适用性")
    for field in QUERY_FIELDS:
        check.add_argument("--" + field.replace("_", "-"), required=True)
    forecast = sub.add_parser("forecast", help="七日同时段负荷预测")
    forecast.add_argument("--delivery-date", required=True)
    backtest = sub.add_parser("backtest", help="按交付日滚动回测")
    for field in ("start", "end", "evaluation-at"):
        backtest.add_argument("--" + field, required=True)
    for command in (forecast, backtest):
        for field in ("market", "portfolio-id", "price-point", "cutoff"):
            command.add_argument("--" + field, required=True)
        command.add_argument("--interval-min", required=True, type=int, choices=(15, 60))
        command.add_argument("--method", choices=("mean", "median"), default="mean")
        command.add_argument("--same-day-type", action="store_true")
    for command in (forecast, backtest, check):
        command.add_argument("--json", action="store_true")
        command.set_defaults(handler=_query)

    clearing = sub.add_parser("learn-clearing", help="双区域单小时教学出清")
    clearing.add_argument("--preset", default="base")
    clearing.add_argument("--export-pypsa")
    storage = sub.add_parser("storage-sim", help="储能三策略教学模拟")
    storage.add_argument("--input", required=True)
    for lab in (clearing, storage):
        lab.add_argument("--json", action="store_true")
        lab.set_defaults(handler=_lab)

    preview = sub.add_parser("inspect-file", help="预览表格和建议列映射")
    preview.add_argument("--sheet")
    table = sub.add_parser("ingest-table", help="按映射导入 GridCheck 表格")
    table.add_argument("--mapping", required=True)
    table.add_argument("--meta", required=True)
    for command in (preview, table):
        command.add_argument("--file", required=True)
        command.add_argument("--encoding", help="utf-8-sig、gb18030 或 gbk")
        command.add_argument("--json", action="store_true")
        command.set_defaults(handler=_table)

    aggregate = sub.add_parser("aggregate", help="按交割日汇总组合复盘")
    for option in ("market", "portfolio-id", "price-point", "start", "end"):
        aggregate.add_argument("--" + option, required=True)
    aggregate.add_argument("--run-ids", nargs="+", help="仅统计指定快照，每日最多一个")
    aggregate.add_argument("--selection-policy", default="latest_by_created_at")
    aggregate.add_argument("--out", help="月报输出路径，例如 summary.xlsx")
    aggregate.add_argument("--overwrite", action="store_true")
    aggregate.add_argument("--json", action="store_true")
    aggregate.set_defaults(handler=_aggregate)

    export = sub.add_parser("export", help="导出运行快照")
    export.add_argument("--run", required=True)
    export.add_argument("--format", choices=("xlsx", "md"), required=True)
    export.add_argument("--out", required=True)
    export.add_argument("--overwrite", action="store_true")
    export.set_defaults(handler=_export)

    p_web = sub.add_parser("web", help="启动本地电力工作台")
    p_web.add_argument("--host", default=None, help=f"监听地址（默认 {DEFAULT_HOST}）")
    p_web.add_argument("--port", type=int, default=None, help=f"监听端口（默认 {DEFAULT_PORT}）")
    p_web.set_defaults(handler=_run_web, json=False)

    p_ingest = sub.add_parser("ingest", help="导入标准 CSV 与元数据")
    p_ingest.add_argument("--csv", required=True, help="标准 CSV 文件")
    p_ingest.add_argument("--meta", required=True, help="元数据 JSON 文件")
    p_ingest.add_argument("--json", action="store_true", help="输出单个 JSON 对象")
    p_ingest.set_defaults(handler=_run_ingest)

    p_run = sub.add_parser("run", help="对已导入数据集执行复盘、情景比较或检查")
    p_run.add_argument("--dataset", required=True, help="数据集 ID")
    p_run.add_argument(
        "--operation",
        required=True,
        choices=["review", "compare", "check"],
        help="操作类型",
    )
    p_run.add_argument("--params", default=None, help="情景参数 JSON 文件（compare 必填）")
    p_run.add_argument("--json", action="store_true", help="输出单个 JSON 对象")
    p_run.set_defaults(handler=_run_run)

    p_demo = sub.add_parser("demo", help="导入内置样例并运行匹配操作")
    p_demo.add_argument("name", help="样例名称：review24/review96/plan24/broken96/grid96")
    p_demo.add_argument("--json", action="store_true", help="输出单个 JSON 对象")
    p_demo.set_defaults(handler=_run_demo)

    for name in ("samples", "datasets", "dataset", "issues", "rows", "runs", "run-show"):
        query = sub.add_parser(name)
        query.set_defaults(handler=_query)
        query.add_argument("--json", action="store_true")
        if name in ("dataset", "issues", "rows"):
            query.add_argument("dataset_id")
        if name in ("datasets", "issues", "rows"):
            query.add_argument("--offset")
            query.add_argument("--limit")
        if name == "datasets":
            for field in ("market", "delivery-date", "portfolio-id", "kind", "status"):
                query.add_argument("--" + field)
        elif name == "issues":
            query.add_argument("--code")
        elif name == "rows":
            query.add_argument("--series", dest="series_id")
            query.add_argument("--slot")
        elif name == "runs":
            query.add_argument("--dataset", dest="dataset_id", required=True)
        elif name == "run-show":
            query.add_argument("run_id")

    sim_scenarios = sub.add_parser("sim-scenarios", help="列出内置交易仿真场景")
    sim_sessions = sub.add_parser("sim-sessions", help="列出本地交易仿真场次")

    sim_start = sub.add_parser("sim-start", help="创建新的交易仿真场次")
    sim_start.add_argument("--scenario", required=True)
    sim_start.add_argument("--role", required=True, choices=("power", "seller"))
    sim_start.add_argument("--nodes", default="2", help="节点数（1–5，默认 2）")

    sim_show = sub.add_parser("sim-show", help="查看指定仿真场次概况")
    sim_show.add_argument("session_id")

    sim_view = sub.add_parser("sim-view", help="查看指定仿真场次分阶段视图")
    sim_view.add_argument("session_id")
    sim_view.add_argument(
        "--view",
        required=True,
        choices=("assets", "market", "central", "rolling", "day-ahead", "settlement"),
    )

    sim_cbid = sub.add_parser("sim-central-bid", help="提交月度集中竞价申报")
    sim_cbid.add_argument("session_id")
    sim_cbid.add_argument("--asset", required=True, help="资产/客户 ID")
    sim_cbid.add_argument(
        "--period", required=True, choices=("peak", "flat", "valley")
    )
    sim_cbid.add_argument("--segment", required=True, help="分段号（1–3）")
    sim_cbid.add_argument("--quantity", required=True)
    sim_cbid.add_argument("--price", required=True)

    sim_ccancel = sub.add_parser("sim-central-cancel", help="撤销月度集中竞价申报")
    sim_ccancel.add_argument("session_id")
    sim_ccancel.add_argument("--bid", required=True)

    sim_cclear = sub.add_parser("sim-central-clear", help="执行月度集中竞价出清")
    sim_cclear.add_argument("session_id")

    sim_rorder = sub.add_parser("sim-rolling-order", help="提交月度滚动撮合挂单")
    sim_rorder.add_argument("session_id")
    sim_rorder.add_argument("--asset", required=True, help="资产/客户 ID")
    sim_rorder.add_argument(
        "--period", required=True, choices=("peak", "flat", "valley")
    )
    sim_rorder.add_argument("--direction", required=True, choices=("sell", "buy"))
    sim_rorder.add_argument("--quantity", required=True)
    sim_rorder.add_argument("--price", required=True)

    sim_rcancel = sub.add_parser("sim-rolling-cancel", help="撤销月度滚动撮合挂单")
    sim_rcancel.add_argument("session_id")
    sim_rcancel.add_argument("--order", required=True)

    sim_rtick = sub.add_parser("sim-rolling-tick", help="推进一轮确定性滚动撮合行情")
    sim_rtick.add_argument("session_id")

    sim_rclose = sub.add_parser("sim-rolling-close", help="结束月度滚动撮合阶段")
    sim_rclose.add_argument("session_id")

    sim_dasub = sub.add_parser("sim-day-ahead-submit", help="从 JSON 文件提交日前申报")
    sim_dasub.add_argument("session_id")
    sim_dasub.add_argument("--input", required=True)

    sim_daclear = sub.add_parser("sim-day-ahead-clear", help="执行日前市场多节点 96 点出清")
    sim_daclear.add_argument("session_id")

    sim_settle = sub.add_parser("sim-settlement", help="查看月度综合结算报告")
    sim_settle.add_argument("session_id")

    sim_settle_calc = sub.add_parser("sim-settlement-calc", help="重新计算并保存月度综合结算报告")
    sim_settle_calc.add_argument("session_id")

    sim_demo = sub.add_parser("sim-demo", help="一键运行三阶段完整仿真演示")
    sim_demo.add_argument("--role", choices=("power", "seller"), default="power")
    sim_demo.add_argument("--nodes", default="2", help="节点数（1–5，默认 2）")

    for sim_cmd in (
        sim_scenarios,
        sim_sessions,
        sim_start,
        sim_show,
        sim_view,
        sim_cbid,
        sim_ccancel,
        sim_cclear,
        sim_rorder,
        sim_rcancel,
        sim_rtick,
        sim_rclose,
        sim_dasub,
        sim_daclear,
        sim_settle,
        sim_settle_calc,
        sim_demo,
    ):
        sim_cmd.add_argument("--json", action="store_true", help="输出单个 JSON 对象")
        sim_cmd.set_defaults(handler=_sim)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = args.handler
    from powerkit.models import PowerError

    try:
        return int(handler(args))
    except PowerError as exc:
        if getattr(args, "json", False):
            _json_dump(exc.to_dict())
        else:
            _print_error(exc.message)
            if exc.hint:
                _print_error(exc.hint)
            for detail in exc.details:
                if isinstance(detail, dict) and detail.get("message"):
                    _print_error(f"- {detail['message']}")
        return exc.exit_code
    except KeyboardInterrupt:
        _print_error("已停止")
        return 0
    except Exception as exc:
        if getattr(args, "json", False):
            _json_dump(
                {
                    "error": {
                        "code": "INTERNAL_ERROR",
                        "message": "内部错误",
                        "details": [],
                    }
                }
            )
        _print_error(f"内部错误：{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
