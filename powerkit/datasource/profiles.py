"""31 省市场画像、省份编码归一与气象观测站坐标注册表。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProvinceProfile:
    code: str
    name: str
    grid_zone: str
    min_price_mwh: float
    max_price_mwh: float
    has_spot: bool
    default_station_tag: str


@dataclass(frozen=True)
class WeatherStation:
    station_tag: str
    province: str
    name: str
    latitude: float
    longitude: float
    role: str = "load_center"


PROVINCE_PROFILES: dict[str, ProvinceProfile] = {
    "GD": ProvinceProfile("GD", "广东", "CSG", 0.0, 1500.0, True, "GD_LOAD_CENTER"),
    "SD": ProvinceProfile("SD", "山东", "SGCC", -100.0, 1500.0, True, "SD_LOAD_CENTER"),
    "SX": ProvinceProfile("SX", "山西", "SGCC", 0.0, 1500.0, True, "SX_LOAD_CENTER"),
    "JS": ProvinceProfile("JS", "江苏", "SGCC", 0.0, 1500.0, True, "JS_LOAD_CENTER"),
    "AH": ProvinceProfile("AH", "安徽", "SGCC", 0.0, 1500.0, True, "AH_LOAD_CENTER"),
    "ZJ": ProvinceProfile("ZJ", "浙江", "SGCC", -200.0, 1500.0, True, "ZJ_LOAD_CENTER"),
    "SH": ProvinceProfile("SH", "上海", "SGCC", -200.0, 2000.0, True, "JS_LOAD_CENTER"),
    "GS": ProvinceProfile("GS", "甘肃", "SGCC", 40.0, 1500.0, True, "SX_WIND_PV_BASE"),
    "MG": ProvinceProfile("MG", "蒙西", "IMPC", -200.0, 2000.0, True, "SX_WIND_PV_BASE"),
    "SC": ProvinceProfile("SC", "四川", "SGCC", -200.0, 2000.0, True, "GD_LOAD_CENTER"),
    "HB": ProvinceProfile("HB", "湖北", "SGCC", -200.0, 2000.0, True, "AH_LOAD_CENTER"),
    "HN": ProvinceProfile("HN", "湖南", "SGCC", -200.0, 2000.0, False, "GD_LOAD_CENTER"),
    "FJ": ProvinceProfile("FJ", "福建", "SGCC", -200.0, 2000.0, True, "ZJ_LOAD_CENTER"),
    "HEN": ProvinceProfile("HEN", "河南", "SGCC", -200.0, 2000.0, False, "SD_LOAD_CENTER"),
    "JX": ProvinceProfile("JX", "江西", "SGCC", -200.0, 2000.0, False, "ZJ_LOAD_CENTER"),
    "LN": ProvinceProfile("LN", "辽宁", "SGCC", -200.0, 2000.0, True, "SD_WIND_BASE"),
    "HL": ProvinceProfile("HL", "黑龙江", "SGCC", -200.0, 2000.0, False, "SD_WIND_BASE"),
    "JL": ProvinceProfile("JL", "吉林", "SGCC", -200.0, 2000.0, False, "SD_WIND_BASE"),
    "HE": ProvinceProfile("HE", "河北", "SGCC", -200.0, 2000.0, True, "SD_LOAD_CENTER"),
    "BJ": ProvinceProfile("BJ", "北京", "SGCC", -200.0, 2000.0, False, "SD_LOAD_CENTER"),
    "TJ": ProvinceProfile("TJ", "天津", "SGCC", -200.0, 2000.0, False, "SD_LOAD_CENTER"),
    "CQ": ProvinceProfile("CQ", "重庆", "SGCC", -200.0, 2000.0, False, "AH_LOAD_CENTER"),
    "SN": ProvinceProfile("SN", "陕西", "SGCC", -200.0, 2000.0, False, "SX_LOAD_CENTER"),
    "NX": ProvinceProfile("NX", "宁夏", "SGCC", -200.0, 2000.0, False, "SX_WIND_PV_BASE"),
    "QH": ProvinceProfile("QH", "青海", "SGCC", -200.0, 2000.0, False, "SX_WIND_PV_BASE"),
    "XJ": ProvinceProfile("XJ", "新疆", "SGCC", -200.0, 2000.0, False, "SX_WIND_PV_BASE"),
    "YN": ProvinceProfile("YN", "云南", "CSG", -200.0, 2000.0, False, "GD_LOAD_CENTER"),
    "GX": ProvinceProfile("GX", "广西", "CSG", -200.0, 2000.0, False, "GD_LOAD_CENTER"),
    "GZ": ProvinceProfile("GZ", "贵州", "CSG", -200.0, 2000.0, False, "GD_LOAD_CENTER"),
    "HI": ProvinceProfile("HI", "海南", "CSG", -200.0, 2000.0, False, "GD_WIND_OFFSHORE"),
    "XZ": ProvinceProfile("XZ", "西藏", "SGCC", -200.0, 2000.0, False, "SX_WIND_PV_BASE"),
}

WEATHER_STATIONS: dict[str, WeatherStation] = {
    "GD_LOAD_CENTER": WeatherStation("GD_LOAD_CENTER", "GD", "广东珠三角负荷中心（广州）", 23.1291, 113.2644, "load_center"),
    "GD_WIND_OFFSHORE": WeatherStation("GD_WIND_OFFSHORE", "GD", "广东阳江海风基地", 21.8579, 111.9822, "wind_base"),
    "SD_LOAD_CENTER": WeatherStation("SD_LOAD_CENTER", "SD", "山东济淄负荷中心（济南）", 36.6512, 117.1201, "load_center"),
    "SD_PV_BASE": WeatherStation("SD_PV_BASE", "SD", "山东鲁北光伏基地（德州）", 37.4341, 116.3575, "pv_base"),
    "SD_WIND_BASE": WeatherStation("SD_WIND_BASE", "SD", "山东半岛风电基地（烟台）", 37.4638, 121.4479, "wind_base"),
    "SX_LOAD_CENTER": WeatherStation("SX_LOAD_CENTER", "SX", "山西太原负荷中心", 37.8706, 112.5489, "load_center"),
    "SX_WIND_PV_BASE": WeatherStation("SX_WIND_PV_BASE", "SX", "山西晋北风光基地（大同）", 40.0768, 113.3001, "hybrid_base"),
    "JS_LOAD_CENTER": WeatherStation("JS_LOAD_CENTER", "JS", "江苏苏南负荷中心（苏州）", 31.2989, 120.5853, "load_center"),
    "AH_LOAD_CENTER": WeatherStation("AH_LOAD_CENTER", "AH", "安徽合肥负荷中心", 31.8206, 117.2272, "load_center"),
    "ZJ_LOAD_CENTER": WeatherStation("ZJ_LOAD_CENTER", "ZJ", "浙江杭州负荷中心", 30.2741, 120.1551, "load_center"),
}

_SUFFIXES = (
    "壮族自治区",
    "回族自治区",
    "维吾尔自治区",
    "自治区",
    "省",
    "市",
)

_PROVINCE_ALIASES: dict[str, str] = {}
for _code, _profile in PROVINCE_PROFILES.items():
    _PROVINCE_ALIASES[_code] = _code
    _PROVINCE_ALIASES[_profile.name] = _code

_PROVINCE_ALIASES.update({
    "内蒙古": "MG",
    "内蒙": "MG",
    "蒙西电网": "MG",
    "内蒙古西部": "MG",
    "IM": "MG",
    "NM": "MG",
    "HA": "HEN",
    "HEB": "HE",
    "SHX": "SN",
})


def normalize_province(value: str) -> str:
    """将省份编码或中文简称/全称统一转换为标准省份编码。"""
    if not isinstance(value, str):
        raise ValueError(f"省份编码必须是字符串：{value!r}")
    raw = value.strip()
    if not raw:
        raise ValueError("省份编码不能为空")
    upper = raw.upper()
    if upper in _PROVINCE_ALIASES:
        return _PROVINCE_ALIASES[upper]
    cleaned = raw
    for suffix in _SUFFIXES:
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break
    if cleaned in _PROVINCE_ALIASES:
        return _PROVINCE_ALIASES[cleaned]
    if cleaned.upper() in _PROVINCE_ALIASES:
        return _PROVINCE_ALIASES[cleaned.upper()]
    raise ValueError(f"未知省份编码或名称：{value!r}")


def normalize_news_scope(value: str) -> str:
    """将资讯查询/采集作用域归一为 ALL、NATIONAL 或 31 省标准编码。"""
    if not isinstance(value, str):
        raise ValueError(f"省份或作用域必须是字符串：{value!r}")
    raw = value.strip()
    if not raw:
        raise ValueError("省份或作用域不能为空")
    upper = raw.upper()
    if upper in ("ALL", "*") or raw == "全部":
        return "ALL"
    if upper in ("NATIONAL", "CN", "CHINA") or raw in ("全国", "国家", "全市场"):
        return "NATIONAL"
    return normalize_province(raw)


def get_province_profile(value: str) -> ProvinceProfile:
    code = normalize_province(value)
    return PROVINCE_PROFILES[code]


def resolve_weather_station(
    province: str,
    station_tag: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
) -> WeatherStation:
    """按观测点标签或显式经纬度解析气象观测站。"""
    code = normalize_province(province)
    if latitude is not None or longitude is not None:
        if latitude is None or longitude is None:
            raise ValueError("latitude 与 longitude 必须同时指定")
        lat = float(latitude)
        lon = float(longitude)
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"经纬度超出合法范围：lat={lat}, lon={lon}")
        tag = (station_tag or f"{code}_CUSTOM").strip()
        return WeatherStation(tag, code, f"{code} 自定义观测点", lat, lon, "custom")

    tag = (station_tag or PROVINCE_PROFILES[code].default_station_tag).strip()
    if tag not in WEATHER_STATIONS:
        known = ", ".join(sorted(WEATHER_STATIONS))
        raise ValueError(f"未知观测站标签 {tag!r}；可选：{known}，或显式传入 latitude/longitude")
    station = WEATHER_STATIONS[tag]
    return station
