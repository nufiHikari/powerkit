"""power-kit 标准化数据源接口层（独立 SQLite market_data.sqlite3）。"""

from powerkit._exports import lazy_exports

__all__, __getattr__, __dir__ = lazy_exports(globals(), {
    "BasePowerDataAdapter": (".base", "BasePowerDataAdapter"),
    "MarketDataStore": (".store", "MarketDataStore"),
    "ProvinceProfile": (".profiles", "ProvinceProfile"),
    "WeatherStation": (".profiles", "WeatherStation"),
    "PROVINCE_PROFILES": (".profiles", "PROVINCE_PROFILES"),
    "WEATHER_STATIONS": (".profiles", "WEATHER_STATIONS"),
    "normalize_province": (".profiles", "normalize_province"),
    "get_province_profile": (".profiles", "get_province_profile"),
    "resolve_weather_station": (".profiles", "resolve_weather_station"),
    "build_15min_grid": (".base", "build_15min_grid"),
    "timestamp_to_point_id": (".base", "timestamp_to_point_id"),
    "audit_spot_dataframe": (".base", "audit_spot_dataframe"),
    "LocalCSVAdapter": (".adapters", "LocalCSVAdapter"),
    "ZhidianDCAdapter": (".adapters", "ZhidianDCAdapter"),
    "OpenMeteoAdapter": (".adapters", "OpenMeteoAdapter"),
    "ManualImportAdapter": (".adapters", "ManualImportAdapter"),
    "WebScraperAdapter": (".adapters", "WebScraperAdapter"),
    "TradingCalendarAdapter": (".adapters", "TradingCalendarAdapter"),
    "CoalBenchmarkAdapter": (".adapters", "CoalBenchmarkAdapter"),
    "RestAPIAdapter": (".adapters", "RestAPIAdapter"),
    "PowerNewsCrawlerAdapter": (".adapters", "PowerNewsCrawlerAdapter"),
    "NEWS_SOURCE_PRESETS": (".adapters.news_crawler", "NEWS_SOURCE_PRESETS"),
    "list_news_presets": (".adapters.news_crawler", "list_news_presets"),
    "sync_news_to_notices": (".adapters.news_crawler", "sync_news_to_notices"),
    "build_feature_wide_table": (".features", "build_feature_wide_table"),
    "to_storage_sim_payload": (".features", "to_storage_sim_payload"),
    "export_pyomo_arbitrage_script": (".features", "export_pyomo_arbitrage_script"),
    "evaluate_price_forecast": (".features", "evaluate_price_forecast"),
})
