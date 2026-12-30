"""Phase 3 特征宽表构建、策略引擎桥接（Pyomo + HiGHS / storage_dispatch）与预测评估。"""

from __future__ import annotations

from decimal import Decimal
import math
from typing import Any

import numpy as np
import pandas as pd

from powerkit.datasource.profiles import get_province_profile, normalize_province
from powerkit.datasource.store import MarketDataStore
from powerkit.models import PowerInputError


def _decimal_str(value: Any, places: int = 4) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"非有限数值无法序列化为十进制字符串：{value!r}")
    text = f"{num:.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def build_feature_wide_table(
    store: MarketDataStore,
    province: str,
    start_date: str,
    end_date: str,
    *,
    spot_source_id: str | None = None,
    station_tag: str | None = None,
    weather_source_id: str = "open_meteo",
    include_calendar: bool = True,
    include_coal: bool = True,
    spike_threshold_mwh: float | None = None,
    require_single_source: bool = False,
) -> pd.DataFrame:
    """按 15 分钟时间戳拼接现货电价、气象边界、交易日历与动力煤基准特征宽表。"""
    profile = get_province_profile(province)
    prov_code = profile.code

    spot = store.query_spot_prices(
        prov_code,
        start_date=start_date,
        end_date=end_date,
        source_id=spot_source_id,
    )
    if spot.empty:
        return spot

    if spot_source_id is None and spot["source_id"].nunique() > 1:
        if require_single_source:
            choices = ", ".join(sorted(spot["source_id"].unique())[:8])
            raise PowerInputError(
                f"请指定单一 spot_source_id，当前包含 {choices}", code="AMBIGUOUS_SOURCE",
            )
        chosen_source = sorted(spot["source_id"].unique())[0]
        spot = spot.loc[spot["source_id"] == chosen_source].copy()

    wide = spot.sort_values("timestamp").reset_index(drop=True)

    # 左连接气象边界特征（15 分钟精确对齐）
    selected_station = station_tag or profile.default_station_tag
    weather = store.query_weather_features(
        prov_code,
        start_date=start_date,
        end_date=end_date,
        station_tag=selected_station,
        source_id=weather_source_id,
    )
    if weather.empty and station_tag is None:
        # 默认站点无数据时回退到该省任一可用站点
        weather = store.query_weather_features(
            prov_code,
            start_date=start_date,
            end_date=end_date,
            source_id=weather_source_id,
        )
    if not weather.empty:
        first_station = sorted(weather["station_tag"].unique())[0]
        weather = weather.loc[weather["station_tag"] == first_station].copy()
        w_cols = [
            "timestamp",
            "station_tag",
            "temperature",
            "humidity",
            "precipitation",
            "wind_speed_100m",
            "shortwave_rad",
        ]
        wide = wide.merge(
            weather.loc[:, w_cols].drop_duplicates(subset=["timestamp"]),
            on="timestamp",
            how="left",
        )

    # 左连接交易日历
    if include_calendar:
        cal = store.query_calendar(start_date=start_date, end_date=end_date)
        if not cal.empty:
            c_cols = ["trade_date", "day_type", "is_workday", "is_holiday", "holiday_name", "industrial_load_factor"]
            wide = wide.merge(cal.loc[:, c_cols], on="trade_date", how="left")

    # 按最近有效发布日向后对齐动力煤指数（避免未来函数泄露）
    if include_coal:
        coal = store.query_fuel_benchmarks(end_date=end_date)
        if not coal.empty:
            qhd = coal.loc[coal["index_code"] == "QHD_5500"]
            fuel = qhd if not qhd.empty else coal
            fuel_first_code = sorted(fuel["index_code"].unique())[0]
            fuel = fuel.loc[fuel["index_code"] == fuel_first_code].copy()
            fuel["_dt"] = pd.to_datetime(fuel["trade_date"], format="%Y-%m-%d")
            fuel = fuel.sort_values("_dt").drop_duplicates(subset=["_dt"], keep="last")
            wide["_dt"] = pd.to_datetime(wide["trade_date"], format="%Y-%m-%d")
            wide = wide.sort_values("_dt")
            wide = pd.merge_asof(
                wide,
                fuel.loc[:, ["_dt", "price_cny_per_ton"]].rename(
                    columns={"price_cny_per_ton": "coal_price_cny_per_ton"}
                ),
                on="_dt",
                direction="backward",
            )
            wide = wide.drop(columns=["_dt"]).sort_values("timestamp").reset_index(drop=True)

    # 衍生特征（参考 ronaldowzy/price_forecast）
    da = pd.to_numeric(wide["da_price"], errors="coerce")
    rt = pd.to_numeric(wide["rt_price"], errors="coerce")
    net = pd.to_numeric(wide["net_load"], errors="coerce")
    wide["net_load_ramp"] = net.diff()
    wide["is_negative"] = ((da < 0) | (rt < 0)).astype(int)

    threshold = float(spike_threshold_mwh) if spike_threshold_mwh is not None else round(0.7 * profile.max_price_mwh, 2)
    ref_price = rt.where(rt.notna(), da)
    wide["is_spike"] = (ref_price >= threshold).astype(int)

    # 无泄露的典型抽蓄运行时段标记：-1 深谷/午间光伏大发抽水期，1 晚高峰发电期，0 其他
    hours = pd.to_datetime(wide["timestamp"], format="%Y-%m-%d %H:%M:%S").dt.hour
    regime = np.zeros(len(wide), dtype=int)
    regime[((hours >= 1) & (hours < 6)) | ((hours >= 11) & (hours < 15))] = -1
    regime[(hours >= 18) & (hours < 22)] = 1
    wide["pumped_storage_regime"] = regime

    return wide.reset_index(drop=True)


def to_storage_sim_payload(
    df: pd.DataFrame,
    *,
    price_col: str = "rt_price",
    forecast_col: str | None = "da_price",
    dt_hours: str | float | Decimal = "0.25",
    **storage_kwargs: Any,
) -> dict[str, Any]:
    """将 96 点电价宽表转换为 powerkit.engine.storage_dispatch.simulate_storage 输入载荷。"""
    if df.empty:
        raise ValueError("输入 DataFrame 为空，无法构建储能模拟参数")
    if price_col not in df.columns:
        raise ValueError(f"缺少实现电价列：{price_col!r}")
    realized = pd.to_numeric(df[price_col], errors="coerce")
    if realized.isna().any():
        raise ValueError(f"实现电价列 {price_col!r} 存在空值，无法传入储能模拟器")

    payload: dict[str, Any] = {
        "prices": [_decimal_str(v) for v in realized.tolist()],
        "dt_hours": _decimal_str(dt_hours),
    }
    if forecast_col and forecast_col in df.columns:
        fc = pd.to_numeric(df[forecast_col], errors="coerce")
        if not fc.isna().any():
            payload["forecast_prices"] = [_decimal_str(v) for v in fc.tolist()]

    for key, val in storage_kwargs.items():
        if isinstance(val, (float, Decimal)):
            payload[key] = _decimal_str(val)
        else:
            payload[key] = val
    return payload


def export_pyomo_arbitrage_script(
    df: pd.DataFrame,
    *,
    price_col: str = "rt_price",
    power_mw: float = 1.0,
    energy_min_mwh: float = 0.0,
    energy_max_mwh: float = 2.0,
    initial_mwh: float = 0.5,
    terminal_mwh: float | None = None,
    dt_hours: float = 0.25,
    eta_c: float = 0.95,
    eta_d: float = 0.95,
    wear_cost: float = 0.0,
) -> str:
    """导出可独立运行的 Pyomo + HiGHS 储能套利优化脚本（含负电价充电与期末 SOC 约束）。"""
    if df.empty:
        raise ValueError("输入 DataFrame 为空，无法导出 Pyomo 脚本")
    if price_col not in df.columns:
        raise ValueError(f"缺少电价列：{price_col!r}")
    series = pd.to_numeric(df[price_col], errors="coerce")
    if not np.isfinite(series).all():
        raise ValueError(f"电价列 {price_col!r} 存在空值或非有限数")
    prices = [float(v) for v in series]
    term = initial_mwh if terminal_mwh is None else terminal_mwh
    params = (energy_min_mwh, energy_max_mwh, initial_mwh, term, power_mw, dt_hours, eta_c, eta_d, wear_cost)
    if not all(math.isfinite(x) for x in params) or not (
        0 <= energy_min_mwh <= initial_mwh <= energy_max_mwh
        and energy_min_mwh <= term <= energy_max_mwh
        and power_mw >= 0 and dt_hours > 0 and 0 < eta_c <= 1 and 0 < eta_d <= 1 and wear_cost >= 0
    ):
        raise ValueError("无效储能约束，请核对功率、时长、能量、效率和磨损成本")
    return f"""# power-kit 15 分钟储能套利优化脚本（Pyomo + HiGHS）
# 运行前提：在独立环境安装 pyomo 和 highspy
import pyomo.environ as pyo

prices = {prices!r}
dt = {float(dt_hours)}
power_mw = {float(power_mw)}
soc_min, soc_max = {float(energy_min_mwh)}, {float(energy_max_mwh)}
soc_init, soc_term = {float(initial_mwh)}, {float(term)}
eta_c, eta_d = {float(eta_c)}, {float(eta_d)}
wear_cost = {float(wear_cost)}

m = pyo.ConcreteModel()
m.T = pyo.RangeSet(0, len(prices) - 1)
m.p_ch = pyo.Var(m.T, bounds=(0.0, power_mw))
m.p_dis = pyo.Var(m.T, bounds=(0.0, power_mw))
m.soc = pyo.Var(m.T, bounds=(soc_min, soc_max))
# 负电价下电能损耗可能带来收益，显式约束同一时段的充放互斥。
m.charging = pyo.Var(m.T, domain=pyo.Binary)
m.charge_limit = pyo.Constraint(m.T, rule=lambda m, t: m.p_ch[t] <= power_mw * m.charging[t])
m.discharge_limit = pyo.Constraint(m.T, rule=lambda m, t: m.p_dis[t] <= power_mw * (1 - m.charging[t]))

def soc_balance(model, t):
    prev = soc_init if t == 0 else model.soc[t - 1]
    return model.soc[t] == prev + (eta_c * model.p_ch[t] - model.p_dis[t] / eta_d) * dt

m.soc_balance = pyo.Constraint(m.T, rule=soc_balance)
m.soc_terminal = pyo.Constraint(expr=m.soc[len(prices) - 1] == soc_term)
m.obj = pyo.Objective(
    expr=sum(((m.p_dis[t] - m.p_ch[t]) * prices[t] - m.p_dis[t] * wear_cost) * dt for t in m.T),
    sense=pyo.maximize,
)

solver = pyo.SolverFactory("appsi_highs")
res = solver.solve(m, tee=False)
print("status:", res.solver.status, "termination:", res.solver.termination_condition)
print("net_revenue_cny:", round(pyo.value(m.obj), 4))
"""


def evaluate_price_forecast(
    y_true: Any,
    y_pred: Any,
    *,
    y_naive: Any = None,
    dm_loss: str = "squared",
    dm_block_size: int = 1,
) -> dict[str, float | None]:
    """计算 epftoolbox 基准指标：MAE、RMSE、sMAPE(%)、MASE 与 Diebold-Mariano 检验。"""
    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)
    if yt.ndim != 1 or yp.ndim != 1 or len(yt) != len(yp) or len(yt) == 0:
        raise ValueError("y_true 与 y_pred 必须为等长非空一维序列")
    if not (np.isfinite(yt).all() and np.isfinite(yp).all()):
        raise ValueError("y_true 与 y_pred 不得包含 NaN 或 Inf")

    err = yt - yp
    abs_err = np.abs(err)
    mae = float(np.mean(abs_err))
    rmse = float(np.sqrt(np.mean(err ** 2)))

    denom = np.abs(yt) + np.abs(yp)
    nz = denom > 0
    smape = float(100.0 * np.mean(2.0 * abs_err[nz] / denom[nz])) if np.any(nz) else None

    if y_naive is not None:
        yn = np.asarray(y_naive, dtype=float)
        if yn.ndim != 1 or len(yn) != len(yt) or not np.isfinite(yn).all():
            raise ValueError("y_naive 必须与 y_true 等长且不含 NaN/Inf")
        naive_err = yt - yn
        scale = float(np.mean(np.abs(naive_err)))
        dm_d = (err ** 2 - naive_err ** 2) if dm_loss == "squared" else (abs_err - np.abs(naive_err))
    else:
        if len(yt) >= 2:
            naive_err = yt[1:] - yt[:-1]
            scale = float(np.mean(np.abs(naive_err)))
            dm_d = (err[1:] ** 2 - naive_err ** 2) if dm_loss == "squared" else (abs_err[1:] - np.abs(naive_err))
        else:
            scale = 0.0
            dm_d = np.array([], dtype=float)

    mase = float(mae / scale) if scale > 0 else None

    dm_stat: float | None = None
    p_value: float | None = None
    if dm_loss not in ("squared", "absolute"):
        raise ValueError("dm_loss 仅支持 'squared' 或 'absolute'")
    if type(dm_block_size) is not int or dm_block_size <= 0 or len(dm_d) % dm_block_size:
        raise ValueError("dm_block_size 须为可整分损失差序列长度的正整数")
    if dm_block_size > 1:
        dm_d = dm_d.reshape(-1, dm_block_size).mean(axis=1)
    if len(dm_d) >= 2:
        std = float(np.std(dm_d, ddof=1))
        if std > 0:
            dm_stat = float(np.mean(dm_d) / (std / math.sqrt(len(dm_d))))
            p_value = float(math.erfc(abs(dm_stat) / math.sqrt(2.0)))

    return {
        "mae": round(mae, 6),
        "rmse": round(rmse, 6),
        "smape": round(smape, 6) if smape is not None else None,
        "mase": round(mase, 6) if mase is not None else None,
        "dm_stat": round(dm_stat, 6) if dm_stat is not None else None,
        "p_value": round(p_value, 6) if p_value is not None else None,
    }


__all__ = [
    "build_feature_wide_table",
    "to_storage_sim_payload",
    "export_pyomo_arbitrage_script",
    "evaluate_price_forecast",
    "normalize_province",
]
