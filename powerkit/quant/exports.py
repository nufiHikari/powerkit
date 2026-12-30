"""储能收益与滚动回测的复核底稿。仅使用本轮报告，不在渲染时读取行情。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from powerkit.report_tables import MONEY, NUMBER, PERCENT, overview, save_bytes, table, workbook

_STRATEGIES = {
    "fixed_window": "固定窗口",
    "ex_ante_plan": "预测调度",
    "hindsight_upper_bound": "事后上限",
}
_MODELS = {
    "lag_1d": "昨日同时段",
    "lag_7d": "上周同时段",
    "similar_day_weighted": "相似日加权",
    "ridge_regression": "岭回归",
}


def _source(report):
    src = report.get("source")
    if not src:
        return []
    return [
        ("省份", src.get("province")),
        ("行情来源", src.get("source_id")),
        ("库内数据版本", src.get("data_version")),
        ("样本区间", f"{src['start_date']} 至 {src['end_date']}"),
        ("时段依据", src["time_basis"]),
        ("每天点数", src["slots_per_day"]),
        ("时间标签", {"start": "起点", "end": "终点"}.get(src["time_label"], "按编号或行序")),
        (
            "原表头 → 标准字段",
            "、".join(f"{v} → {k}" for k, v in src["column_mapping"].items()) or "使用标准列",
        ),
        ("元/kWh 已乘 1000 至元/MWh", "、".join(src["scaled_from_kwh"]) or "无"),
        ("样本点数", src["row_count"]),
    ]


def _strategy_rows(report, detail=None):
    for key, strategy in report["strategies"].items():
        name = _STRATEGIES[key]
        if key == "ex_ante_plan" and report["forecast_mode"] == "perfect_proxy":
            name = "实价代入（事后）"
        for row in strategy[detail] if detail else (strategy,):
            yield {"name": name, **row}


def _periods(report):
    assumptions = report["assumptions"]
    start = date.fromisoformat(assumptions["start_date"]) if assumptions["start_date"] else None
    slots = int(24 / Decimal(assumptions["dt_hours"]))
    for row in _strategy_rows(report, "periods"):
        day, point = divmod(row["slot"] - 1, slots)
        row["date"] = (start + timedelta(days=day)).isoformat() if start else f"第 {day + 1} 天"
        row["point"] = point + 1
        # 效率除法会产生循环小数。Excel 明细保留 8 位小数，JSON 仍保留原值。
        for field in ("charge_mw", "discharge_mw", "cash_flow", "loss_mwh", "net_load_mw"):
            if row[field] is not None:
                number = Decimal(row[field])
                row[field] = format(number, ".8f") if number.as_tuple().exponent < -8 else number
        yield row


def _risk_rows(risk):
    if risk:
        yield "计划套利亏损天数", risk["loss_days"]
        yield "最长连续亏损天数", risk["longest_loss_streak"]
        yield "最低套利收益日", risk["worst_day"]
        yield "最低单日套利收益（元）", risk["worst_day_arbitrage_cny"], MONEY
        yield "累计套利最大回撤（元）", risk["max_drawdown_cny"], MONEY
        yield "最大回撤起点", risk["drawdown_start"]
        yield "最大回撤低点", risk["drawdown_end"]
        yield "回撤口径", "从期初零余额起算，按日末未舍入累计套利收益的历史最高值减当日余额。"


def _storage_sheets(book, report):
    a, prices = report["assumptions"], report["spread_stats"]
    plan = report["strategies"]["ex_ante_plan"]
    proxy = report["forecast_mode"] == "perfect_proxy"
    risk = report.get("daily_risk")
    src = report.get("source", {})
    overview(
        book,
        "储能测算",
        [
            ("调度依据", "实现价格代入，计划值仅为事后上限" if proxy else "外部预测，按实现电价结算"),
            ("样本净收益（元）", plan["net_profit_cny"], MONEY),
            ("年化净额（元）", plan["annualized_net_cny"], MONEY),
            ("静态回收期（年）", plan["simple_payback_years"], NUMBER),
            ("说明", report["notice"]),
            *(("注意", warning) for warning in report["warnings"]),
            (
                "明细口径",
                "逐日、逐时段现金流仅扣除磨损及可变运维。净收益另计需量变化、站用电与日历衰减。",
            ),
            (
                "年化口径",
                "将净收益除以 1 加税率，再按 365 天等比例外推。跨期能量不闭合或不足整日时留空。",
            ),
            *_source(report),
            ("起始日", a["start_date"]),
            ("样本天数", a["total_days"], NUMBER),
            ("实现电价列", src.get("price_col")),
            ("预测电价列", src.get("forecast_col")),
            ("调度周期", "逐日" if report["mode"] == "daily" else "全周期"),
            ("时段长度（小时）", a["dt_hours"], NUMBER),
            ("功率（MW）", a["power_mw"], NUMBER),
            ("可用容量（MWh）", a["usable_capacity_mwh"], NUMBER),
            ("能量下限（MWh）", a["energy_min_mwh"], NUMBER),
            ("能量上限（MWh）", a["energy_max_mwh"], NUMBER),
            ("能量步长（MWh）", a["energy_step_mwh"], NUMBER),
            ("期初能量（MWh）", a["initial_mwh"], NUMBER),
            ("期末能量（MWh）", a["terminal_mwh"], NUMBER),
            ("充电效率", a["eta_c"], PERCENT),
            ("放电效率", a["eta_d"], PERCENT),
            ("单位造价（元/kWh）", a["capex_cny_per_kwh"], NUMBER),
            ("总投资（元）", a["capex_total_cny"], MONEY),
            ("置换比例", a["replacement_fraction"], PERCENT),
            ("循环寿命（次）", a["cycle_life"], NUMBER),
            ("磨损成本来源", a["wear_cost_source"]),
            ("磨损（元/MWh）", a["wear_cost_cny_per_mwh"], NUMBER),
            ("可变运维（元/MWh）", a["om_var_cny_per_mwh"], NUMBER),
            ("综合放电成本（元/MWh）", a["effective_wear_cost_cny_per_mwh"], NUMBER),
            ("日历衰减（%/年）", a["calendar_degradation_pct_per_year"], NUMBER),
            ("站用功率（MW）", a["auxiliary_loss_mw"], NUMBER),
            ("站用电价（元/MWh）", a["aux_tariff_cny_per_mwh"], NUMBER),
            ("需量费（元/kW/月）", a["demand_charge_cny_per_kw_month"], NUMBER),
            ("需量账期", "自然月" if a["demand_basis"] == "calendar_month" else "连续 30 天"),
            ("税率", a["vat_rate"], PERCENT),
            ("最低价（元/MWh）", prices["min_price"], NUMBER),
            ("最高价（元/MWh）", prices["max_price"], NUMBER),
            ("日均峰谷差（元/MWh）", prices["mean_daily_spread"], NUMBER),
            ("负电价小时数", prices["negative_price_hours"], NUMBER),
            ("尖峰阈值（元/MWh）", prices["spike_threshold"], NUMBER),
            ("尖峰小时数", prices["spike_hours"], NUMBER),
            *_risk_rows(risk),
        ],
    )
    table(
        book,
        "策略比较",
        [
            ("name", "策略", 23),
            ("net_profit_cny", "净收益（元）", 18, MONEY),
            ("gross_arbitrage_cny", "价差收益（元）", 18, MONEY),
            ("wear_cost_cny", "磨损及运维（元）", 20, MONEY),
            ("demand_shaving_cny", "需量变化收益（元）", 22, MONEY),
            ("aux_cost_cny", "站用电（元）", 17, MONEY),
            ("calendar_degradation_cost_cny", "日历衰减（元）", 18, MONEY),
            ("pre_tax_net_profit_cny", "除税净额（元）", 18, MONEY),
            ("annualized_net_cny", "年化净额（元）", 18, MONEY),
            ("simple_payback_years", "静态回收期（年）", 20, NUMBER),
            ("charged_mwh", "充电量（MWh）", 19, NUMBER),
            ("discharged_mwh", "放电量（MWh）", 19, NUMBER),
            ("loss_mwh", "损耗（MWh）", 17, NUMBER),
            ("equivalent_full_cycles", "等效循环", 16, NUMBER),
            ("realized_rte", "充放效率", 15, PERCENT),
            ("capture_ratio", "扣磨损后捕获率", 19, PERCENT),
        ],
        _strategy_rows(report),
        highlight=lambda r: Decimal(r["net_profit_cny"]) < 0,
    )
    if report["daily_breakdown"]:
        table(
            book,
            "逐日套利",
            [
                ("day_index", "序号", 10),
                ("trade_date", "交易日", 16),
                ("slots", "点数", 10),
                ("spread", "价差（元/MWh）", 20, NUMBER),
                ("ex_ante_net_cny", "实价代入（元）" if proxy else "预测调度（元）", 18, MONEY),
                ("hindsight_net_cny", "事后上限（元）", 18, MONEY),
                ("ex_ante_cycles", "计划等效循环", 16, NUMBER),
                ("initial_mwh", "期初能量（MWh）", 20, NUMBER),
                ("terminal_mwh", "期末能量（MWh）", 20, NUMBER),
                ("fixed_net_cny", "固定窗口（元）", 18, MONEY),
            ]
            + (
                [
                    ("cumulative_arbitrage_cny", "累计计划套利（元）", 22, MONEY),
                    ("drawdown_cny", "日末回撤（元）", 18, MONEY),
                ]
                if risk
                else []
            ),
            report["daily_breakdown"],
            freeze="C2",
            highlight=lambda r: r["loss_day"] if risk else Decimal(r["ex_ante_net_cny"]) < 0,
        )
    if plan["demand_periods"]:
        table(
            book,
            "分期需量",
            [
                ("name", "策略", 23),
                ("period", "账期", 16),
                ("coverage", "覆盖率", 14, PERCENT),
                ("baseline_peak_mw", "原需量（MW）", 17, NUMBER),
                ("net_peak_mw", "调整后（MW）", 18, NUMBER),
                ("demand_shaving_cny", "需量变化收益（元）", 23, MONEY),
            ],
            _strategy_rows(report, "demand_periods"),
            highlight=lambda r: Decimal(r["demand_shaving_cny"]) < 0,
        )
    if "periods" in plan:
        table(
            book,
            "调度明细",
            [
                ("name", "策略", 23),
                ("date", "交易日", 16),
                ("point", "时段", 9),
                ("price", "实现价（元/MWh）", 21, NUMBER),
                ("forecast_price", "外部预测（元/MWh）", 22, NUMBER),
                ("charge_mw", "充电（MW）", 16, NUMBER),
                ("discharge_mw", "放电（MW）", 16, NUMBER),
                ("soc_mwh", "期末能量（MWh）", 20, NUMBER),
                ("loss_mwh", "损耗（MWh）", 17, NUMBER),
                ("cash_flow", "套利现金流（元）", 22, NUMBER),
                ("baseline_load_mw", "基线负荷（MW）", 20, NUMBER),
                ("net_load_mw", "净负荷（MW）", 20, NUMBER),
            ],
            _periods(report),
            freeze="D2",
        )


def storage_xlsx(report):
    book = workbook()
    _storage_sheets(book, report)
    return save_bytes(book)


def backtest_xlsx(report):
    book = workbook()
    a = report["assumptions"]
    full = "predictions" in report
    overview(
        book,
        "电价回测",
        [
            ("预测目标", report["target_col"]),
            ("测试期", f"{report['test_start']} 至 {report['test_end']}"),
            ("训练窗口（天）", report["train_days"]),
            ("样本外天数", report["test_days"]),
            ("测试点数", report["test_points"]),
            ("事后最低 MAE", _MODELS[report["best_model"]]),
            ("比较基准", _MODELS.get(report["benchmark_model"])),
            ("事前指定储能回放模型", _MODELS.get(report.get("storage_model"))),
            ("预测明细范围", "全部模型与测试日" if full else "仅事后最低 MAE 模型的最后一个测试日"),
            ("说明", report["notice"]),
            *(("注意", warning) for warning in report["warnings"]),
            *_source(report),
            ("岭回归正则系数", a["ridge_alpha"], NUMBER),
            ("相似日衰减系数", a["similar_decay"], NUMBER),
            ("岭回归降级到昨日值", "、".join(report["ridge_fallback_dates"]) or "无"),
            (
                "外生列实际使用天数",
                "、".join(f"{k} {v} 天" for k, v in report["exog_feature_days"].items()) or "无",
            ),
            ("残差校准窗口（天）", a["calibration_days"]),
            ("最少校准点数", a["min_calib_residuals"]),
            ("区间口径", "P10–P90 用此前样本外残差校准，区间指标只统计有区间的测试点。"),
            (
                "误差口径",
                "MASE 按各折训练集的昨日同期误差缩放，相对 MAE 与测试期基准比较，DM 按天汇总损失。",
            ),
        ],
    )
    table(
        book,
        "模型比较",
        [
            ("name", "模型", 18),
            ("model", "模型编号", 25),
            ("mae", "MAE（元/MWh）", 19, NUMBER),
            ("rmse", "RMSE（元/MWh）", 20, NUMBER),
            ("smape", "sMAPE（%）", 16, NUMBER),
            ("mase", "MASE", 14, NUMBER),
            ("relative_mae", "相对 MAE", 16, NUMBER),
            ("picp_80", "80% 区间覆盖率", 19, PERCENT),
            ("band_points", "有效区间点数", 17),
            ("avg_interval_width", "平均区间宽度", 18, NUMBER),
            ("pinball_loss_mean", "平均分位数损失", 18, NUMBER),
            ("dm_stat", "DM 统计量", 16, NUMBER),
            ("dm_pvalue", "DM 双侧 p 值", 17, NUMBER),
        ],
        ({"name": _MODELS[row["model"]], **row} for row in report["leaderboard"]),
    )
    rows = report.get("predictions") or {report["best_model"]: report["sample_predictions"]}
    table(
        book,
        "预测明细" if full else "末日预测样本",
        [
            ("model", "模型编号", 25),
            ("date", "交易日", 16),
            ("slot", "时段", 9),
            ("actual", "实现价（元/MWh）", 21, NUMBER),
            ("predicted", "预测价（元/MWh）", 21, NUMBER),
            ("p10", "P10", 16, NUMBER),
            ("p50", "P50", 16, NUMBER),
            ("p90", "P90", 16, NUMBER),
        ],
        ({"model": model, **row} for model, points in rows.items() for row in points),
        freeze="D2",
    )
    if "storage" in report:
        _storage_sheets(book, report["storage"])
    return save_bytes(book)
