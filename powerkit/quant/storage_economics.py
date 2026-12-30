"""价格接受者储能测算。调度、电量、费用均沿用 Decimal，展示时才舍入。"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Any

import numpy as np

from powerkit.datasource.store import MarketDataStore
from powerkit.engine.storage_dispatch import dispatch_storage
from powerkit.inputs import decimal_value as _dec
from powerkit.inputs import require_fields, text_value
from powerkit.models import (
    PowerInputError,
    PowerLimitError,
    decimal_text,
    money_text,
)
from powerkit.quant.fields import STORAGE_FIELDS
from powerkit.quant.grid import (
    MAX_POINTS,
    canonical_column,
    check_coverage,
    mark_store_source,
    market_source,
    normalize_grid,
    validate_query,
)

QUANT_STORAGE_NOTICE = (
    "按外生电价测算，调度目标为电费价差扣除放电磨损和可变运维。"
    "需量费只做事后评估。年化为样本线性外推，未考虑融资、辅助服务或省级结算规则。"
)
STRATEGIES = ("fixed_window", "ex_ante_plan", "hindsight_upper_bound")
ZERO = Decimal(0)
ONE = Decimal(1)
THOUSAND = Decimal(1000)


def _round_str(value: Decimal | None, places: int = 4) -> str | None:
    return None if value is None else decimal_text(Decimal(money_text(value, places)))


def _money(value: Decimal | None) -> str | None:
    return None if value is None else money_text(value)


def _series(raw, name, size=None):
    if not isinstance(raw, list) or not raw or (size is not None and len(raw) != size):
        raise PowerInputError(f"{name} 须为与 prices 等长的非空数组", code="INVALID_PARAMS")
    return [_dec(v, f"{name}[{i}]") for i, v in enumerate(raw)]


def _compute_spread_stats(
    prices: list[Decimal],
    dt_hours: Decimal,
    slots_per_day: int,
    spike_threshold: Decimal | None,
) -> dict[str, Any]:
    arr = np.array([float(p) for p in prices], dtype=float)
    dt_f = float(dt_hours)
    neg_hours = float(np.sum(arr < 0) * dt_f)
    if spike_threshold is not None:
        spike_th = float(spike_threshold)
    else:
        spike_th = float(np.percentile(arr, 90)) if len(arr) >= 10 else float(np.max(arr))
    spike_hours = float(np.sum(arr >= spike_th) * dt_f)

    daily_spreads: list[float] = []
    for i in range(0, len(arr), slots_per_day):
        daily_spreads.append(float(np.ptp(arr[i : i + slots_per_day])))

    return {
        "slot_count": len(prices),
        "total_hours": round(len(prices) * dt_f, 4),
        "min_price": round(float(np.min(arr)), 4),
        "p10_price": round(float(np.percentile(arr, 10)), 4),
        "median_price": round(float(np.percentile(arr, 50)), 4),
        "mean_price": round(float(np.mean(arr)), 4),
        "p90_price": round(float(np.percentile(arr, 90)), 4),
        "max_price": round(float(np.max(arr)), 4),
        "overall_spread": round(float(np.max(arr) - np.min(arr)), 4),
        "mean_daily_spread": round(float(np.mean(daily_spreads)), 4) if daily_spreads else 0.0,
        "median_daily_spread": round(float(np.median(daily_spreads)), 4) if daily_spreads else 0.0,
        "negative_price_hours": round(neg_hours, 4),
        "spike_threshold": round(spike_th, 4),
        "spike_hours": round(spike_hours, 4),
    }


@dataclass
class _Totals:
    charged: Decimal = ZERO
    discharged: Decimal = ZERO
    lost: Decimal = ZERO
    gross: Decimal = ZERO
    active_slots: int = 0
    # 账期 -> 原需量、用储后需量、已覆盖小时数、整月小时数
    peaks: dict[str, tuple[Decimal, Decimal, Decimal, int]] = field(default_factory=dict)
    periods: list[dict] = field(default_factory=list)

    def add(self, rows, offset, p, load, aux, billing, include_periods, forecast):
        dt = p["dt_hours"]
        for index, row in enumerate(rows, offset):
            charge, discharge = row["charge_mw"], row["discharge_mw"]
            self.charged += charge * dt
            self.discharged += discharge * dt
            self.lost += row["loss_mwh"]
            self.gross += (discharge - charge) * dt * row["price"]
            self.active_slots += int(charge > 0 or discharge > 0)
            if load is not None:
                month, hours = billing[index]
                original, adjusted, covered, _ = self.peaks.get(month, (ZERO, ZERO, ZERO, hours))
                net_load = load[index] + charge - discharge + aux
                self.peaks[month] = (
                    max(original, load[index]),
                    max(adjusted, net_load),
                    covered + dt,
                    hours,
                )
            if include_periods:
                self.periods.append(
                    {
                        "slot": index + 1,
                        "forecast_price": decimal_text(forecast[index])
                        if forecast is not None
                        else None,
                        "baseline_load_mw": decimal_text(load[index]) if load is not None else None,
                        "net_load_mw": decimal_text(net_load) if load is not None else None,
                        **{k: decimal_text(v) for k, v in row.items()},
                    }
                )


def _billing_periods(start, count, dt):
    # 有日期时按自然月，无日期时按连续 30 天估算。短样本按覆盖时长等比例折算。
    days = {}
    for i in range(count):
        day = int((dt * i) // 24)
        if day not in days:
            if start is None:
                days[day] = (f"period_{1 + day // 30}", 30 * 24)
            else:
                current = start + timedelta(days=day)
                days[day] = (current.isoformat()[:7], monthrange(current.year, current.month)[1] * 24)
        yield days[day]


def _summarize(
    totals,
    *,
    p,
    count,
    capacity,
    demand_rate,
    calendar_cost,
    aux_cost,
    vat,
    capex,
    upper_bound,
    closed,
    annualize,
    include_periods,
):
    hours = p["dt_hours"] * count
    days = hours / 24
    dis = totals.discharged
    cycles = dis / capacity
    wear = dis * p["wear_cost"]
    margin = totals.gross - wear
    demand = reduction = ZERO
    months = []
    for month, (before, after, covered, full) in totals.peaks.items():
        # 保留负值。若充电抬高最大需量，要计入新增成本。
        change = before - after
        saving = change * THOUSAND * demand_rate * covered / full
        demand += saving
        reduction += change * covered / hours
        months.append(
            {
                "period": month,
                "baseline_peak_mw": _round_str(before),
                "net_peak_mw": _round_str(after),
                "coverage": _round_str(covered / full),
                "demand_shaving_cny": _money(saving),
            }
        )
    net = margin + demand - calendar_cost - aux_cost
    pre_tax = net / (ONE + vat)
    annual = pre_tax * 365 / days if annualize else None
    result = {
        "charged_mwh": _round_str(totals.charged),
        "discharged_mwh": _round_str(dis),
        "loss_mwh": _round_str(totals.lost),
        "realized_rte": _round_str(dis / totals.charged) if closed and totals.charged else None,
        "equivalent_full_cycles": _round_str(cycles),
        "daily_avg_cycles": _round_str(cycles / days),
        "utilization_rate": _round_str(Decimal(totals.active_slots) / count),
        "peak_reduction_mw": _round_str(reduction),
        "demand_periods": months,
        "gross_arbitrage_cny": _money(totals.gross),
        "wear_cost_cny": _money(wear),
        "arbitrage_after_wear_cny": _money(margin),
        "demand_shaving_cny": _money(demand),
        "aux_cost_cny": _money(aux_cost),
        "calendar_degradation_cost_cny": _money(calendar_cost),
        "net_profit_cny": _money(net),
        "pre_tax_net_profit_cny": _money(pre_tax),
        "profit_per_cycle_cny": _money(net / cycles) if cycles else None,
        "profit_per_mwh_discharged_cny": _money(net / dis) if dis else None,
        "capture_ratio": _round_str(margin / upper_bound) if upper_bound > 0 else None,
        "annualized_net_cny": _money(annual),
        "annualized_net_per_mw_cny": _money(annual / p["power_mw"]) if annual is not None else None,
        "annualized_net_per_mwh_cny": _money(annual / capacity) if annual is not None else None,
        "simple_payback_years": (
            _round_str(capex / annual, 2) if capex and annual is not None and annual > 0 else None
        ),
    }
    if include_periods:
        result["periods"] = totals.periods
    return result


def _daily_risk(days, cash_flows):
    """按未舍入的日末套利现金流计算回撤，首日亏损从期初零余额开始计。"""
    balance = peak = largest = ZERO
    peak_day = "期初"
    drawdown_start = drawdown_end = None
    loss_days = streak = longest = 0
    worst_day = worst = None
    for row, pnl in zip(days, cash_flows, strict=True):
        day = row["trade_date"] or f"第 {row['day_index']} 天"
        balance += pnl
        if balance >= peak:
            peak, peak_day = balance, day
        drawdown = peak - balance
        if drawdown > largest:
            largest, drawdown_start, drawdown_end = drawdown, peak_day, day
        if worst is None or pnl < worst:
            worst, worst_day = pnl, day
        loss_days += pnl < 0
        streak = streak + 1 if pnl < 0 else 0
        longest = max(longest, streak)
        row["loss_day"] = pnl < 0
        row["cumulative_arbitrage_cny"] = _money(balance)
        row["drawdown_cny"] = _money(drawdown)
    return {
        "loss_days": loss_days,
        "longest_loss_streak": longest,
        "worst_day": worst_day,
        "worst_day_arbitrage_cny": _money(worst),
        "max_drawdown_cny": _money(largest),
        "drawdown_start": drawdown_start,
        "drawdown_end": drawdown_end,
    }


def analyze_storage_economics(params: dict[str, Any]) -> dict[str, Any]:
    """对连续的实现电价、可选事前电价评估三种调度策略。"""
    if not isinstance(params, dict):
        raise PowerInputError("params 必须为字典对象", code="INVALID_PARAMS")
    require_fields(params, STORAGE_FIELDS, "储能参数")
    with localcontext() as ctx:
        ctx.prec = 96
        return _analyze(params)


def _analyze(params):
    def value(key, default="0"):
        return _dec(params.get(key, default), key)

    def optional(key):
        return value(key) if params.get(key) is not None else None

    raw = params.get("prices")
    if isinstance(raw, list) and len(raw) > MAX_POINTS:
        raise PowerLimitError("单次储能测算最多支持 150000 点")
    prices = _series(raw, "prices")
    n = len(prices)
    perfect = params.get("forecast_prices") is None
    forecast = prices if perfect else _series(params["forecast_prices"], "forecast_prices", n)
    dt = value("dt_hours", "0.25")
    if not 0 < dt <= 24 or Decimal(24) % dt:
        raise PowerInputError("dt_hours 必须为可整分 24 小时的正数", code="INVALID_PARAMS")
    slots = int(Decimal(24) / dt)
    mode = params.get("mode", "daily" if n > slots else "horizon")
    if mode not in ("daily", "horizon"):
        raise PowerInputError("mode 仅支持 daily 或 horizon", code="INVALID_PARAMS")
    chunk_size = slots if mode == "daily" else n
    if min(chunk_size, n) > 1440:
        raise PowerLimitError("单次调度最多支持 1440 个时段，请使用 daily 或调整步长")
    include_periods = params.get("include_periods", False)
    if not isinstance(include_periods, bool):
        raise PowerInputError("include_periods 须为布尔值", code="INVALID_PARAMS")

    low, high = value("energy_min_mwh"), value("energy_max_mwh", "2")
    capacity = high - low
    initial = value("initial_mwh", low)
    terminal = value("terminal_mwh", initial)
    power, step = value("power_mw", "1"), value("energy_step_mwh", "0.1")
    if capacity <= 0 or power <= 0 or step <= 0 or step > capacity:
        raise PowerInputError("功率、可用容量和步长须为正，步长不得超过可用容量", code="INVALID_PARAMS")
    if n * (1 + int(capacity // step)) > 12_000_000:
        raise PowerLimitError("调度状态数过多，请增大步长或缩短分析区间")
    eta_c, eta_d = value("eta_c", "0.95"), value("eta_d", "0.95")
    if not (0 < eta_c <= 1 and 0 < eta_d <= 1):
        raise PowerInputError("充放效率须在 (0, 1] 内", code="INVALID_PARAMS")

    capex_unit = optional("capex_cny_per_kwh")
    replacement = value("replacement_fraction", "0.6")
    life = value("cycle_life", "6000")
    calendar_pct = value("calendar_degradation_pct_per_year")
    om = value("om_var_cny_per_mwh")
    wear = optional("wear_cost")
    aux = value("auxiliary_loss_mw")
    aux_tariff = optional("aux_tariff_cny_per_mwh")
    rate = value("demand_charge_cny_per_kw_month")
    vat = value("vat_rate")
    if not 0 <= replacement <= 1 or not 0 <= calendar_pct <= 100 or not 0 <= vat <= 1:
        raise PowerInputError("置换比例和税率须在 0–1，日历衰减百分比须在 0–100", code="INVALID_PARAMS")
    if life <= 0 or min(om, aux, rate, wear or ZERO, capex_unit or ZERO) < 0:
        raise PowerInputError(
            "循环寿命须为正，造价、运维、站用功率、需量单价和磨损成本不得为负", code="INVALID_PARAMS"
        )
    if calendar_pct and capex_unit is None:
        raise PowerInputError("计算日历衰减需提供 capex_cny_per_kwh", code="INVALID_PARAMS")
    capex = capacity * THOUSAND * capex_unit if capex_unit is not None else None
    days = dt * n / 24
    calendar_cost = (capex or ZERO) * replacement * calendar_pct / 100 * days / 365
    if wear is None:
        wear = (capex_unit or ZERO) * THOUSAND * replacement / life
        source = "derived_from_capex" if capex is not None else ("om_only" if om else "zero_default")
    else:
        source = "explicit"
    if aux_tariff is None:
        aux_tariff = sum(prices, ZERO) / n
    aux_cost = aux * dt * n * aux_tariff
    p = {
        "power_mw": power,
        "energy_min_mwh": low,
        "energy_max_mwh": high,
        "initial_mwh": initial,
        "energy_step_mwh": step,
        "eta_c": eta_c,
        "eta_d": eta_d,
        "dt_hours": dt,
        "wear_cost": wear + om,
    }
    start = None
    if params.get("start_date") is not None:
        try:
            start = date.fromisoformat(params["start_date"])
            start + timedelta(days=(n - 1) // slots)
        except (ValueError, TypeError, OverflowError) as exc:
            raise PowerInputError("start_date 或样本日期范围无效", code="INVALID_PARAMS") from exc
    load = billing = None
    if params.get("baseline_load_mw") is not None:
        load = _series(params["baseline_load_mw"], "baseline_load_mw", n)
        if min(load) < 0:
            raise PowerInputError("基线用电负荷不得为负", code="INVALID_PARAMS")
        billing = list(_billing_periods(start, n, dt))
    elif rate:
        raise PowerInputError("计算需量费需提供 baseline_load_mw", code="INVALID_PARAMS")

    warnings = []
    if perfect:
        warnings.append("未提供预测电价，计划策略使用实现电价，仅代表事后上限。")
    if capacity % step or power * dt * eta_c < step or power * dt < step * eta_d:
        warnings.append("离散步长限制了可达容量或充放电功率，请核对 energy_step_mwh。")
    closed = terminal == initial
    annualize = closed and n % slots == 0
    if not annualize:
        warnings.append("样本非整日或期末能量与期初不同，不外推年化收益与回收期。")
    elif days < 30:
        warnings.append("样本不足 30 天，年化结果仅供敏感性分析。")
    if rate:
        warnings.append("需量按各账期的样本峰值估算，未覆盖整期时按时长折算，充电增峰计为负收益。")

    totals = {key: _Totals() for key in STRATEGIES}
    daily, cash_flows, fixed_cache = [], [], {}
    for offset in range(0, n, chunk_size):
        end = min(n, offset + chunk_size)
        # 日内策略在相邻两日之间保持同一 SOC，只对最后一段施加指定期末约束。
        target = terminal if end == n else initial
        chunk = prices[offset:end]
        strategies = dispatch_storage(chunk, forecast[offset:end], p, target, fixed_cache=fixed_cache)
        for key, data in strategies.items():
            totals[key].add(
                data["periods"],
                offset,
                p,
                load,
                aux,
                billing,
                include_periods,
                None if perfect else forecast,
            )
        if mode == "daily":
            planned = strategies["ex_ante_plan"]
            cash_flows.append(planned["net_revenue"])
            dis = sum(row["discharge_mw"] * dt for row in planned["periods"])
            daily.append(
                {
                    "day_index": len(daily) + 1,
                    "trade_date": (start + timedelta(days=len(daily))).isoformat() if start else None,
                    "slots": len(chunk),
                    "initial_mwh": decimal_text(initial),
                    "terminal_mwh": decimal_text(target),
                    "spread": _round_str(max(chunk) - min(chunk)),
                    "ex_ante_net_cny": _money(planned["net_revenue"]),
                    "fixed_net_cny": _money(strategies["fixed_window"]["net_revenue"]),
                    "hindsight_net_cny": _money(strategies["hindsight_upper_bound"]["net_revenue"]),
                    "ex_ante_cycles": _round_str(dis / capacity),
                }
            )
    hs = totals["hindsight_upper_bound"]
    upper = hs.gross - hs.discharged * p["wear_cost"]
    # 只对有事前价格、每天能量闭合的整日回放展示损失。实价代入会系统性低估风险。
    risk = _daily_risk(daily, cash_flows) if daily and annualize and not perfect else None
    return {
        "notice": QUANT_STORAGE_NOTICE,
        "warnings": warnings,
        "mode": mode,
        "forecast_mode": "perfect_proxy" if perfect else "provided",
        "assumptions": {
            **{k: decimal_text(v) for k, v in p.items() if k != "wear_cost"},
            "terminal_mwh": decimal_text(terminal),
            "usable_capacity_mwh": decimal_text(capacity),
            "nominal_rte": decimal_text(eta_c * eta_d),
            "capex_cny_per_kwh": decimal_text(capex_unit) if capex_unit is not None else None,
            "wear_cost_cny_per_mwh": _round_str(wear, 8),
            "effective_wear_cost_cny_per_mwh": _round_str(p["wear_cost"], 8),
            "wear_cost_source": source,
            "om_var_cny_per_mwh": decimal_text(om),
            "capex_total_cny": _money(capex),
            "replacement_fraction": decimal_text(replacement),
            "cycle_life": decimal_text(life),
            "calendar_degradation_pct_per_year": decimal_text(calendar_pct),
            "vat_rate": decimal_text(vat),
            "demand_charge_cny_per_kw_month": decimal_text(rate),
            "demand_basis": "calendar_month" if start else "30_day_period",
            "auxiliary_loss_mw": decimal_text(aux),
            "aux_tariff_cny_per_mwh": _round_str(aux_tariff),
            "total_days": _round_str(days, 4),
            "annualization_eligible": annualize,
            "start_date": start.isoformat() if start else None,
        },
        "spread_stats": _compute_spread_stats(prices, dt, slots, optional("spike_threshold")),
        "strategies": {
            key: _summarize(
                total,
                p=p,
                count=n,
                capacity=capacity,
                demand_rate=rate,
                calendar_cost=calendar_cost,
                aux_cost=aux_cost,
                vat=vat,
                capex=capex,
                upper_bound=upper,
                closed=closed,
                annualize=annualize,
                include_periods=include_periods,
            )
            for key, total in totals.items()
        },
        "daily_breakdown": daily,
        "daily_risk": risk,
    }


def analyze_storage_from_store(
    store: MarketDataStore,
    province: str,
    start_date: str,
    end_date: str,
    *,
    price_col: str = "rt_price",
    forecast_col: str | None = "da_price",
    source_id: str | None = None,
    **storage_kwargs: Any,
) -> dict[str, Any]:
    """从单一来源读取完整行情，禁止把缺失预测静默替换为真实电价。"""
    province, start_date, end_date = validate_query(
        province,
        start_date,
        end_date,
        source_id=source_id,
        forecast_col=forecast_col,
    )
    if "prices" in storage_kwargs or "forecast_prices" in storage_kwargs:
        raise PowerInputError("库内行情不能与自带电价数组混用", code="INVALID_PARAMS")
    df = store.query_spot_prices(province, start_date=start_date, end_date=end_date, source_id=source_id)
    check_coverage(df, province, start_date, end_date)
    report = analyze_storage_frame(df, price_col=price_col, forecast_col=forecast_col, **storage_kwargs)
    return mark_store_source(report, df)


def analyze_storage_frame(
    df,
    *,
    price_col: str = "rt_price",
    forecast_col: str | None = "da_price",
    **storage_kwargs,
) -> dict[str, Any]:
    """以输入行情表的交易日和粒度为准，文件输入与数据库查询共享校验。"""
    if storage_kwargs.keys() & {"prices", "forecast_prices", "start_date"}:
        raise PowerInputError("行情表已有电价与时间轴，不可同时指定数组或起始日", code="INVALID_PARAMS")
    df, slots = normalize_grid(df)
    source = market_source(df, "trade_date", slots)
    dt = Decimal(24) / slots
    if "dt_hours" in storage_kwargs and _dec(storage_kwargs["dt_hours"], "dt_hours") != dt:
        raise PowerInputError("dt_hours 与实际行情粒度不符", code="INVALID_PARAMS")

    def raw_values(column):
        text_value(column, "电价或负荷列名", limit=256, required=True)
        if not isinstance(column, str) or not column or column not in df.columns:
            raise PowerInputError(f"缺少数值列 {column!r}", code="INVALID_PARAMS")
        missing = df[column].isna()
        if missing.any():
            index = missing.idxmax()
            raise PowerInputError(
                f"{df.at[index, 'trade_date']} 第 {df.at[index, 'point_id']} 点缺少 {column}",
                code="INVALID_PARAMS",
            )
        # 不在表格和 Decimal 之间做一次 float 往返，保留源文件的有效位。
        return df[column].tolist()

    for column in (price_col, forecast_col):
        if column is not None:
            text_value(column, "电价列名", limit=256, required=True)
            if canonical_column(df, column) in {
                "trade_date",
                "point_id",
                "timestamp",
                "time",
                "is_workday",
                "_source_row",
                "source_id",
                "province",
                "baseline_load_mw",
                "price_gap",
                "is_negative",
                "is_spike",
            }:
                raise PowerInputError(f"{column} 不能用作电价列", code="INVALID_PARAMS")
    if (
        canonical_column(df, price_col) == canonical_column(df, forecast_col)
        or canonical_column(df, forecast_col) == "rt_price"
    ):
        raise PowerInputError(
            "预测列不能用实时电价或与实现电价相同，仅研究上限时请将 forecast_col 设为 null",
            code="INVALID_PARAMS",
        )
    params = {
        **storage_kwargs,
        "prices": raw_values(price_col),
        "dt_hours": dt,
        "start_date": source["start_date"],
    }
    if forecast_col is not None:
        params["forecast_prices"] = raw_values(forecast_col)
    if "baseline_load_mw" in df and "baseline_load_mw" not in params:
        params["baseline_load_mw"] = raw_values("baseline_load_mw")
    result = analyze_storage_economics(params)
    result["source"] = {**source, "price_col": price_col, "forecast_col": forecast_col}
    if source["time_basis"] == "row_order":
        result["warnings"].append("没有时段编号或时间戳，按各交易日原始行序推断时段，请核对顺序。")
    return result
