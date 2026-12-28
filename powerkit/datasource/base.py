"""数据源适配器抽象契约、时间轴对齐工具与质量自检清单。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime, timezone
import re
from typing import Any
from uuid import uuid4

import pandas as pd

from powerkit.datasource.profiles import (
    get_province_profile,
    normalize_news_scope,
    normalize_province,
)
from powerkit.datasource.store import (
    CALENDAR_COLUMNS,
    FUEL_COLUMNS,
    NEWS_COLUMNS,
    SPOT_COLUMNS,
    TOU_COLUMNS,
    WEATHER_COLUMNS,
    MarketDataStore,
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

TABLE_PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "market_spot_prices": ("province", "timestamp", "source_id"),
    "market_tou_tariffs": (
        "province",
        "effective_month",
        "voltage_level",
        "user_type",
        "period_type",
        "source_id",
    ),
    "weather_boundary_features": ("province", "station_tag", "timestamp", "source_id"),
    "market_calendar": ("trade_date",),
    "macro_fuel_benchmarks": ("trade_date", "index_code", "source_id"),
    "market_news": ("source_id", "url"),
}

TABLE_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "market_spot_prices": SPOT_COLUMNS,
    "market_tou_tariffs": TOU_COLUMNS,
    "weather_boundary_features": WEATHER_COLUMNS,
    "market_calendar": CALENDAR_COLUMNS,
    "macro_fuel_benchmarks": FUEL_COLUMNS,
    "market_news": NEWS_COLUMNS,
}


def validate_date_range(start_date: str, end_date: str) -> tuple[date, date]:
    """校验 YYYY-MM-DD 日期范围，保证 start_date <= end_date。"""
    if not isinstance(start_date, str) or not DATE_RE.fullmatch(start_date.strip()):
        raise ValueError(f"start_date 必须为 YYYY-MM-DD 格式：{start_date!r}")
    if not isinstance(end_date, str) or not DATE_RE.fullmatch(end_date.strip()):
        raise ValueError(f"end_date 必须为 YYYY-MM-DD 格式：{end_date!r}")
    start = date.fromisoformat(start_date.strip())
    end = date.fromisoformat(end_date.strip())
    if start > end:
        raise ValueError(f"start_date ({start_date}) 不能晚于 end_date ({end_date})")
    return start, end


def build_15min_grid(start_date: str, end_date: str) -> pd.DatetimeIndex:
    """构建东八区 15 分钟标准时间轴（每日 96 点：00:00:00 至 23:45:00）。"""
    start, end = validate_date_range(start_date, end_date)
    return pd.date_range(
        start=f"{start.isoformat()} 00:00:00",
        end=f"{end.isoformat()} 23:45:00",
        freq="15min",
    )


def timestamp_to_point_id(ts_series: pd.Series) -> pd.Series:
    """将精确时间戳映射为 1..96 时段序号（00:00 -> 1, 23:45 -> 96）。"""
    dt = pd.to_datetime(ts_series, format="%Y-%m-%d %H:%M:%S", errors="coerce")
    return (dt.dt.hour * 4 + dt.dt.minute // 15 + 1).astype("Int64")


def check_table_structure(table_name: str, df: pd.DataFrame) -> tuple[list[str], bool]:
    """检查目标表的硬性结构约束：非空、列完备、主键无空值无重复、时间格式合法。"""
    notes: list[str] = []
    if not isinstance(df, pd.DataFrame):
        return ["输出数据不是 pandas.DataFrame"], True
    if df.empty:
        return ["数据为空，无有效记录"], True
    required_cols = TABLE_REQUIRED_COLUMNS.get(table_name, ())
    missing_cols = [col for col in required_cols if col not in df.columns]
    if missing_cols:
        return [f"缺少必要列：{missing_cols}"], True

    pk = TABLE_PRIMARY_KEYS.get(table_name, ())
    for col in pk:
        null_cnt = int(df[col].isna().sum())
        if null_cnt > 0:
            notes.append(f"主键列 {col} 存在 {null_cnt} 条空值")
    if notes:
        return notes, True

    dup_cnt = int(df.duplicated(subset=list(pk)).sum())
    if dup_cnt > 0:
        return [f"联合主键 {pk} 存在 {dup_cnt} 条重复记录"], True

    if "timestamp" in df.columns:
        bad_ts = ~df["timestamp"].astype(str).str.fullmatch(TS_RE.pattern)
        bad_cnt = int(bad_ts.sum())
        if bad_cnt > 0:
            return [f"timestamp 列存在 {bad_cnt} 条非法格式（需 YYYY-MM-DD HH:MM:SS）"], True
        parsed_ts = pd.to_datetime(df["timestamp"], format="%Y-%m-%d %H:%M:%S", errors="coerce")
        invalid_cnt = int(parsed_ts.isna().sum())
        if invalid_cnt > 0:
            return [f"timestamp 列存在 {invalid_cnt} 条无效日期时间"], True

    for date_col in ("trade_date", "publish_date"):
        if date_col in df.columns:
            bad_date = ~df[date_col].astype(str).str.fullmatch(DATE_RE.pattern)
            bad_cnt = int(bad_date.sum())
            if bad_cnt > 0:
                return [f"{date_col} 列存在 {bad_cnt} 条非法格式（需 YYYY-MM-DD）"], True
            parsed_dt = pd.to_datetime(df[date_col], format="%Y-%m-%d", errors="coerce")
            if int(parsed_dt.isna().sum()) > 0:
                return [f"{date_col} 列存在无效日历日期"], True

    return [], False


def audit_spot_dataframe(
    df: pd.DataFrame,
    *,
    price_bounds: tuple[float, float] | None = None,
    expected_points_per_day: int = 96,
) -> tuple[bool, list[str], bool]:
    """
    现货电价数据质量自检清单：
    1. 时间戳连续性与 96 点完整性检查（软性告警 -> PARTIAL）
    2. 价格合理性边界检查（结合各省申报/出清上下限，软性告警 -> PARTIAL）
    3. 空值与重复主键检查（主键空值/重复/全空价格 -> 硬性错误 FAILED）
    """
    notes, has_hard_error = check_table_structure("market_spot_prices", df)
    if has_hard_error:
        return False, notes, True

    # 检查是否两类电价全空
    da_all_null = bool(df["da_price"].isna().all())
    rt_all_null = bool(df["rt_price"].isna().all())
    if da_all_null and rt_all_null:
        return False, ["da_price 与 rt_price 全部为空，无法入库"], True

    # 1. 按 (province, source_id, trade_date) 检查时间戳连续性与完整性
    for (prov, src, day), group in df.groupby(["province", "source_id", "trade_date"], sort=True):
        count = len(group)
        if count != expected_points_per_day:
            notes.append(
                f"{prov} {day} ({src}) 点位数量为 {count}，预期 {expected_points_per_day} 点"
            )
        parsed = pd.to_datetime(group["timestamp"], format="%Y-%m-%d %H:%M:%S").sort_values()
        if len(parsed) >= 2:
            step_minutes = 1440 // expected_points_per_day
            expected_delta = pd.Timedelta(minutes=step_minutes)
            diffs = parsed.diff().dropna()
            gaps = int((diffs != expected_delta).sum())
            if gaps > 0:
                notes.append(f"{prov} {day} ({src}) 存在 {gaps} 处时间戳间隔不连续")

    # 2. 价格合理性边界检查
    for prov, group in df.groupby("province", sort=True):
        if price_bounds is not None:
            low, high = price_bounds
        else:
            try:
                profile = get_province_profile(str(prov))
                low, high = profile.min_price_mwh, profile.max_price_mwh
            except ValueError:
                low, high = -200.0, 2000.0
        for col in ("da_price", "rt_price"):
            series = pd.to_numeric(group[col], errors="coerce").dropna()
            if series.empty:
                continue
            out_mask = (series < low) | (series > high)
            out_cnt = int(out_mask.sum())
            if out_cnt > 0:
                notes.append(
                    f"{prov} {col} 有 {out_cnt} 条记录超出合理区间 [{low}, {high}] 元/MWh"
                    f"（范围 [{series.min():.2f}, {series.max():.2f}]）"
                )

    # 3. 局部空值提示
    for col in ("da_price", "rt_price"):
        null_cnt = int(df[col].isna().sum())
        if 0 < null_cnt < len(df):
            notes.append(f"{col} 存在 {null_cnt} 条空值")

    return len(notes) == 0, notes, False


class BasePowerDataAdapter(ABC):
    """power-kit 标准化数据源适配器抽象基类。"""

    source_id: str = "unknown"
    target_table: str = "market_spot_prices"
    allow_national_scope: bool = False

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        source_id: str | None = None,
    ) -> None:
        self._store = store
        if source_id is not None:
            self.source_id = source_id

    @property
    def store(self) -> MarketDataStore:
        if self._store is None:
            self._store = MarketDataStore()
        return self._store

    @abstractmethod
    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> Any:
        """从远端 API、网页或本地文件读取原始数据。"""
        pass

    @abstractmethod
    def normalize(self, raw_data: Any) -> pd.DataFrame:
        """清洗字段名、统一单位（元/MWh）、对齐 15 分钟/小时级时间轴。"""
        pass

    @abstractmethod
    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        """
        数据质量自检清单：
        1. 时间戳连续性与 96 点完整性检查
        2. 价格合理性边界检查（结合各省申报/出清上下限）
        3. 空值与重复主键检查
        """
        pass

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        struct_notes, has_hard_error = check_table_structure(self.target_table, df)
        if has_hard_error:
            return False, struct_notes, True
        is_valid, notes = self.validate(df)
        merged = list(dict.fromkeys([*struct_notes, *notes]))
        return is_valid and not merged, merged, False

    def _filter_range(self, df: pd.DataFrame, start_date: str, end_date: str) -> pd.DataFrame:
        if df.empty:
            return df
        if "trade_date" in df.columns:
            mask = (df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)
            return df.loc[mask].reset_index(drop=True)
        if "publish_date" in df.columns:
            mask = (df["publish_date"] >= start_date) & (df["publish_date"] <= end_date)
            return df.loc[mask].reset_index(drop=True)
        if "timestamp" in df.columns:
            start_ts = f"{start_date} 00:00:00"
            end_ts = f"{end_date} 23:59:59"
            mask = (df["timestamp"] >= start_ts) & (df["timestamp"] <= end_ts)
            return df.loc[mask].reset_index(drop=True)
        return df

    def run_pipeline(
        self,
        province: str,
        start_date: str,
        end_date: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """标准执行入口：fetch -> normalize -> validate -> 入库并写 task_ledger。"""
        strict = bool(kwargs.pop("strict", False))
        raise_on_error = bool(kwargs.pop("raise_on_error", False))
        task_id = str(uuid4())
        adapter_name = self.__class__.__name__
        target_date = start_date if start_date == end_date else f"{start_date}..{end_date}"
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        prov_code = province

        try:
            prov_code = normalize_news_scope(province) if self.allow_national_scope else normalize_province(province)
            start_dt, end_dt = validate_date_range(start_date, end_date)
            start_str, end_str = start_dt.isoformat(), end_dt.isoformat()
            target_date = start_str if start_str == end_str else f"{start_str}..{end_str}"

            raw_data = self.fetch(prov_code, start_str, end_str, **kwargs)
            df = self.normalize(raw_data)
            df = self._filter_range(df, start_str, end_str)

            is_valid, notes, has_hard_error = self._audit(df)
            audit_notes = "; ".join(notes)

            if has_hard_error or (strict and not is_valid):
                status = "FAILED"
                record_count = 0
            elif not is_valid:
                status = "PARTIAL"
                record_count = self.store.upsert_table(self.target_table, df)
            else:
                status = "SUCCESS"
                record_count = self.store.upsert_table(self.target_table, df)

            self.store.record_task(
                task_id=task_id,
                adapter_name=adapter_name,
                target_date=target_date,
                status=status,
                record_count=record_count,
                audit_notes=audit_notes,
                created_at=created_at,
            )
            return {
                "task_id": task_id,
                "adapter_name": adapter_name,
                "source_id": self.source_id,
                "target_table": self.target_table,
                "province": prov_code,
                "target_date": target_date,
                "status": status,
                "record_count": record_count,
                "is_valid": is_valid,
                "audit_notes": notes,
                "created_at": created_at,
            }
        except Exception as exc:
            note = f"{type(exc).__name__}: {exc}"
            self.store.record_task(
                task_id=task_id,
                adapter_name=adapter_name,
                target_date=target_date,
                status="FAILED",
                record_count=0,
                audit_notes=note,
                created_at=created_at,
            )
            if raise_on_error:
                raise
            return {
                "task_id": task_id,
                "adapter_name": adapter_name,
                "source_id": self.source_id,
                "target_table": self.target_table,
                "province": prov_code,
                "target_date": target_date,
                "status": "FAILED",
                "record_count": 0,
                "is_valid": False,
                "audit_notes": [note],
                "created_at": created_at,
            }
