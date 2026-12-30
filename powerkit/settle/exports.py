"""对账与组合报告。同步披露来源、核对范围、阈值和自定义规则。"""

from decimal import Decimal

from powerkit.report_tables import MONEY, NUMBER, PERCENT, md_text, overview, save_bytes, table, workbook

PERIOD_NOTE = (
    "分时金额以舍入前原值计算，整期考核不分摊至时段。整期考核或缺申报时，"
    "逐时段的超带电量、偏差考核与考核后毛利留空。"
)


def _conclusion(summary):
    if summary["total_within_tolerance"] is False:
        return "未通过，整单净差额超出容差"
    if summary["accounts_over_tolerance"]:
        return f"未通过，{summary['accounts_over_tolerance']} 户净差额超出分户容差"
    if not summary["passed"]:
        return "未通过，存在差异或缺项"
    return "已核字段通过，部分量价未核" if summary["partial_checks"] else "通过"


def _sources(report):
    fields = ("run_id", "market", "delivery_date", "model_id", "source_kind")
    source = [str(report[k]) for k in fields if report.get(k)]
    if "rule_pack" in report:
        pack = report["rule_pack"]
        source += [pack["market"], pack["pack_id"], pack["version"], pack["status"]]
    return " · ".join(source) or "外部重算数据"


def _tolerances(s):
    tol = s["tolerances"]
    product = f"，量价乘积 {tol['product_tol']} 元" if tol.get("product_tol") is not None else ""
    total = tol["total_tol"] if tol["total_tol"] is not None else "未设置"
    account = tol["account_tol"] if tol["account_tol"] is not None else "未设置"
    return (
        f"电量 {tol['qty_tol']} MWh，单价 {tol['price_tol']} 元/MWh，"
        f"逐项 {tol['amount_tol']} 元，分户净额（元）{account}，整单净额（元）{total}{product}"
    )


def _product_check(s):
    if s["tolerances"].get("product_tol") is None:
        return "未启用"
    return (
        f"两侧共验算 {s['product_checked_lines']} 行，{s['product_mismatch_items']} 项超差。"
        "仅验算同时提供电量、单价与金额的原始行，差值为本行金额减电量乘单价。"
    )


def reconciliation_xlsx(report):
    s = report["summary"]
    book = workbook()
    overview(
        book,
        "对账汇总",
        [
            ("对账结论", _conclusion(s)),
            ("适用范围", report["notice"]),
            ("数据来源", _sources(report)),
            ("容差", _tolerances(s)),
            ("量价必填", "是" if s["require_details"] else "否"),
            ("总科目数", s["total_items"]),
            ("完全匹配已核字段", s["matched"]),
            ("逐项容差内", s["within_tolerance"]),
            ("差异科目", s["mismatch"]),
            ("账单缺失", s["missing_in_statement"]),
            ("系统缺失", s["missing_in_expected"]),
            ("部分量价未核", s["partial_checks"]),
            ("逐项一致率", s["match_rate"], PERCENT),
            ("系统合计 (元)", s["expected_total_cny"], MONEY),
            ("账单合计 (元)", s["statement_total_cny"], MONEY),
            ("净差异 (账单减系统，元)", s["net_diff_cny"], MONEY),
            ("绝对差异合计 (元)", s["abs_diff_total_cny"], MONEY),
            ("舍入前净差异 (元)", s["net_diff_raw"]),
            (
                "超过分户容差的客户数",
                s["accounts_over_tolerance"] if s["tolerances"]["account_tol"] is not None else "未设置",
            ),
            ("差异说明", "先按系统价计算电量影响，再按账单电量计算单价影响。剩余差额单列。"),
            ("量价验算", _product_check(s)),
        ],
    )
    columns = [
        ("account_id", "客户编号", 16),
        ("trade_date", "交易日", 14),
        ("slot", "时段", 9),
        ("item_code", "科目编码", 24),
        ("item_name", "科目名称", 28),
        ("status", "状态", 24),
        ("diagnosis", "诊断", 24),
        ("expected_amount", "系统金额 (元)", 19, MONEY),
        ("statement_amount", "账单金额 (元)", 19, MONEY),
        ("amount_diff", "差异 (元)", 17, MONEY),
        ("amount_diff_raw", "差异原值 (元)", 21),
        ("expected_qty", "系统电量 (MWh)", 20, NUMBER),
        ("statement_qty", "账单电量 (MWh)", 20, NUMBER),
        ("qty_diff", "电量差 (MWh)", 18, NUMBER),
        ("expected_price", "系统单价 (元/MWh)", 22, NUMBER),
        ("statement_price", "账单单价 (元/MWh)", 22, NUMBER),
        ("price_diff", "单价差 (元/MWh)", 21, NUMBER),
        ("qty_effect_cny", "电量影响 (元)", 18, MONEY),
        ("price_effect_cny", "单价影响 (元)", 18, MONEY),
        ("residual_cny", "剩余差额 (元)", 18, MONEY),
        ("expected_row", "系统源行", 12),
        ("statement_row", "账单源行", 12),
        ("hint", "排查建议", 64),
        ("expected_amount_raw", "系统金额原值 (元)", 23),
        ("statement_amount_raw", "账单金额原值 (元)", 23),
    ]
    if s["tolerances"].get("product_tol") is not None:
        columns.extend(
            [
                ("expected_product_diff_cny", "系统金额减量价乘积 (元)", 27, NUMBER),
                ("statement_product_diff_cny", "账单金额减量价乘积 (元)", 27, NUMBER),
            ]
        )
    table(
        book,
        "逐项明细",
        columns,
        report["items"],
        freeze="E2",
        highlight=lambda r: r["status"] not in ("matched", "within_tolerance"),
    )
    if report["by_account"]:
        table(
            book,
            "分户核对",
            [
                ("account_id", "客户编号", 21),
                ("conclusion", "分户结论", 24),
                ("expected_total_cny", "系统合计 (元)", 20, MONEY),
                ("statement_total_cny", "账单合计 (元)", 20, MONEY),
                ("net_diff_raw", "净差原值 (元)", 19, NUMBER),
                ("abs_diff_total_raw", "绝对差额合计 (元)", 22, NUMBER),
                ("total_items", "总项数", 13),
                ("failed_items", "待核项数", 14),
                ("partial_checks", "量价未核全", 16),
            ],
            ({**r, "conclusion": _account_result(r)} for r in report["by_account"]),
            highlight=lambda r: not r["passed"],
        )
    return save_bytes(book)


def _account_result(row):
    if row["within_tolerance"] is False:
        return "分户净差超限"
    if row["failed_items"]:
        return "存在待核项"
    return "已核字段通过" if row["partial_checks"] else "通过"


def reconciliation_markdown(report):
    s = report["summary"]
    lines = [
        "# 结算单对账审计报告",
        "",
        f"> {report['notice']}",
        "",
        f"**{_conclusion(s)}**。逐项一致率 {s['match_rate']}，部分量价未核 {s['partial_checks']} 项。",
        f"精确匹配 {s['matched']} 项，容差内 {s['within_tolerance']} 项，超差 {s['mismatch']} 项，"
        f"账单缺失 {s['missing_in_statement']} 项，系统缺失 {s['missing_in_expected']} 项。",
        "",
        f"- 来源为 {md_text(_sources(report))}",
        f"- 容差为 {_tolerances(s)}",
        f"- 量价验算　{_product_check(s)}",
        f"- 系统合计 {s['expected_total_cny']} 元，账单合计 {s['statement_total_cny']} 元",
        f"- 账单减系统为 {s['net_diff_raw']} 元，绝对差异合计 {s['abs_diff_total_raw']} 元",
    ]
    if report["by_account"]:
        lines.extend(
            [
                "",
                "## 分户核对",
                "",
                "| 客户 | 分户结论 | 系统合计 | 账单合计 | 净差原值 | 绝对差额合计 | 待核项 |",
                "|---|---|---:|---:|---:|---:|---:|",
            ]
        )
        for row in report["by_account"]:
            values = (
                row["account_id"],
                _account_result(row),
                row["expected_total_cny"],
                row["statement_total_cny"],
                row["net_diff_raw"],
                row["abs_diff_total_raw"],
                row["failed_items"],
            )
            lines.append("| " + " | ".join(md_text(v) for v in values) + " |")
    lines.extend(
        [
            "",
            "## 逐项明细",
            "",
            "| 客户 | 日期 | 时段 | 科目 | 状态 | 系统金额 | 账单金额 | 差异原值 | 系统/账单源行 | 建议 |",
            "|---|---|---:|---|---|---:|---:|---:|---|---|",
        ]
    )
    for item in report["items"]:
        values = (
            item["account_id"],
            item["trade_date"],
            item["slot"],
            item["item_code"] + " " + item["item_name"],
            item["status"],
            item["expected_amount"],
            item["statement_amount"],
            item["amount_diff_raw"],
            f"{item['expected_row'] or '—'}/{item['statement_row'] or '—'}",
            item["hint"],
        )
        lines.append("| " + " | ".join(md_text(v) for v in values) + " |")
    return "\n".join(lines) + "\n"


def portfolio_xlsx(report):
    book = workbook()
    s, pack = report["summary"], report["rule_pack"]
    overview(
        book,
        "组合汇总",
        [
            ("适用范围", report["notice"]),
            ("规则包", _sources(report)),
            ("客户数", s["account_count"]),
            ("总实际用电量 (MWh)", s["total_actual_mwh"], NUMBER),
            ("总申报电量 (MWh)", s["total_declared_mwh"], NUMBER),
            ("加权批发均价 (元/MWh)", s["avg_wholesale_price_cny_mwh"], NUMBER),
            ("加权零售均价 (元/MWh)", s["avg_retail_price_cny_mwh"], NUMBER),
            ("电能量零售收入 (元)", s["retail_energy_revenue_cny"], MONEY),
            ("电能量批发成本 (元)", s["wholesale_energy_cost_cny"], MONEY),
            ("线损分摊成本 (元)", s["line_loss_cost_cny"], MONEY),
            ("代收代付附加费 (元)", s["passthrough_fee_cny"], MONEY),
            ("偏差考核费用 (元)", s["deviation_penalty_cny"], MONEY),
            ("组合收入 (元)", s["total_revenue_cny"], MONEY),
            ("组合成本 (元)", s["total_cost_cny"], MONEY),
            ("组合总毛利 (元)", s["gross_margin_cny"], MONEY),
            ("单位毛利 (元/MWh)", s["unit_margin_cny_mwh"], MONEY),
            ("逐户取整应收合计 (元)", s["billed_total_cny"], MONEY),
            ("逐户与组合舍入差 (元)", s["billing_rounding_diff_cny"], MONEY),
            ("负毛利客户数", s["negative_margin_accounts"]),
            ("高偏差客户数", s["high_deviation_accounts"]),
            ("缺少申报客户数", s["missing_declaration_accounts"]),
            ("偏差预警阈值", s["high_deviation_alert_ratio"], PERCENT),
            ("偏差口径", "逐时段" if pack["deviation_basis"] == "slot" else "整期"),
            ("偏差带", pack["deviation_band_ratio"], PERCENT),
            ("偏差考核单价 (元/MWh)", pack["deviation_penalty_cny_mwh"], NUMBER),
            ("线损率", pack["line_loss_rate"], PERCENT),
            ("输配单价 (元/MWh)", pack["td_tariff_cny_mwh"], NUMBER),
            ("基金单价 (元/MWh)", pack["gov_funds_cny_mwh"], NUMBER),
            ("辅助服务分摊 (元/MWh)", pack["ancillary_fee_cny_mwh"], NUMBER),
            ("分时口径", PERIOD_NOTE if "periods" in report["accounts"][0] else "未请求逐时段费用明细"),
        ],
    )
    columns = [
        ("account_id", "客户编号", 15),
        ("name", "客户名称", 22),
        ("contract_type", "套餐类型", 22),
        ("actual_mwh", "实际电量 (MWh)", 18, NUMBER),
        ("declared_mwh", "申报电量 (MWh)", 18, NUMBER),
        ("deviation_ratio", "偏差率", 14, PERCENT),
        ("worst_deviation_slot", "最大偏差时段", 16),
        ("absolute_slot_deviation_mwh", "逐段绝对偏差合计 (MWh)", 22, NUMBER),
        ("excess_deviation_mwh", "超带电量 (MWh)", 18, NUMBER),
        ("retail_energy_revenue_cny", "零售电费 (元)", 18, MONEY),
        ("wholesale_energy_cost_cny", "批发成本 (元)", 18, MONEY),
        ("line_loss_cost_cny", "线损 (元)", 16, MONEY),
        ("passthrough_fee_cny", "代收代付 (元)", 18, MONEY),
        ("deviation_penalty_cny", "偏差考核 (元)", 18, MONEY),
        ("total_revenue_cny", "客户应收 (元)", 18, MONEY),
        ("total_cost_cny", "总成本 (元)", 18, MONEY),
        ("gross_margin_cny", "毛利 (元)", 18, MONEY),
        ("unit_margin_cny_mwh", "单位毛利 (元/MWh)", 22, MONEY),
        ("flags", "风险标签", 46),
    ]
    rows = ({**r, "flags": ", ".join(r["risk_flags"])} for r in report["accounts"])
    table(
        book,
        "客户明细",
        columns,
        rows,
        freeze="C2",
        highlight=lambda r: "negative_margin" in r["risk_flags"],
    )
    table(
        book,
        "异常预警",
        [
            ("account_id", "客户编号", 18),
            ("name", "客户名称", 25),
            ("type", "预警类型", 28),
            ("message", "说明", 66),
        ],
        report["alerts"],
    )
    if "periods" in report["accounts"][0]:
        table(
            book,
            "分时费用",
            [
                ("account_id", "客户编号", 18),
                ("slot", "时段", 10),
                ("period_type", "时段类型", 14),
                ("actual_mwh", "实际 (MWh)", 16, NUMBER),
                ("declared_mwh", "申报 (MWh)", 16, NUMBER),
                ("deviation_mwh", "实际减申报 (MWh)", 21, NUMBER),
                ("retail_price_cny_mwh", "零售价 (元/MWh)", 21, NUMBER),
                ("wholesale_price_cny_mwh", "批发价 (元/MWh)", 21, NUMBER),
                ("retail_energy_revenue_cny", "零售电费 (元)", 18, NUMBER),
                ("wholesale_energy_cost_cny", "批发成本 (元)", 18, NUMBER),
                ("line_loss_cost_cny", "线损 (元)", 16, NUMBER),
                ("passthrough_fee_cny", "代收代付 (元)", 18, NUMBER),
                ("total_revenue_cny", "应收 (元)", 18, NUMBER),
                ("margin_before_penalty_cny", "考核前毛利 (元)", 20, NUMBER),
                ("excess_deviation_mwh", "超带电量 (MWh)", 20, NUMBER),
                ("deviation_penalty_cny", "偏差考核 (元)", 18, NUMBER),
                ("gross_margin_cny", "考核后毛利 (元)", 20, NUMBER),
            ],
            _periods(report),
            freeze="C2",
            highlight=lambda r: Decimal(r["gross_margin_cny"] or r["margin_before_penalty_cny"]) < 0,
        )
    return save_bytes(book)


def _periods(report):
    for account in report["accounts"]:
        for period in account["periods"]:
            yield {"account_id": account["account_id"], **period}


def portfolio_markdown(report):
    s = report["summary"]
    basis = "逐时段" if report["rule_pack"]["deviation_basis"] == "slot" else "整期"
    lines = [
        "# 零售组合结算与毛利风险报告",
        "",
        f"> {report['notice']}",
        "",
        f"共 {s['account_count']} 户，总用电量 {s['total_actual_mwh']} MWh，偏差按{basis}考核。",
        f"组合毛利 **{s['gross_margin_cny']} 元**，缺少申报 {s['missing_declaration_accounts']} 户。",
        "",
        f"- 参数包为 {md_text(_sources(report))}",
        f"- 逐户应收合计 {s['billed_total_cny']} 元，逐户与组合舍入差 {s['billing_rounding_diff_cny']} 元",
        f"- 总收入 {s['total_revenue_cny']} 元，总成本 {s['total_cost_cny']} 元，含代收代付 {s['passthrough_fee_cny']} 元",
        "",
        "## 客户明细",
        "",
        "| 客户 | 套餐 | 电量 (MWh) | 应收 (元) | 批发成本 (元) | 偏差考核 (元) | 毛利 (元) | 风险 |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for a in report["accounts"]:
        values = (
            a["account_id"] + " " + a["name"],
            a["contract_type"],
            a["actual_mwh"],
            a["total_revenue_cny"],
            a["wholesale_energy_cost_cny"],
            a["deviation_penalty_cny"],
            a["gross_margin_cny"],
            ", ".join(a["risk_flags"]),
        )
        lines.append("| " + " | ".join(md_text(v) for v in values) + " |")
    if report["alerts"]:
        lines.extend(["", "## 异常预警", ""])
        for alert in report["alerts"]:
            lines.append(f"- {md_text(alert['account_id'])} {md_text(alert['message'])}")
    if "periods" in report["accounts"][0]:
        lines.extend(
            [
                "",
                "## 分时费用",
                "",
                PERIOD_NOTE,
                "",
                "| 客户 | 时段 | 实际 MWh | 申报 MWh | 应收 | 批发成本 | 线损 | 考核前毛利 | 考核费 | 考核后毛利 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in _periods(report):
            fields = (
                "account_id",
                "slot",
                "actual_mwh",
                "declared_mwh",
                "total_revenue_cny",
                "wholesale_energy_cost_cny",
                "line_loss_cost_cny",
                "margin_before_penalty_cny",
                "deviation_penalty_cny",
                "gross_margin_cny",
            )
            lines.append("| " + " | ".join(md_text(row[k]) for k in fields) + " |")
    return "\n".join(lines) + "\n"


def render_report(kind, report, fmt):
    if fmt == "xlsx":
        return reconciliation_xlsx(report) if kind == "reconcile" else portfolio_xlsx(report)
    text = reconciliation_markdown(report) if kind == "reconcile" else portfolio_markdown(report)
    return text.encode("utf-8")
