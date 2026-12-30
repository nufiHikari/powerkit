"""本地文件与垂直平台导入适配器（LocalCSVAdapter / ZhidianDCAdapter）。"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Literal

import pandas as pd

from powerkit.datasource.base import (
    MONTH_RE,
    BasePowerDataAdapter,
    audit_spot_dataframe,
    check_table_structure,
    timestamp_to_point_id,
)
from powerkit.datasource.columns import (
    SPOT_ALIASES as _SPOT_ALIASES, clean_header_key as _clean_header_key, price_multiplier,
)
from powerkit.datasource.profiles import normalize_province
from powerkit.datasource.store import SPOT_COLUMNS, TOU_COLUMNS, MarketDataStore

ENCODINGS = ("utf-8-sig", "gb18030", "gbk")
VALID_PERIOD_TYPES = ("尖峰", "高峰", "平段", "低谷", "深谷")

_TOU_ALIASES: dict[str, tuple[str, ...]] = {
    "province": ("province", "prov", "省份", "省"),
    "effective_month": ("effective_month", "month", "生效月份", "月份", "执行月份"),
    "voltage_level": ("voltage_level", "voltage", "电压等级", "电压"),
    "user_type": ("user_type", "customer_type", "用电类别", "用户类型", "用电类型"),
    "period_type": ("period_type", "tou_period", "时段类型", "分时类型", "峰谷时段"),
    "price_kwh": ("price_kwh", "tariff_kwh", "综合到户电价", "到户电价", "电价", "代理购电价"),
    "source_id": ("source_id", "source", "数据来源", "来源"),
}

_PERIOD_SYNONYMS = {
    "尖峰": "尖峰",
    "尖峰时段": "尖峰",
    "尖": "尖峰",
    "peak_sharp": "尖峰",
    "critical_peak": "尖峰",
    "高峰": "高峰",
    "高峰时段": "高峰",
    "峰": "高峰",
    "peak": "高峰",
    "平段": "平段",
    "平": "平段",
    "平段时段": "平段",
    "平时": "平段",
    "flat": "平段",
    "mid": "平段",
    "低谷": "低谷",
    "低谷时段": "低谷",
    "谷": "低谷",
    "valley": "低谷",
    "off_peak": "低谷",
    "深谷": "深谷",
    "深谷时段": "深谷",
    "deep_valley": "深谷",
}

_TIME_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def _map_columns(df: pd.DataFrame, aliases: dict[str, tuple[str, ...]]) -> tuple[dict[str, str], dict[str, str]]:
    """返回 {canonical_name: original_col_name} 与反向原始列名表。"""
    cleaned_to_orig: dict[str, str] = {}
    for col in df.columns:
        raw = str(col).strip().lstrip("\ufeff")
        cleaned_to_orig[_clean_header_key(raw)] = str(col)
        cleaned_to_orig[raw.lower()] = str(col)

    matched: dict[str, str] = {}
    for canonical, candidates in aliases.items():
        for cand in candidates:
            key = _clean_header_key(cand)
            if cand.lower() in cleaned_to_orig:
                matched[canonical] = cleaned_to_orig[cand.lower()]
                break
            if key in cleaned_to_orig:
                matched[canonical] = cleaned_to_orig[key]
                break
    return matched, cleaned_to_orig


def read_tabular_file(
    path: Path | str,
    *,
    encoding: str | None = None,
    sheet_name: str | int = 0,
) -> pd.DataFrame:
    """读取 CSV / TSV / XLSX / JSON 本地文件，自动兼容 UTF-8/GB18030/GBK 编码。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"数据文件不存在：{file_path}")
    suffix = file_path.suffix.lower()
    if suffix == ".xlsx":
        return pd.read_excel(file_path, sheet_name=sheet_name, engine="openpyxl")
    if suffix == ".json":
        raw = json.loads(file_path.read_text(encoding=encoding or "utf-8-sig"))
        if isinstance(raw, list):
            return pd.DataFrame(raw)
        if isinstance(raw, dict):
            for key in ("data", "records", "rows", "items"):
                if isinstance(raw.get(key), list):
                    return pd.DataFrame(raw[key])
            return pd.DataFrame([raw])
        raise ValueError(f"不支持的 JSON 数据结构：{type(raw).__name__}")
    if suffix not in (".csv", ".tsv"):
        raise ValueError(f"仅支持 CSV、TSV、XLSX、JSON 文件，不支持 {suffix!r}")

    sep = "\t" if suffix == ".tsv" else ","
    encodings = (encoding,) if encoding else ENCODINGS
    last_err: Exception | None = None
    for enc in encodings:
        try:
            return pd.read_csv(file_path, sep=sep, encoding=enc)
        except UnicodeDecodeError as exc:
            last_err = exc
    raise ValueError(f"无法使用 {encodings} 解码文件 {file_path}") from last_err


def _normalize_month(value: Any) -> str | None:
    if pd.isna(value):
        return None
    text = str(value).strip().replace("/", "-").replace(".", "-")
    match = re.match(r"^(\d{4})-(\d{1,2})", text)
    if not match:
        return text
    return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}"


def _parse_time_minutes(value: Any) -> int | None:
    if pd.isna(value):
        return None
    text = str(value).strip()
    match = _TIME_HHMM_RE.fullmatch(text)
    if not match:
        return None
    hh = int(match.group(1))
    mm = int(match.group(2))
    if int(match.group(3) or "0") or mm % 15:
        return None
    if hh == 24 and mm == 0:
        return 1440
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh * 60 + mm
    return None


def _build_spot_timestamps(
    df: pd.DataFrame,
    col_map: dict[str, str],
    *,
    series_keys: list[pd.Series],
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """返回 (trade_date_str, timestamp_str, point_id_int64) 序列。"""
    if "timestamp" in col_map:
        raw_ts = df[col_map["timestamp"]].astype("string").str.strip().str.replace(
            r"\+08:?00$", "", regex=True
        )
        # 兼容 "YYYY-MM-DD 24:00" 或 "YYYY-MM-DD 24:00:00" 终点标签
        ends = raw_ts.str.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]24:00(?::00)?", na=False)
        local = raw_ts.str.replace(r"[ T]24:00(?::00)?$", " 00:00:00", regex=True)
        dt = pd.to_datetime(local, format="ISO8601", errors="coerce")
        if dt.isna().any() or not pd.api.types.is_datetime64_dtype(dt) or not (dt.dt.floor("15min") == dt).all():
            raise ValueError("timestamp 须为对齐 15 分钟的本地时间戳")
        if ends.any():
            dt = dt + pd.to_timedelta(ends.astype(int), unit="D")
            minutes = dt.dt.hour * 60 + dt.dt.minute
            label_days = raw_ts.str[:10]
            dt = dt - _end_offset(minutes.mask(ends, 1440), [*series_keys, label_days])
        trade_dates = dt.dt.strftime("%Y-%m-%d")
        timestamps = dt.dt.strftime("%Y-%m-%d %H:%M:%S")
        point_ids = timestamp_to_point_id(timestamps)
        return trade_dates, timestamps, point_ids

    if "trade_date" not in col_map:
        raise ValueError("现货数据缺少 timestamp 或 trade_date 列")

    raw_date = pd.to_datetime(df[col_map["trade_date"]], errors="coerce")
    if raw_date.isna().any() or not (raw_date.dt.normalize() == raw_date).all():
        raise ValueError("trade_date 必须为有效日期，不能含非零时刻")
    date_str = raw_date.dt.strftime("%Y-%m-%d")

    if "time" in col_map:
        mins = df[col_map["time"]].map(_parse_time_minutes)
        if mins.isna().any():
            bad_cnt = int(mins.isna().sum())
            raise ValueError(f"time 列存在 {bad_cnt} 条无法解析的时间文本")
        mins_int = mins.astype(int)
        # 如果包含 24:00，自动识别为终点标签并前移一个步长
        if (mins_int == 1440).any():
            offset = _end_offset(mins_int, [*series_keys, date_str])
        else:
            offset = pd.Timedelta(0)
        dt = raw_date + pd.to_timedelta(mins_int, unit="m") - offset
        timestamps = dt.dt.strftime("%Y-%m-%d %H:%M:%S")
        point_ids = timestamp_to_point_id(timestamps)
        return date_str, timestamps, point_ids

    if "point_id" in col_map:
        pts_int = _point_numbers(df[col_map["point_id"]])
        groups = pts_int.groupby([*series_keys, date_str], sort=False)
        hourly = (groups.transform("max") <= 24) & (groups.transform("size") <= 24)
        offset_min = (pts_int - 1) * 15
        offset_min = offset_min.where(~hourly, offset_min * 4)
        dt = raw_date + pd.to_timedelta(offset_min, unit="m")
        timestamps = dt.dt.strftime("%Y-%m-%d %H:%M:%S")
        point_ids = (offset_min // 15 + 1).astype("Int64")
        return date_str, timestamps, point_ids

    raise ValueError("现货数据需提供 timestamp，或同时提供 trade_date 与 time/point_id")


def _end_offset(minutes, keys):
    """各省、来源、日期独立识别时段终点，时间缺失不能扩大步长。"""
    ending = minutes.eq(1440).groupby(keys, sort=False).transform("any")
    if (ending & minutes.eq(0)).any():
        raise ValueError("同一天不能混用 00:00 起点与 24:00 终点")
    hourly = minutes.mod(60).eq(0).groupby(keys, sort=False).transform("all")
    return pd.to_timedelta(ending.astype(int) * (15 + 45 * hourly.astype(int)), unit="m")


def _point_numbers(values):
    pts = pd.to_numeric(values, errors="coerce")
    if (pts.isna().any() or not pts.between(1, 96).all() or (pts % 1).any()
            or pd.api.types.is_bool_dtype(pts)):
        raise ValueError("point_id 须为 1 至 96 的整数")
    return pts.astype(int)


def normalize_spot_dataframe(
    raw_df: pd.DataFrame,
    *,
    default_province: str,
    source_id: str,
    price_unit: str | None = None,
    hourly_mode: str = "expand_96",
) -> pd.DataFrame:
    """将原始现货 DataFrame 标准化为 market_spot_prices 表结构。"""
    if raw_df.empty:
        return pd.DataFrame(columns=list(SPOT_COLUMNS))
    col_map, _ = _map_columns(raw_df, _SPOT_ALIASES)
    if "da_price" not in col_map and "rt_price" not in col_map:
        raise ValueError("现货数据缺少电价列（da_price / rt_price / price / 出清电价）")

    if "province" in col_map:
        provinces = raw_df[col_map["province"]].map(
            lambda v: default_province if pd.isna(v) or not str(v).strip() else normalize_province(str(v))
        )
    else:
        provinces = pd.Series([default_province] * len(raw_df), index=raw_df.index)

    if "source_id" in col_map:
        sources = raw_df[col_map["source_id"]].map(
            lambda v: source_id if pd.isna(v) or not str(v).strip() else str(v).strip()
        )
    else:
        sources = pd.Series([source_id] * len(raw_df), index=raw_df.index)

    trade_date, timestamp, point_id = _build_spot_timestamps(raw_df, col_map, series_keys=[provinces, sources])
    if "timestamp" in col_map and "trade_date" in col_map:
        day = pd.to_datetime(raw_df[col_map["trade_date"]], errors="coerce").dt.strftime("%Y-%m-%d")
        if day.isna().any() or not (trade_date == day).all():
            raise ValueError("timestamp 与 trade_date 日期不一致")
    if "point_id" in col_map and ("time" in col_map or "timestamp" in col_map):
        supplied = _point_numbers(raw_df[col_map["point_id"]])
        keys = [provinces, sources, trade_date]
        matches = supplied.eq(point_id).groupby(keys).transform("all")
        hourly = (supplied * 4 - 3).eq(point_id).groupby(keys).transform("all")
        if not (matches | hourly).all():
            raise ValueError("point_id 与时段起点不一致")

    def _price_col(key: str) -> pd.Series:
        if key not in col_map:
            return pd.Series([float("nan")] * len(raw_df), index=raw_df.index, dtype="float64")
        orig = col_map[key]
        vals = pd.to_numeric(raw_df[orig], errors="coerce").astype("float64")
        unit = price_unit or ("CNY/kWh" if price_multiplier(orig) == 1000 else "CNY/MWh")
        if unit == "CNY/kWh":
            vals = vals * 1000.0
        elif unit != "CNY/MWh":
            raise ValueError(f"不支持的价格单位：{unit!r}；仅支持 CNY/MWh 或 CNY/kWh")
        return vals

    da_price = _price_col("da_price")
    rt_price = _price_col("rt_price")

    total_load = (
        pd.to_numeric(raw_df[col_map["total_load"]], errors="coerce").astype("float64")
        if "total_load" in col_map
        else pd.Series([float("nan")] * len(raw_df), index=raw_df.index, dtype="float64")
    )
    if "net_load" in col_map:
        net_load = pd.to_numeric(raw_df[col_map["net_load"]], errors="coerce").astype("float64")
    else:
        net_load = pd.Series([float("nan")] * len(raw_df), index=raw_df.index, dtype="float64")

    # 净负荷推导：Net Load = Total Load - Renewable Output
    if "renewable_output" in col_map:
        renewable = pd.to_numeric(raw_df[col_map["renewable_output"]], errors="coerce").astype("float64")
        calc_net = total_load - renewable
        net_load = net_load.where(net_load.notna(), calc_net)
    elif "wind_output" in col_map or "pv_output" in col_map:
        wind = (
            pd.to_numeric(raw_df[col_map["wind_output"]], errors="coerce").astype("float64")
            if "wind_output" in col_map
            else pd.Series([float("nan")] * len(raw_df), index=raw_df.index, dtype="float64")
        )
        pv = (
            pd.to_numeric(raw_df[col_map["pv_output"]], errors="coerce").astype("float64")
            if "pv_output" in col_map
            else pd.Series([float("nan")] * len(raw_df), index=raw_df.index, dtype="float64")
        )
        has_any_ren = wind.notna() | pv.notna()
        ren = (wind.fillna(0.0) + pv.fillna(0.0)).where(has_any_ren, float("nan"))
        calc_net = total_load - ren
        net_load = net_load.where(net_load.notna(), calc_net)

    out = pd.DataFrame({
        "province": provinces.values,
        "trade_date": trade_date.values,
        "point_id": point_id.values,
        "timestamp": timestamp.values,
        "da_price": da_price.values,
        "rt_price": rt_price.values,
        "price_gap": (rt_price - da_price).values,
        "total_load": total_load.values,
        "net_load": net_load.values,
        "is_negative": ((da_price < 0) | (rt_price < 0)).astype(int).values,
        "source_id": sources.values,
    })

    if hourly_mode == "expand_96":
        out = _maybe_expand_hourly_to_96(out)

    # 重算派生列保证一致性
    out["price_gap"] = out["rt_price"] - out["da_price"]
    out["is_negative"] = ((out["da_price"] < 0) | (out["rt_price"] < 0)).astype(int)
    return out.loc[:, list(SPOT_COLUMNS)].sort_values(
        ["province", "source_id", "timestamp"]
    ).reset_index(drop=True)


def _maybe_expand_hourly_to_96(df: pd.DataFrame) -> pd.DataFrame:
    """将纯小时级（每日 <= 24 条且全为整点）的数据扩展为 15 分钟 96 点。"""
    if df.empty:
        return df
    # 一次分组标记可展开的序列，避免为每户、每天构建四张小表。
    keys = ["province", "source_id", "trade_date"]
    daily = [df[k] for k in keys]
    dt = pd.to_datetime(df["timestamp"], format="%Y-%m-%d %H:%M:%S", errors="coerce")
    eligible = dt.eq(dt.dt.floor("h")) & ~df.duplicated(keys + ["timestamp"], keep=False)
    group = eligible.groupby(daily, sort=False)
    expand = group.transform("all") & (group.transform("size") <= 24)
    if not expand.any():
        return df
    hourly = df.loc[expand]
    result = hourly.loc[hourly.index.repeat(4)].reset_index(drop=True)
    offset = pd.to_timedelta(result.index % 4 * 15, unit="m")
    shifted = dt[expand].repeat(4).reset_index(drop=True) + offset
    result["timestamp"] = shifted.dt.strftime("%Y-%m-%d %H:%M:%S")
    result["point_id"] = (shifted.dt.hour * 4 + shifted.dt.minute // 15 + 1).astype("Int64")
    return pd.concat([df.loc[~expand], result], ignore_index=True)


def normalize_tou_dataframe(
    raw_df: pd.DataFrame,
    *,
    default_province: str,
    source_id: str,
) -> pd.DataFrame:
    """将原始分时电价 DataFrame 标准化为 market_tou_tariffs 表结构。"""
    if raw_df.empty:
        return pd.DataFrame(columns=list(TOU_COLUMNS))
    col_map, _ = _map_columns(raw_df, _TOU_ALIASES)
    required = ("effective_month", "voltage_level", "user_type", "period_type", "price_kwh")
    missing = [key for key in required if key not in col_map]
    if missing:
        raise ValueError(f"分时电价表缺少必要列：{missing}")

    if "province" in col_map:
        provinces = raw_df[col_map["province"]].map(
            lambda v: default_province if pd.isna(v) or not str(v).strip() else normalize_province(str(v))
        )
    else:
        provinces = pd.Series([default_province] * len(raw_df), index=raw_df.index)

    if "source_id" in col_map:
        sources = raw_df[col_map["source_id"]].map(
            lambda v: source_id if pd.isna(v) or not str(v).strip() else str(v).strip()
        )
    else:
        sources = pd.Series([source_id] * len(raw_df), index=raw_df.index)

    period_series = raw_df[col_map["period_type"]].map(
        lambda v: None
        if pd.isna(v)
        else _PERIOD_SYNONYMS.get(str(v).strip().lower(), _PERIOD_SYNONYMS.get(str(v).strip(), str(v).strip()))
    )

    out = pd.DataFrame({
        "province": provinces.values,
        "effective_month": raw_df[col_map["effective_month"]].map(_normalize_month).values,
        "voltage_level": raw_df[col_map["voltage_level"]].map(lambda v: None if pd.isna(v) else str(v).strip()).values,
        "user_type": raw_df[col_map["user_type"]].map(lambda v: None if pd.isna(v) else str(v).strip()).values,
        "period_type": period_series.values,
        "price_kwh": pd.to_numeric(raw_df[col_map["price_kwh"]], errors="coerce").astype("float64").values,
        "source_id": sources.values,
    })
    return out.loc[:, list(TOU_COLUMNS)].reset_index(drop=True)


def audit_tou_dataframe(df: pd.DataFrame) -> tuple[bool, list[str], bool]:
    notes, has_hard_error = check_table_structure("market_tou_tariffs", df)
    if has_hard_error:
        return False, notes, True
    if df["price_kwh"].isna().any():
        return False, [f"price_kwh 存在 {int(df['price_kwh'].isna().sum())} 条空值或非数字"], True
    bad_month = ~df["effective_month"].astype(str).str.fullmatch(MONTH_RE.pattern)
    if bool(bad_month.any()):
        notes.append(f"effective_month 存在 {int(bad_month.sum())} 条非法月份格式（需 YYYY-MM）")
    bad_period = ~df["period_type"].isin(VALID_PERIOD_TYPES)
    if bool(bad_period.any()):
        invalid_vals = sorted(set(df.loc[bad_period, "period_type"].astype(str)))
        notes.append(f"存在非标准时段类型：{invalid_vals}（标准：{VALID_PERIOD_TYPES}）")
    out_of_bounds = (df["price_kwh"] < -1.0) | (df["price_kwh"] > 5.0)
    if bool(out_of_bounds.any()):
        notes.append(f"price_kwh 有 {int(out_of_bounds.sum())} 条超出 [-1.0, 5.0] 元/kWh 合理范围")
    return len(notes) == 0, notes, False


class LocalCSVAdapter(BasePowerDataAdapter):
    """本地 CSV / TSV / XLSX / JSON 适配器，支持现货 96/24 点与分时电价表导入。"""

    source_id = "local_csv"
    target_table = "market_spot_prices"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        file_path: Path | str | None = None,
        dataset_type: Literal["auto", "spot", "tou"] = "auto",
        source_id: str | None = None,
        price_unit: str | None = None,
        hourly_mode: Literal["expand_96", "keep_hourly"] = "expand_96",
        price_bounds: tuple[float, float] | None = None,
        encoding: str | None = None,
        sheet_name: str | int = 0,
    ) -> None:
        super().__init__(store=store, source_id=source_id)
        if dataset_type not in ("auto", "spot", "tou"):
            raise ValueError(f"dataset_type 仅支持 auto/spot/tou：{dataset_type!r}")
        if hourly_mode not in ("expand_96", "keep_hourly"):
            raise ValueError(f"hourly_mode 仅支持 expand_96/keep_hourly：{hourly_mode!r}")
        self.file_path = Path(file_path) if file_path is not None else None
        self.dataset_type = dataset_type
        self.price_unit = price_unit
        self.hourly_mode = hourly_mode
        self.price_bounds = price_bounds
        self.encoding = encoding
        self.sheet_name = sheet_name
        if dataset_type == "tou":
            self.target_table = "market_tou_tariffs"
        else:
            self.target_table = "market_spot_prices"

    def _detect_type(self, df: pd.DataFrame) -> str:
        if self.dataset_type != "auto":
            return self.dataset_type
        tou_map, _ = _map_columns(df, _TOU_ALIASES)
        if {"period_type", "effective_month", "voltage_level"}.issubset(tou_map):
            return "tou"
        return "spot"

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        prov_code = normalize_province(province)
        path = kwargs.get("file_path", self.file_path)
        if path is None:
            raise ValueError("必须提供 file_path（构造参数或 fetch/run_pipeline 关键字参数）")
        encoding = kwargs.get("encoding", self.encoding)
        sheet_name = kwargs.get("sheet_name", self.sheet_name)
        raw_df = read_tabular_file(path, encoding=encoding, sheet_name=sheet_name)
        return {
            "df": raw_df,
            "province": prov_code,
            "start_date": start_date,
            "end_date": end_date,
        }

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, dict) and "df" in raw_data:
            raw_df = raw_data["df"]
            default_province = str(raw_data.get("province", "GD"))
        elif isinstance(raw_data, pd.DataFrame):
            raw_df = raw_data
            default_province = "GD"
        else:
            raise TypeError(f"不支持的原始数据类型：{type(raw_data).__name__}")

        detected = self._detect_type(raw_df)
        if detected == "tou":
            self.target_table = "market_tou_tariffs"
            return normalize_tou_dataframe(
                raw_df, default_province=default_province, source_id=self.source_id
            )
        self.target_table = "market_spot_prices"
        return normalize_spot_dataframe(
            raw_df,
            default_province=default_province,
            source_id=self.source_id,
            price_unit=self.price_unit,
            hourly_mode=self.hourly_mode,
        )

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        if self.target_table == "market_tou_tariffs":
            return audit_tou_dataframe(df)
        expected = 96 if self.hourly_mode == "expand_96" else 24
        return audit_spot_dataframe(
            df,
            price_bounds=self.price_bounds,
            expected_points_per_day=expected,
        )

    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        is_valid, notes, _ = self._audit(df)
        return is_valid, notes


class ZhidianDCAdapter(LocalCSVAdapter):
    """智电 DC (energydc.cn) 历史分时电价与代理购电表导入适配器。"""

    source_id = "zhidian_dc"
    target_table = "market_tou_tariffs"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        file_path: Path | str | None = None,
        source_id: str | None = None,
        encoding: str | None = None,
        sheet_name: str | int = 0,
    ) -> None:
        super().__init__(
            store=store,
            file_path=file_path,
            dataset_type="tou",
            source_id=source_id or "zhidian_dc",
            encoding=encoding,
            sheet_name=sheet_name,
        )
