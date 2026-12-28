"""power-kit 标准化数据源接口层（独立 SQLite market_data.sqlite3）。"""

from powerkit.datasource.adapters import (
    CoalBenchmarkAdapter,
    LocalCSVAdapter,
    ManualImportAdapter,
    OpenMeteoAdapter,
    PowerNewsCrawlerAdapter,
    RestAPIAdapter,
    TradingCalendarAdapter,
    WebScraperAdapter,
    ZhidianDCAdapter,
)
from powerkit.datasource.adapters.news_crawler import (
    NEWS_SOURCE_PRESETS,
    list_news_presets,
    sync_news_to_notices,
)
from powerkit.datasource.base import (
    BasePowerDataAdapter,
    audit_spot_dataframe,
    build_15min_grid,
    timestamp_to_point_id,
)
from powerkit.datasource.features import (
    build_feature_wide_table,
    evaluate_price_forecast,
    export_pyomo_arbitrage_script,
    to_storage_sim_payload,
)
from powerkit.datasource.profiles import (
    PROVINCE_PROFILES,
    WEATHER_STATIONS,
    ProvinceProfile,
    WeatherStation,
    get_province_profile,
    normalize_province,
    resolve_weather_station,
)
from powerkit.datasource.store import MarketDataStore

__all__ = [
    "BasePowerDataAdapter",
    "MarketDataStore",
    "ProvinceProfile",
    "WeatherStation",
    "PROVINCE_PROFILES",
    "WEATHER_STATIONS",
    "normalize_province",
    "get_province_profile",
    "resolve_weather_station",
    "build_15min_grid",
    "timestamp_to_point_id",
    "audit_spot_dataframe",
    "LocalCSVAdapter",
    "ZhidianDCAdapter",
    "OpenMeteoAdapter",
    "ManualImportAdapter",
    "WebScraperAdapter",
    "TradingCalendarAdapter",
    "CoalBenchmarkAdapter",
    "RestAPIAdapter",
    "PowerNewsCrawlerAdapter",
    "NEWS_SOURCE_PRESETS",
    "list_news_presets",
    "sync_news_to_notices",
    "build_feature_wide_table",
    "to_storage_sim_payload",
    "export_pyomo_arbitrage_script",
    "evaluate_price_forecast",
]
