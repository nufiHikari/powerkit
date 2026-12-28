"""Phase 2 外部宏观边界适配器：中国交易日历与动力煤价格基准。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from powerkit.datasource.adapters.local_csv import _map_columns, read_tabular_file
from powerkit.datasource.base import (
    BasePowerDataAdapter,
    check_table_structure,
    validate_date_range,
)
from powerkit.datasource.store import CALENDAR_COLUMNS, FUEL_COLUMNS, MarketDataStore

# 内置 2025-2026 年主要法定节假日示例（可通过 holidays / makeup_workdays 参数或 CSV 覆盖）
DEFAULT_CN_HOLIDAYS: dict[str, str] = {
    "2025-01-01": "元旦",
    "2025-01-28": "春节", "2025-01-29": "春节", "2025-01-30": "春节",
    "2025-01-31": "春节", "2025-02-01": "春节", "2025-02-02": "春节",
    "2025-02-03": "春节", "2025-02-04": "春节",
    "2025-04-04": "清明节", "2025-04-05": "清明节", "2025-04-06": "清明节",
    "2025-05-01": "劳动节", "2025-05-02": "劳动节", "2025-05-03": "劳动节",
    "2025-05-04": "劳动节", "2025-05-05": "劳动节",
    "2025-05-31": "端午节", "2025-06-01": "端午节", "2025-06-02": "端午节",
    "2025-10-01": "国庆节", "2025-10-02": "国庆节", "2025-10-03": "国庆节",
    "2025-10-04": "国庆节", "2025-10-05": "国庆节", "2025-10-06": "中秋国庆",
    "2025-10-07": "国庆节", "2025-10-08": "国庆节",
    "2026-01-01": "元旦", "2026-01-02": "元旦", "2026-01-03": "元旦",
    "2026-02-15": "春节", "2026-02-16": "春节", "2026-02-17": "春节",
    "2026-02-18": "春节", "2026-02-19": "春节", "2026-02-20": "春节",
    "2026-02-21": "春节", "2026-02-22": "春节", "2026-02-23": "春节",
    "2026-04-04": "清明节", "2026-04-05": "清明节", "2026-04-06": "清明节",
    "2026-05-01": "劳动节", "2026-05-02": "劳动节", "2026-05-03": "劳动节",
    "2026-05-04": "劳动节", "2026-05-05": "劳动节",
    "2026-06-19": "端午节", "2026-06-20": "端午节", "2026-06-21": "端午节",
    "2026-09-25": "中秋节", "2026-09-26": "中秋节", "2026-09-27": "中秋节",
    "2026-10-01": "国庆节", "2026-10-02": "国庆节", "2026-10-03": "国庆节",
    "2026-10-04": "国庆节", "2026-10-05": "国庆节", "2026-10-06": "国庆节",
    "2026-10-07": "国庆节",
}

_COAL_ALIASES: dict[str, tuple[str, ...]] = {
    "trade_date": ("trade_date", "date", "日期", "交易日", "报价日期"),
    "index_code": ("index_code", "code", "指数代码", "代码"),
    "index_name": ("index_name", "name", "指数名称", "名称"),
    "price_cny_per_ton": ("price_cny_per_ton", "price", "coal_price", "煤价", "价格", "报价"),
    "heat_kcal": ("heat_kcal", "heat", "热值", "卡数"),
    "source_id": ("source_id", "source", "来源", "数据来源"),
}


class TradingCalendarAdapter(BasePowerDataAdapter):
    """中国电力市场交易日历适配器（区分工作日、周末、法定节假日及调休）。"""

    source_id = "cn_calendar"
    target_table = "market_calendar"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        source_id: str | None = None,
        holidays: dict[str, str] | None = None,
        makeup_workdays: set[str] | None = None,
        weekend_factor: float = 0.86,
        holiday_factor: float = 0.72,
    ) -> None:
        super().__init__(store=store, source_id=source_id)
        self.holidays = dict(DEFAULT_CN_HOLIDAYS)
        if holidays:
            self.holidays.update(holidays)
        self.makeup_workdays = set(makeup_workdays or ())
        self.weekend_factor = float(weekend_factor)
        self.holiday_factor = float(holiday_factor)

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        start_dt, end_dt = validate_date_range(start_date, end_date)
        file_path = kwargs.get("file_path")
        if file_path is not None:
            return {"df": read_tabular_file(file_path), "start_dt": start_dt, "end_dt": end_dt}
        return {"start_dt": start_dt, "end_dt": end_dt}

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, dict) and "df" in raw_data:
            df = raw_data["df"].copy()
            for col in ("holiday_name",):
                if col not in df.columns:
                    df[col] = None
            if "source_id" not in df.columns:
                df["source_id"] = self.source_id
            if "industrial_load_factor" not in df.columns:
                df["industrial_load_factor"] = df["day_type"].map(
                    {"workday": 1.0, "weekend": self.weekend_factor, "holiday": self.holiday_factor}
                ).fillna(1.0)
            df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
            return df.loc[:, list(CALENDAR_COLUMNS)].reset_index(drop=True)

        start_dt: date = raw_data["start_dt"]
        end_dt: date = raw_data["end_dt"]
        rows: list[dict[str, Any]] = []
        cursor = start_dt
        while cursor <= end_dt:
            iso = cursor.isoformat()
            if iso in self.holidays:
                day_type = "holiday"
                is_workday = 0
                is_holiday = 1
                holiday_name: str | None = self.holidays[iso]
                factor = self.holiday_factor
            elif iso in self.makeup_workdays:
                day_type = "workday"
                is_workday = 1
                is_holiday = 0
                holiday_name = None
                factor = 1.0
            elif cursor.weekday() >= 5:
                day_type = "weekend"
                is_workday = 0
                is_holiday = 0
                holiday_name = None
                factor = self.weekend_factor
            else:
                day_type = "workday"
                is_workday = 1
                is_holiday = 0
                holiday_name = None
                factor = 1.0
            rows.append({
                "trade_date": iso,
                "day_type": day_type,
                "is_workday": is_workday,
                "is_holiday": is_holiday,
                "holiday_name": holiday_name,
                "industrial_load_factor": factor,
                "source_id": self.source_id,
            })
            cursor += timedelta(days=1)
        return pd.DataFrame(rows, columns=list(CALENDAR_COLUMNS))

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        notes, has_hard_error = check_table_structure("market_calendar", df)
        if has_hard_error:
            return False, notes, True
        bad_type = ~df["day_type"].isin(("workday", "weekend", "holiday"))
        if bool(bad_type.any()):
            return False, [f"day_type 存在 {int(bad_type.sum())} 条非法取值"], True
        bad_flags = (~df["is_workday"].isin((0, 1))) | (~df["is_holiday"].isin((0, 1)))
        if bool(bad_flags.any()):
            return False, ["is_workday / is_holiday 必须为 0 或 1"], True
        dates = pd.to_datetime(df["trade_date"], format="%Y-%m-%d").sort_values()
        if len(dates) >= 2:
            gaps = int((dates.diff().dropna() != pd.Timedelta(days=1)).sum())
            if gaps > 0:
                notes.append(f"交易日历存在 {gaps} 处日期断档")
        return len(notes) == 0, notes, False

    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        is_valid, notes, _ = self._audit(df)
        return is_valid, notes


class CoalBenchmarkAdapter(BasePowerDataAdapter):
    """秦皇岛动力煤价等燃料宏观基准适配器。"""

    source_id = "qhd_coal"
    target_table = "macro_fuel_benchmarks"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        file_path: Path | str | None = None,
        source_id: str | None = None,
        default_index_code: str = "QHD_5500",
        default_index_name: str = "秦皇岛动力煤Q5500",
        default_heat_kcal: int = 5500,
    ) -> None:
        super().__init__(store=store, source_id=source_id)
        self.file_path = Path(file_path) if file_path is not None else None
        self.default_index_code = default_index_code
        self.default_index_name = default_index_name
        self.default_heat_kcal = default_heat_kcal

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> pd.DataFrame:
        if "records" in kwargs and kwargs["records"] is not None:
            return pd.DataFrame(kwargs["records"])
        path = kwargs.get("file_path", self.file_path)
        if path is None:
            raise ValueError("必须提供动力煤数据 file_path 或 records")
        return read_tabular_file(path)

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, list):
            raw_df = pd.DataFrame(raw_data)
        elif isinstance(raw_data, pd.DataFrame):
            raw_df = raw_data
        else:
            raise TypeError(f"不支持的动力煤数据类型：{type(raw_data).__name__}")
        if raw_df.empty:
            return pd.DataFrame(columns=list(FUEL_COLUMNS))
        col_map, _ = _map_columns(raw_df, _COAL_ALIASES)
        if "trade_date" not in col_map or "price_cny_per_ton" not in col_map:
            raise ValueError("动力煤数据缺少 trade_date 或 price_cny_per_ton 列")
        dates = pd.to_datetime(raw_df[col_map["trade_date"]], errors="coerce").dt.strftime("%Y-%m-%d")
        index_code = (
            raw_df[col_map["index_code"]].astype(str).str.strip()
            if "index_code" in col_map
            else pd.Series([self.default_index_code] * len(raw_df))
        )
        index_name = (
            raw_df[col_map["index_name"]].astype(str).str.strip()
            if "index_name" in col_map
            else pd.Series([self.default_index_name] * len(raw_df))
        )
        heat_kcal = (
            pd.to_numeric(raw_df[col_map["heat_kcal"]], errors="coerce").astype("Int64")
            if "heat_kcal" in col_map
            else pd.Series([self.default_heat_kcal] * len(raw_df), dtype="Int64")
        )
        source_col = (
            raw_df[col_map["source_id"]].astype(str).str.strip()
            if "source_id" in col_map
            else pd.Series([self.source_id] * len(raw_df))
        )
        return pd.DataFrame({
            "trade_date": dates.values,
            "index_code": index_code.values,
            "index_name": index_name.values,
            "price_cny_per_ton": pd.to_numeric(raw_df[col_map["price_cny_per_ton"]], errors="coerce").astype("float64").values,
            "heat_kcal": heat_kcal.values,
            "source_id": source_col.values,
        }).loc[:, list(FUEL_COLUMNS)].sort_values(["trade_date", "index_code"]).reset_index(drop=True)

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        notes, has_hard_error = check_table_structure("macro_fuel_benchmarks", df)
        if has_hard_error:
            return False, notes, True
        if df["price_cny_per_ton"].isna().any():
            return False, ["price_cny_per_ton 存在空值或非数字"], True
        bad = (df["price_cny_per_ton"] < 100.0) | (df["price_cny_per_ton"] > 4000.0)
        if bool(bad.any()):
            notes.append(f"动力煤价格有 {int(bad.sum())} 条超出 [100, 4000] 元/吨合理区间")
        return len(notes) == 0, notes, False

    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        is_valid, notes, _ = self._audit(df)
        return is_valid, notes
