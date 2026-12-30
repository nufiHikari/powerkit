"""本地账单核对及多户零售组合命令。"""

from __future__ import annotations

import argparse
import json

from powerkit.inputs import read_json
from powerkit.models import PowerInputError


def register(sub: argparse._SubParsersAction) -> None:
    rec = sub.add_parser("settle-reconcile", help="结算单逐项对账与误差归因")
    rec.add_argument("--statement", required=True, help="外部结算单 JSON/CSV/TSV/XLSX")
    rec.add_argument("--expected", help="重算科目 JSON/CSV/TSV/XLSX")
    rec.add_argument("--run", dest="run_id", help="本地 review 运行快照编号")
    rec.add_argument("--by-slot", action="store_true", help="按复盘时段和科目核对")
    rec.add_argument("--portfolio", help="按组合输入 JSON 自动计算各户应收")
    rec.add_argument("--qty-tol", default="0.001")
    rec.add_argument("--price-tol", default="0.01")
    rec.add_argument("--amount-tol", default="0.01")
    rec.add_argument("--product-tol", help="每侧原始金额与电量乘单价的容差（元），默认不验算")
    rec.add_argument("--total-tol", help="整单净差额容差，默认仅判断逐项差额")
    rec.add_argument("--account-tol", help="分户净差额容差，需双方均提供客户编号")
    rec.add_argument("--require-details", action="store_true", help="要求两侧均提供电量和单价")
    rec.add_argument("--top-n", type=int, default=20)
    rec.add_argument("--encoding", default="utf-8-sig")
    rec.add_argument("--sheet", help="账单工作表名称")
    rec.add_argument("--header", type=int, default=1, help="账单表头行号")
    rec.add_argument("--expected-sheet", help="重算表工作表名称")
    rec.add_argument("--expected-header", type=int, default=1, help="重算表表头行号")
    rec.set_defaults(handler=_run_reconcile)

    portfolio = sub.add_parser("settle-portfolio", help="多户工商业零售组合结算与风险预警")
    portfolio.add_argument("--input", required=True, help="含 wholesale_prices 和 accounts 的组合 JSON")
    portfolio.add_argument("--include-periods", action="store_true", help="保留逐户逐时段费用明细")
    portfolio.set_defaults(handler=_run_portfolio)
    for parser in (rec, portfolio):
        parser.add_argument("--rule-pack", help="可选的组合自定义参数包 JSON")
        parser.add_argument("--out", help="导出 .xlsx 或 .md 报告")
        parser.add_argument("--overwrite", action="store_true", help="允许替换已有报告")
        parser.add_argument("--json", action="store_true")


def _output(args, report, kind):
    if args.out:
        from powerkit.reports import write_business_report
        from powerkit.settle.exports import render_report

        sources = ("statement", "expected", "portfolio", "input", "rule_pack")
        report["out_path"] = write_business_report(
            args.out,
            lambda fmt: render_report(kind, report, fmt),
            formats=("xlsx", "md", "markdown"),
            overwrite=args.overwrite,
            sources=(getattr(args, name, None) for name in sources),
        )
    print(
        json.dumps(
            report,
            ensure_ascii=False,
            sort_keys=args.json,
            indent=None if args.json else 2,
            allow_nan=False,
        )
    )


def _portfolio(path, rule_pack):
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise PowerInputError("组合输入须为 JSON 对象", code="INVALID_PARAMS")
    if rule_pack:
        payload["rule_pack"] = read_json(rule_pack)
    return payload


def _run_reconcile(args):
    from powerkit.settle.service import RECONCILE_OPTIONS, reconcile
    from powerkit.settle.statement import load_statement_records

    if sum(bool(x) for x in (args.run_id, args.expected, args.portfolio)) != 1:
        raise PowerInputError(
            "请选择一种来源（--expected、--run 或 --portfolio）", code="INVALID_PARAMS"
        )
    if args.rule_pack and not args.portfolio:
        raise PowerInputError("--rule-pack 仅适用于 --portfolio", code="INVALID_PARAMS")
    params = {name: getattr(args, name) for name in RECONCILE_OPTIONS}
    params["statement_items"] = load_statement_records(
        args.statement,
        encoding=args.encoding,
        sheet=args.sheet,
        header=args.header,
    )
    params["by_slot"] = args.by_slot
    service = None
    if args.run_id:
        from powerkit.service import PowerService

        params["run_id"] = args.run_id
        try:
            service = PowerService()
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_CONFIG") from exc
    elif args.portfolio:
        params["portfolio"] = _portfolio(args.portfolio, args.rule_pack)
    else:
        params["expected_items"] = load_statement_records(
            args.expected,
            encoding=args.encoding,
            sheet=args.expected_sheet,
            header=args.expected_header,
        )
    report = reconcile(service, params)
    _output(args, report, "reconcile")
    return 0 if report["summary"]["passed"] else 3


def _run_portfolio(args):
    from powerkit.settle.service import calculate_portfolio

    payload = _portfolio(args.input, args.rule_pack)
    if args.include_periods:
        payload["include_periods"] = True
    report = calculate_portfolio(payload)
    _output(args, report, "portfolio")
    return 0
