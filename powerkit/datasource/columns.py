"""本地行情导入与直接研究共同使用的中英文列名。"""

import re
from typing import Any

SPOT_ALIASES: dict[str, tuple[str, ...]] = {
    "province": ("province", "prov", "省份", "省", "区域"),
    "trade_date": ("trade_date", "date", "delivery_date", "日期", "交易日", "交割日", "运行日"),
    "timestamp": ("timestamp", "datetime", "ts", "时间戳", "时间"),
    "time": ("time", "hhmm", "时刻", "时间点"),
    "point_id": ("point_id", "point", "slot", "period", "时段", "时段序号", "时段编号", "点号", "点位"),
    "da_price": (
        "da_price",
        "rq_price",
        "day_ahead_price",
        "日前电价",
        "日前出清电价",
        "日前出清价",
        "日前价格",
    ),
    "rt_price": (
        "rt_price",
        "ss_price",
        "real_time_price",
        "price",
        "clearing_price",
        "实时电价",
        "实时出清电价",
        "实时出清价",
        "出清电价",
        "实时价格",
    ),
    "total_load": (
        "total_load",
        "load",
        "system_load",
        "区域总负荷",
        "系统总负荷",
        "系统负荷",
        "总负荷",
        "负荷",
    ),
    "net_load": ("net_load", "净负荷", "统调净负荷"),
    "renewable_output": ("renewable_output", "renewable", "re_output", "新能源出力", "风光出力"),
    "wind_output": ("wind_output", "wind", "风电出力", "风电"),
    "pv_output": ("pv_output", "solar_output", "solar", "pv", "光伏出力", "光伏"),
    "source_id": ("source_id", "source", "数据来源", "来源"),
}


def clean_header_key(name: Any) -> str:
    text = str(name).strip().lstrip("\ufeff").lower()
    text = re.sub(r"[（(][^）)]*[）)]", "", text)
    text = re.sub(r"[\s\-_/]+", "_", text).strip("_")
    return text


_MARKET_FIELDS = {
    key: SPOT_ALIASES[key]
    for key in (
        "province",
        "trade_date",
        "timestamp",
        "time",
        "point_id",
        "da_price",
        "rt_price",
        "source_id",
    )
}
_MARKET_FIELDS["baseline_load_mw"] = ("baseline_load_mw", "基线负荷", "基线用电负荷")
_MARKET_FIELDS["is_workday"] = ("is_workday", "是否工作日", "工作日标记")
_MARKET_FIELDS["forecast_price"] = ("forecast_price", "预测电价", "电价预测值", "预测价")
MARKET_HEADERS = {
    clean_header_key(alias): key for key, aliases in _MARKET_FIELDS.items() for alias in aliases
}


def price_multiplier(name):
    """无单位价格沿用元/MWh。只对明确标注的元/kWh 做倍率换算。"""
    units = re.findall(r"[（(]([^）)]*)[）)]", str(name))
    if not units:
        return 1
    unit = re.sub(r"\s+", "", units[0]).lower()
    if len(units) == 1:
        if unit in ("元/kwh", "cny/kwh", "元/千瓦时"):
            return 1000
        if unit in ("元/mwh", "cny/mwh", "元/兆瓦时"):
            return 1
    raise ValueError(f"{name} 的电价单位不明确，请标明元/MWh 或元/kWh")
