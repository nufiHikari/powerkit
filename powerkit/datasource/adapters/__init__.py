"""power-kit 标准化数据源适配器集合。"""

from powerkit._exports import lazy_exports

__all__, __getattr__, __dir__ = lazy_exports(globals(), {
    "LocalCSVAdapter": (".local_csv", "LocalCSVAdapter"),
    "ZhidianDCAdapter": (".local_csv", "ZhidianDCAdapter"),
    "OpenMeteoAdapter": (".open_meteo", "OpenMeteoAdapter"),
    "ManualImportAdapter": (".public_quotes", "ManualImportAdapter"),
    "WebScraperAdapter": (".public_quotes", "WebScraperAdapter"),
    "TradingCalendarAdapter": (".macro", "TradingCalendarAdapter"),
    "CoalBenchmarkAdapter": (".macro", "CoalBenchmarkAdapter"),
    "RestAPIAdapter": (".rest_api", "RestAPIAdapter"),
    "PowerNewsCrawlerAdapter": (".news_crawler", "PowerNewsCrawlerAdapter"),
})
