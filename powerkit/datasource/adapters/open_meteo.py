"""Open-Meteo 气象再分析与预报适配器（小时级线性插值对齐至 15 分钟）。"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

from powerkit.datasource.base import (
    BasePowerDataAdapter,
    check_table_structure,
    validate_date_range,
)
from powerkit.datasource.profiles import normalize_province, resolve_weather_station
from powerkit.datasource.store import WEATHER_COLUMNS, MarketDataStore

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY_VARS = (
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation",
    "wind_speed_100m",
    "shortwave_radiation",
)

_VAR_RENAME = {
    "temperature_2m": "temperature",
    "relative_humidity_2m": "humidity",
    "precipitation": "precipitation",
    "wind_speed_100m": "wind_speed_100m",
    "shortwave_radiation": "shortwave_rad",
}

_PHYSICAL_BOUNDS = {
    "temperature": (-60.0, 60.0),
    "humidity": (0.0, 100.0),
    "precipitation": (0.0, 500.0),
    "wind_speed_100m": (0.0, 100.0),
    "shortwave_rad": (0.0, 2000.0),
}


class OpenMeteoAdapter(BasePowerDataAdapter):
    """拉取 Open-Meteo 小时级气象因子并重采样对齐至 15 分钟时间轴。"""

    source_id = "open_meteo"
    target_table = "weather_boundary_features"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        source_id: str | None = None,
        http_client: httpx.Client | None = None,
        station_tag: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        resample_to_15min: bool = True,
        use_forecast_api: bool | None = None,
        timeout: float = 20.0,
    ) -> None:
        super().__init__(store=store, source_id=source_id)
        self.http_client = http_client
        self.station_tag = station_tag
        self.latitude = latitude
        self.longitude = longitude
        self.resample_to_15min = resample_to_15min
        self.use_forecast_api = use_forecast_api
        self.timeout = timeout

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        prov_code = normalize_province(province)
        start_dt, end_dt = validate_date_range(start_date, end_date)
        station = resolve_weather_station(
            prov_code,
            station_tag=kwargs.get("station_tag", self.station_tag),
            latitude=kwargs.get("latitude", self.latitude),
            longitude=kwargs.get("longitude", self.longitude),
        )

        if "raw_payload" in kwargs and kwargs["raw_payload"] is not None:
            payload = kwargs["raw_payload"]
        elif "raw_json_path" in kwargs and kwargs["raw_json_path"] is not None:
            payload = json.loads(Path(kwargs["raw_json_path"]).read_text(encoding="utf-8"))
        else:
            use_forecast = kwargs.get("use_forecast_api", self.use_forecast_api)
            if use_forecast is None:
                use_forecast = end_dt >= date.today()
            url = FORECAST_URL if use_forecast else ARCHIVE_URL
            req_end = (end_dt + timedelta(days=1)) if self.resample_to_15min else end_dt
            params = {
                "latitude": station.latitude,
                "longitude": station.longitude,
                "start_date": start_dt.isoformat(),
                "end_date": req_end.isoformat(),
                "hourly": ",".join(HOURLY_VARS),
                "timezone": "Asia/Shanghai",
                "wind_speed_unit": "ms",
            }
            if self.http_client is not None:
                resp = self.http_client.get(url, params=params)
                resp.raise_for_status()
                payload = resp.json()
            else:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.get(url, params=params)
                    resp.raise_for_status()
                    payload = resp.json()

        return {
            "payload": payload,
            "province": prov_code,
            "station_tag": station.station_tag,
            "start_date": start_dt.isoformat(),
            "end_date": end_dt.isoformat(),
        }

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, dict) and "payload" in raw_data:
            payload = raw_data["payload"]
            province = normalize_province(str(raw_data["province"]))
            station_tag = str(raw_data["station_tag"])
        elif isinstance(raw_data, dict) and "hourly" in raw_data:
            payload = raw_data
            province = "GD"
            station_tag = self.station_tag or "GD_LOAD_CENTER"
        else:
            raise TypeError(f"不支持的 Open-Meteo 原始数据格式：{type(raw_data).__name__}")

        if isinstance(payload, pd.DataFrame):
            hourly_df = payload.copy()
        else:
            hourly = payload.get("hourly") if isinstance(payload, dict) else None
            if not isinstance(hourly, dict) or "time" not in hourly:
                raise ValueError("Open-Meteo 响应缺少 hourly.time 字段")
            hourly_df = pd.DataFrame(hourly)

        if hourly_df.empty:
            return pd.DataFrame(columns=list(WEATHER_COLUMNS))

        rename_map = {"time": "timestamp", **_VAR_RENAME}
        hourly_df = hourly_df.rename(columns={k: v for k, v in rename_map.items() if k in hourly_df.columns})
        metric_cols = list(_VAR_RENAME.values())
        for col in metric_cols:
            if col not in hourly_df.columns:
                hourly_df[col] = float("nan")
            else:
                hourly_df[col] = pd.to_numeric(hourly_df[col], errors="coerce").astype("float64")

        dt_index = pd.to_datetime(hourly_df["timestamp"], errors="coerce")
        if dt_index.isna().any():
            raise ValueError(f"Open-Meteo 时间轴存在 {int(dt_index.isna().sum())} 条非法时间")
        work = hourly_df.loc[:, metric_cols].copy()
        work.index = dt_index
        work = work.sort_index()
        work = work[~work.index.duplicated(keep="last")]

        if self.resample_to_15min:
            target_end = work.index.max() + pd.Timedelta(minutes=45)
            grid = pd.date_range(start=work.index.min(), end=target_end, freq="15min")
            work = work.reindex(grid)
            # 对非全空列做线性插值，尾部 23:15..23:45 若无次日 00:00 则 ffill
            for col in metric_cols:
                if work[col].notna().any():
                    work[col] = work[col].interpolate(method="linear").ffill().bfill()
            # 防止插值浮点误差越出非负或百分比边界
            if work["humidity"].notna().any():
                work["humidity"] = work["humidity"].clip(lower=0.0, upper=100.0)
            for non_neg in ("precipitation", "wind_speed_100m", "shortwave_rad"):
                if work[non_neg].notna().any():
                    work[non_neg] = work[non_neg].clip(lower=0.0)

        out = pd.DataFrame({
            "province": province,
            "station_tag": station_tag,
            "timestamp": work.index.strftime("%Y-%m-%d %H:%M:%S"),
            "temperature": work["temperature"].values,
            "humidity": work["humidity"].values,
            "precipitation": work["precipitation"].values,
            "wind_speed_100m": work["wind_speed_100m"].values,
            "shortwave_rad": work["shortwave_rad"].values,
            "source_id": self.source_id,
        })
        return out.loc[:, list(WEATHER_COLUMNS)].reset_index(drop=True)

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        notes, has_hard_error = check_table_structure("weather_boundary_features", df)
        if has_hard_error:
            return False, notes, True

        expected = 96 if self.resample_to_15min else 24
        step_minutes = 15 if self.resample_to_15min else 60
        expected_delta = pd.Timedelta(minutes=step_minutes)

        ts = pd.to_datetime(df["timestamp"], format="%Y-%m-%d %H:%M:%S")
        trade_dates = ts.dt.strftime("%Y-%m-%d")
        for (prov, tag, day), group_idx in df.groupby([df["province"], df["station_tag"], trade_dates]).groups.items():
            sub_ts = ts.loc[group_idx].sort_values()
            if len(sub_ts) != expected:
                notes.append(f"{prov}/{tag} {day} 气象点位为 {len(sub_ts)}，预期 {expected} 点")
            if len(sub_ts) >= 2:
                gaps = int((sub_ts.diff().dropna() != expected_delta).sum())
                if gaps > 0:
                    notes.append(f"{prov}/{tag} {day} 存在 {gaps} 处气象时间戳断档")

        for col, (low, high) in _PHYSICAL_BOUNDS.items():
            series = pd.to_numeric(df[col], errors="coerce").dropna()
            if series.empty:
                notes.append(f"气象特征 {col} 全部为空")
                continue
            bad = int(((series < low) | (series > high)).sum())
            if bad > 0:
                notes.append(f"气象特征 {col} 有 {bad} 条超出物理范围 [{low}, {high}]")
            null_cnt = int(df[col].isna().sum())
            if null_cnt > 0:
                notes.append(f"气象特征 {col} 存在 {null_cnt} 条缺失值")

        return len(notes) == 0, notes, False

    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        is_valid, notes, _ = self._audit(df)
        return is_valid, notes
