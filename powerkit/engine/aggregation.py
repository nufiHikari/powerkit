"""按交割日汇总选定的复盘快照。价差排名按影响绝对值，保留原符号。"""

from datetime import date, timedelta
from decimal import Decimal, localcontext
from heapq import nlargest
from typing import NamedTuple

from powerkit.models import PowerBlockedError, PowerInputError, UNVERIFIED_NOTICE, decimal_text


class ScopeKey(NamedTuple):
    market: str
    portfolio_id: str
    price_point: str
    interval_min: int
    model_id: str


SUM_FIELDS = (
    "q_contract", "q_da", "q_actual", "da_adjust_mwh", "rt_deviation_mwh",
    "contract_cost", "da_adjust_cost", "rt_deviation_cost", "total_cost",
    "ref_cost", "spread_effect",
)


def parse_period(start, end):
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first.isoformat() == start and last.isoformat() == end and first <= last:
            return first, last
    except (TypeError, ValueError):
        pass
    raise PowerInputError("日期须为 YYYY-MM-DD 且开始日不晚于结束日", code="INVALID_PARAMS")


def aggregate_reviews(runs, *, market, portfolio_id, price_point, first, last):
    """调用方已按策略选定快照。显式指定的同日冲突不可静默覆盖。"""
    by_day = {}
    scope = None
    for run in runs:
        key = ScopeKey(*(run[field] for field in ScopeKey._fields))
        if (run["operation"] != "review" or key[:3] != (market, portfolio_id, price_point)
                or (scope is not None and key != scope)):
            raise PowerBlockedError("仅可汇总同一口径的复盘快照", code="MIXED_SCOPE")
        scope = key
        day = run["delivery_date"]
        if not first.isoformat() <= day <= last.isoformat() or day in by_day:
            raise PowerInputError("须在日期范围内每天最多指定一个运行", code="INVALID_PARAMS")
        by_day[day] = run

    expected = (last - first).days + 1
    daily, missing = [], []
    totals = dict.fromkeys(SUM_FIELDS, Decimal(0))
    anomalies = []
    with localcontext() as ctx:
        ctx.prec = 64
        for offset in range(expected):
            day = (first + timedelta(days=offset)).isoformat()
            if day not in by_day:
                missing.append(day)
                continue
            run = by_day[day]
            source = {"delivery_date": day, "run_id": run["run_id"]}
            summary = run["result"]["summary"]
            daily.append({**source, **summary})
            for field in SUM_FIELDS:
                totals[field] += Decimal(summary[field])
            for slot in run["result"]["slots"]:
                effect = Decimal(slot["spread_effect"])
                if effect:
                    anomalies.append({
                        **source, "slot": slot["slot"], "source_rows": slot["source_rows"],
                        "spread_effect": slot["spread_effect"],
                        "abs_spread_effect": decimal_text(effect.copy_abs()),
                    })

        actual = totals["q_actual"]
        average = decimal_text(totals["total_cost"] / actual) if actual else None
        coverage = decimal_text(Decimal(len(daily)) / expected)

    return {
        "market": market, "portfolio_id": portfolio_id, "price_point": price_point,
        "interval_min": scope.interval_min if scope else None,
        "model_id": scope.model_id if scope else None,
        "start": first.isoformat(), "end": last.isoformat(), "notice": UNVERIFIED_NOTICE,
        "days_covered": len(daily), "days_expected": expected, "coverage_ratio": coverage,
        "missing_dates": missing, "daily": daily,
        **{field: decimal_text(value) for field, value in totals.items()},
        "weighted_avg_cost": average,
        "top_cost_days": nlargest(5, daily, key=lambda d: Decimal(d["total_cost"])),
        "top_spread_days": nlargest(5, daily, key=lambda d: Decimal(d["spread_effect"]).copy_abs()),
        "top_anomaly_slots": nlargest(10, anomalies, key=lambda s: Decimal(s["abs_spread_effect"])),
    }
