"""逐日滚动预测、样本外区间校准和预先指定模型的储能回放。"""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from powerkit.datasource.features import build_feature_wide_table, evaluate_price_forecast
from powerkit.datasource.store import MarketDataStore
from powerkit.inputs import decimal_value, integer_value, text_value
from powerkit.models import PowerInputError
from powerkit.quant.grid import (
    canonical_column,
    check_coverage,
    coerce_numbers,
    mark_store_source,
    market_source,
    normalize_grid,
    numeric_series,
    validate_query,
)
from powerkit.quant.storage_economics import analyze_storage_economics

QUANT_FORECAST_NOTICE = (
    "按交易日滚动，使用此前已完整发布的历史电价。目标日外生列须在预测时已可获得。"
    "最佳模型按整个测试集事后排名，不能将其排名视为事前选模结果。"
)
DEFAULT_MODELS = ("lag_1d", "lag_7d", "similar_day_weighted", "ridge_regression")


def _names(value, label):
    if (
        not isinstance(value, (list, tuple))
        or any(not isinstance(v, str) or not v.strip() for v in value)
        or len(set(value)) != len(value)
    ):
        raise PowerInputError(f"{label} 须为不重复的字符串数组", code="INVALID_PARAMS")
    for name in value:
        text_value(name, label, limit=256)
    return tuple(value)


def _workdays(work, dates, slots):
    fallback = np.array([float(date.fromisoformat(d).weekday() < 5) for d in dates])
    if "is_workday" not in work:
        return fallback
    src = work["is_workday"]
    values = coerce_numbers(src, "is_workday")
    if (src.notna() & ~values.isin([0, 1])).any():
        raise PowerInputError("is_workday 须为 0、1 或空值", code="INVALID_PARAMS")
    values = values.to_numpy(dtype=float, na_value=np.nan).reshape(-1, slots)
    for idx, row in enumerate(values):
        known = row[np.isfinite(row)]
        if known.size:
            if (known != known[0]).any():
                raise PowerInputError(f"{dates[idx]} 工作日标记不一致", code="INVALID_PARAMS")
            fallback[idx] = known[0]
    return fallback


def _lag(prices, days):
    out = np.full_like(prices, np.nan)
    out[days:] = prices[:-days]
    return out


def _ridge_inputs(work, prices, workdays, exog):
    days, slots = prices.shape
    yesterday = _lag(prices, 1)
    angle = 2 * np.pi * np.arange(slots) / slots
    cols = [
        yesterday,
        _lag(prices, 7),
        yesterday - _lag(prices, 2),
        yesterday.mean(axis=1, keepdims=True),
        yesterday.std(axis=1, keepdims=True),
        workdays[:, None],
        np.sin(angle),
        np.cos(angle),
        np.sin(2 * angle),
        np.cos(2 * angle),
    ]
    for column in exog:
        values = work[column]
        data = coerce_numbers(values, column).to_numpy(dtype=float, na_value=np.nan)
        # 只填补真正缺失的值，避免将录入错误当作缺测后继续出报告。
        blank = values.isna() | values.map(lambda v: isinstance(v, str) and not v.strip())
        invalid = ~blank.to_numpy(dtype=bool) & (~np.isfinite(data) | (np.abs(data) > 1e24))
        invalid |= values.map(lambda v: isinstance(v, (bool, np.bool_))).to_numpy(dtype=bool)
        if invalid.any():
            row = int(np.argmax(invalid)) + 1
            raise PowerInputError(f"外生列 {column} 第 {row} 条记录不是有效数值", code="INVALID_PARAMS")
        cols.append(data.reshape(days, slots))
    return np.stack(np.broadcast_arrays(*cols), axis=2).reshape(days * slots, -1)


def _predict_ridge(matrix, prices, start, stop, slots, exog, alpha):
    # 前 7 日没有完整的滞后特征。训练目标限于 [start, stop) 的最近 train_days 天。
    first, cut = max(7, start) * slots, stop * slots
    history = matrix[first:cut]
    target = prices.ravel()[first:cut]
    if len(target) < 20:
        return prices[stop - 1].copy(), {}, True
    test = matrix[cut : cut + slots]
    imputed = {}
    if exog:
        # 特征可用率、缺失值填补和标准化只看该折训练数据，不查看未来缺失情况。
        available = np.isfinite(history[:, -len(exog) :]).mean(axis=0) >= 0.8
        used = tuple(c for c, ok in zip(exog, available) if ok)
        keep = np.r_[np.ones(matrix.shape[1] - len(exog), dtype=bool), available]
        history, test = history[:, keep], test[:, keep]
        if used:
            missing = np.isnan(test[:, -len(used) :]).sum(axis=0)
            imputed = {name: int(n) for name, n in zip(used, missing)}
    means = np.nanmean(history, axis=0)
    history = np.where(np.isfinite(history), history, means)
    test = np.where(np.isfinite(test), test, means)
    std = history.std(axis=0)
    std[std < 1e-8] = 1
    x = (history - means) / std
    y = target - target.mean()
    # alpha=0、共线列或常数列同样可求解。中心化等价于不惩罚截距。
    if alpha:
        x = np.vstack((x, np.sqrt(alpha) * np.eye(x.shape[1])))
        y = np.r_[y, np.zeros(x.shape[1])]
    weights = np.linalg.lstsq(x, y, rcond=None)[0]
    return target.mean() + ((test - means) / std) @ weights, imputed, False


def _similar_day(prices, workdays, start, stop, decay):
    history = prices[start:stop]
    same = workdays[start:stop] == workdays[stop]
    if same.sum() >= 2:
        history = history[same]
    weights = decay ** np.arange(len(history) - 1, -1, -1, dtype=float)
    return np.average(history, weights=weights, axis=0)


def _rounded(value):
    return round(float(value), 4) if value is not None and np.isfinite(value) else None


def _score(name, actual, predicted, bands, scales, benchmark):
    y, yp = actual.ravel(), predicted.ravel()
    naive = benchmark.ravel() if benchmark is not None else None
    metrics = evaluate_price_forecast(
        y,
        yp,
        y_naive=naive,
        dm_block_size=actual.shape[1] if naive is not None else 1,
    )
    # MASE 用各折训练集的 D-1 差分作为尺度。相对基线 MAE 使用另一个字段。
    daily_mae = np.mean(np.abs(actual - predicted), axis=1)
    scaled = np.mean(daily_mae / scales) if np.all(scales > 0) else None
    base_mae = np.mean(np.abs(y - naive)) if naive is not None else 0
    valid = np.isfinite(bands[:, 0, 0])
    coverage = width = loss = None
    if valid.any():
        q = bands[valid]
        yb = actual[valid]
        coverage = np.mean((yb >= q[:, 0]) & (yb <= q[:, 2]))
        width = np.mean(q[:, 2] - q[:, 0])
        err = yb[:, None, :] - q
        taus = np.array([0.1, 0.5, 0.9])[None, :, None]
        loss = np.mean(np.maximum(taus * err, (taus - 1) * err))
    return {
        "model": name,
        "mae": _rounded(metrics["mae"]),
        "rmse": _rounded(metrics["rmse"]),
        "smape": _rounded(metrics["smape"]),
        "mase": _rounded(scaled),
        "relative_mae": _rounded(daily_mae.mean() / base_mae) if base_mae else None,
        "dm_stat": _rounded(metrics["dm_stat"]) if naive is not None else None,
        "dm_pvalue": _rounded(metrics["p_value"]) if naive is not None else None,
        "picp_80": _rounded(coverage),
        "avg_interval_width": _rounded(width),
        "pinball_loss_mean": _rounded(loss),
        "band_points": int(valid.sum()) * actual.shape[1],
    }


def _prediction_rows(dates, actual, predicted, bands):
    return [
        {
            "date": day,
            "slot": j + 1,
            "actual": _rounded(actual[i, j]),
            "predicted": _rounded(predicted[i, j]),
            "p10": _rounded(bands[i, 0, j]),
            "p50": _rounded(bands[i, 1, j]),
            "p90": _rounded(bands[i, 2, j]),
        }
        for i, day in enumerate(dates)
        for j in range(actual.shape[1])
    ]


def rolling_price_backtest(
    df: pd.DataFrame,
    *,
    target_col: str = "rt_price",
    date_col: str = "trade_date",
    slot_col: str = "point_id",
    train_days: int = 14,
    exog_cols: tuple[str, ...] | None = None,
    models: tuple[str, ...] = DEFAULT_MODELS,
    ridge_alpha: float = 5.0,
    similar_decay: float = 0.82,
    benchmark_model: str = "lag_1d",
    min_calib_residuals: int = 96,
    include_predictions: bool = False,
    storage_model: str | None = None,
    storage_params: dict | None = None,
) -> dict[str, Any]:
    """每天只使用此前完整交易日的观测；储能回放必须在回测前指定模型。"""
    integer_value(train_days, "train_days", minimum=7)
    integer_value(min_calib_residuals, "min_calib_residuals", minimum=1)
    alpha = float(decimal_value(ridge_alpha, "ridge_alpha"))
    decay = float(decimal_value(similar_decay, "similar_decay"))
    if alpha < 0 or not 0 < decay <= 1:
        raise PowerInputError(
            "ridge_alpha 须 >= 0 且 similar_decay 须在 (0, 1] 内", code="INVALID_PARAMS"
        )
    models = _names(models, "models")
    if not models or set(models) - set(DEFAULT_MODELS) or benchmark_model not in DEFAULT_MODELS:
        raise PowerInputError("模型或基准无效，请使用内置模型名", code="INVALID_PARAMS")
    if not isinstance(include_predictions, bool):
        raise PowerInputError("include_predictions 须为布尔值", code="INVALID_PARAMS")
    _names((target_col, date_col, slot_col), "目标、日期、时段列")
    if storage_model is not None and storage_model not in models:
        raise PowerInputError("storage_model 须是参与回测的模型", code="INVALID_PARAMS")
    if storage_params is not None and (not isinstance(storage_params, dict) or storage_model is None):
        raise PowerInputError(
            "提供 storage_params 对象时须同时指定 storage_model", code="INVALID_PARAMS"
        )
    storage_params = storage_params or {}
    if (
        set(storage_params) & {"prices", "forecast_prices", "dt_hours", "start_date"}
        or storage_params.get("mode", "daily") != "daily"
    ):
        raise PowerInputError(
            "储能回放使用回测时间轴和逐日预测，不可覆盖电价、时间或改为全周期调度", code="INVALID_PARAMS"
        )

    work, slots = normalize_grid(df, date_col=date_col, slot_col=slot_col)
    dates = work[date_col].unique().tolist()
    if len(dates) <= train_days:
        raise PowerInputError(
            f"当前仅有 {len(dates)} 天，请至少提供 {train_days + 1} 天数据",
            code="INVALID_PARAMS",
        )
    target_key = canonical_column(work, target_col)
    time_fields = {
        canonical_column(work, date_col),
        canonical_column(work, slot_col),
        "time",
        "timestamp",
    }
    if target_key in time_fields or target_key == "is_workday":
        raise PowerInputError("时间轴和工作日标记不能作为电价目标", code="INVALID_PARAMS")
    if exog_cols is None:
        exog_cols = ("da_price",) if target_key == "rt_price" and "da_price" in work else ()
    exog = _names(exog_cols, "exog_cols")
    features = {canonical_column(work, name) for name in exog}
    forbidden = {*time_fields, target_key, "rt_price", "price_gap", "is_negative", "is_spike"}
    if len(exog) > 32 or set(exog) - set(work) or forbidden & features or len(features) < len(exog):
        raise PowerInputError(
            "外生列须存在且不得含目标、实时电价、价差或事后标记，最多 32 列", code="INVALID_PARAMS"
        )

    prices = numeric_series(work, target_col).to_numpy().reshape(-1, slots)
    if (np.abs(prices) > 1e24).any():
        raise PowerInputError("目标列超出可计算范围", code="INVALID_PARAMS")
    workdays = _workdays(work, dates, slots)
    matrix = _ridge_inputs(work, prices, workdays, exog) if "ridge_regression" in models else None
    test_dates = dates[train_days:]
    actual = prices[train_days:]
    preds = {model: np.empty_like(actual) for model in models}
    bands = {model: np.full((len(test_dates), 3, slots), np.nan) for model in models}
    scales = np.empty(len(test_dates))
    exog_days = dict.fromkeys(exog, 0)
    exog_imputed = dict.fromkeys(exog, 0)
    fallback_days = []
    for i, day in enumerate(test_dates):
        start, stop = i, train_days + i
        scales[i] = np.mean(np.abs(np.diff(prices[start:stop], axis=0)))
        if "lag_1d" in preds:
            preds["lag_1d"][i] = prices[stop - 1]
        if "lag_7d" in preds:
            preds["lag_7d"][i] = prices[stop - 7]
        if "similar_day_weighted" in preds:
            preds["similar_day_weighted"][i] = _similar_day(prices, workdays, start, stop, decay)
        if matrix is not None:
            pred, imputed, fallback = _predict_ridge(matrix, prices, start, stop, slots, exog, alpha)
            preds["ridge_regression"][i] = pred
            if fallback:
                fallback_days.append(day)
            for col, count in imputed.items():
                exog_days[col] += 1
                exog_imputed[col] += count

        # 先预测、后结算。校准只取昨天及以前的样本外残差，最多回看 train_days 天。
        first = max(0, i - train_days)
        if (i - first) * slots >= min_calib_residuals:
            for model in models:
                residuals = actual[first:i] - preds[model][first:i]
                q = np.percentile(residuals, [10, 50, 90])
                bands[model][i] = preds[model][i] + q[:, None]

    baseline = preds.get(benchmark_model)
    ranking = sorted(models, key=lambda m: np.mean(np.abs(actual - preds[m])))
    leaderboard = [_score(m, actual, preds[m], bands[m], scales, baseline) for m in ranking]
    best = ranking[0]
    source = market_source(work, date_col, slots)
    warnings = []
    if source["time_basis"] == "row_order":
        warnings.append("没有时段编号或时间戳，按各交易日原始行序推断时段，请核对顺序。")
    if matrix is not None:
        for col in exog:
            skipped = len(test_dates) - len(fallback_days) - exog_days[col]
            if skipped:
                warnings.append(f"外生列 {col} 有 {skipped} 个预测日因训练数据有效率低于 80% 未采用。")
            if exog_imputed[col]:
                warnings.append(
                    f"外生列 {col} 在预测日缺失 {exog_imputed[col]} 点，已用各自训练窗口均值填补。"
                )
    report = {
        "source": source,
        "warnings": warnings,
        "notice": QUANT_FORECAST_NOTICE,
        "target_col": target_col,
        "benchmark_model": benchmark_model if baseline is not None else None,
        "best_model": best,
        "slots_per_day": slots,
        "train_days": train_days,
        "test_days": len(test_dates),
        "test_start": test_dates[0],
        "test_end": test_dates[-1],
        "test_points": int(actual.size),
        "exog_features_used": [name for name, count in exog_days.items() if count],
        "exog_feature_days": exog_days if matrix is not None else {},
        "exog_imputed_points": exog_imputed if matrix is not None else {},
        "ridge_fallback_dates": fallback_days,
        "assumptions": {
            "window": "rolling",
            "calibration_days": train_days,
            "min_calib_residuals": min_calib_residuals,
            "dm_loss_block": "day",
            "mase_scale": "training_lag_1d",
            "ridge_alpha": alpha,
            "similar_decay": decay,
        },
        "leaderboard": leaderboard,
        "sample_predictions": _prediction_rows(
            test_dates[-1:],
            actual[-1:],
            preds[best][-1:],
            bands[best][-1:],
        ),
    }
    if include_predictions:
        report["predictions"] = {
            m: _prediction_rows(test_dates, actual, preds[m], bands[m]) for m in models
        }
    if storage_model is not None:
        report["storage_model"] = storage_model
        if "baseline_load_mw" in work and "baseline_load_mw" not in storage_params:
            storage_params = {
                **storage_params,
                "baseline_load_mw": work.iloc[train_days * slots :]["baseline_load_mw"].tolist(),
            }
        report["storage"] = analyze_storage_economics(
            {
                **storage_params,
                "mode": "daily",
                "start_date": test_dates[0],
                "dt_hours": str(24 / slots),
                "prices": work.iloc[train_days * slots :][target_col].tolist(),
                # 统一至微元，避免浮点尾差触发无意义的充放电。
                "forecast_prices": np.round(preds[storage_model], 6).ravel().tolist(),
            }
        )
    return report


def backtest_prices_from_store(
    store: MarketDataStore,
    province: str,
    start_date: str,
    end_date: str,
    *,
    target_col: str = "rt_price",
    spot_source_id: str | None = None,
    station_tag: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """构建特征宽表，检查完整区间与来源，再按交易日回测。"""
    province, start_date, end_date = validate_query(
        province,
        start_date,
        end_date,
        spot_source_id=spot_source_id,
        station_tag=station_tag,
    )
    wide = build_feature_wide_table(
        store,
        province,
        start_date,
        end_date,
        spot_source_id=spot_source_id,
        station_tag=station_tag,
        require_single_source=True,
    )
    check_coverage(wide, province, start_date, end_date)
    report = rolling_price_backtest(wide, target_col=target_col, **kwargs)
    return mark_store_source(report, wide)
