"""七个有效日同时段预测与逐日事前回测。"""

from datetime import timedelta
from decimal import Decimal, localcontext
from functools import lru_cache
from statistics import median

from powerkit.engine.aggregation import parse_period
from powerkit.engine.history import History
from powerkit.models import PowerInputError, UNVERIFIED_NOTICE, decimal_text
from powerkit.timegrid import SHANGHAI, delivery_midnight, parse_aware_datetime, slot_count


def _predict(history, rows, day, cutoff, method, same_day_type):
    sources = history.previous_seven(day, cutoff, same_day_type)
    result = dict(delivery_date=day.isoformat(), cutoff=cutoff.isoformat(), sources=sources)
    if len(sources) < 7:
        return dict(result, status="insufficient_history", slots=[])
    slots = []
    for group in zip(*(rows(s["dataset_id"]) for s in sources), strict=True):
        values = [row.q_actual for row in group]
        prediction = median(values) if method == "median" else sum(values) / 7
        slots.append({"slot": group[0].slot, "q_forecast": decimal_text(prediction)})
    return dict(result, status="ok", slots=slots)


def _evaluate(history, rows, first, last, cutoff, evaluation, method, same_day_type):
    expected = (last - first).days + 1
    daily = []
    error = actual = impact = Decimal(0)
    count = covered = 0
    for offset in range(expected):
        step = timedelta(days=offset)
        day = first + step
        forecast = _predict(history, rows, day, cutoff + step, method, same_day_type)
        daily.append(forecast)
        if forecast["status"] != "ok":
            continue
        source = history.latest(day, evaluation)
        if not source:
            forecast["status"] = "missing_actual"
            continue
        forecast["actual_source"] = source
        covered += 1
        day_impact = Decimal(0)
        for slot, row in zip(forecast["slots"], rows(source["dataset_id"]), strict=True):
            prediction = Decimal(slot["q_forecast"])
            error += abs(prediction - row.q_actual)
            actual += abs(row.q_actual)
            # 合约与实际用电固定，替换日前电量后的成本差。
            day_impact += (prediction - row.q_da) * (row.p_da - row.p_rt)
            count += 1
        forecast["cost_impact_cny"] = decimal_text(day_impact)
        impact += day_impact
    return dict(start=first.isoformat(), end=last.isoformat(), evaluation_at=evaluation.isoformat(),
                daily=daily, days_covered=covered, days_expected=expected,
                coverage_ratio=decimal_text(Decimal(covered) / expected),
                mae_mwh=decimal_text(error / count) if count else None,
                wape=decimal_text(error / actual) if actual else None,
                cost_impact_cny=decimal_text(impact) if count else None)


def calculate(list_datasets, read_rows, *, backtest, market=None, portfolio_id=None,
              price_point=None, interval_min=None, cutoff=None, method="mean",
              same_day_type=False, delivery_date=None, start=None, end=None, evaluation_at=None):
    scope = dict(market=market, portfolio_id=portfolio_id, price_point=price_point)
    if (not all(isinstance(v, str) and v.strip() for v in scope.values())
            or method not in ("mean", "median") or type(same_day_type) is not bool):
        raise PowerInputError("预测口径或基线选项无效", code="INVALID_PARAMS")
    scope["interval_min"] = interval_min
    first, last = parse_period(start, end) if backtest else parse_period(delivery_date, delivery_date)
    try:
        slot_count(interval_min)
        decision = parse_aware_datetime(cutoff, field_label="cutoff").astimezone(SHANGHAI)
        if decision >= delivery_midnight(first.isoformat()):
            raise ValueError("cutoff 必须早于首个交付日上海零点")
        evaluation = decision
        if backtest:
            evaluation = parse_aware_datetime(
                evaluation_at, field_label="evaluation_at"
            ).astimezone(SHANGHAI)
            if evaluation < decision + (last - first):
                raise ValueError("评分时刻不能早于最后一个预测截止时刻")
    except (ValueError, OverflowError) as exc:
        raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

    history = History(list_datasets(), scope, last, evaluation)
    rows = lru_cache(maxsize=32)(read_rows)
    with localcontext() as ctx:
        ctx.prec = 64
        if backtest:
            result = _evaluate(history, rows, first, last, decision, evaluation, method, same_day_type)
        else:
            result = _predict(history, rows, first, decision, method, same_day_type)
    return dict(scope=scope, method=method, same_day_type=same_day_type,
                notice=UNVERIFIED_NOTICE, **result)
