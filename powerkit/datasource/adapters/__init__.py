"""power-kit 标准化数据源适配器集合。"""

from powerkit.datasource.adapters.local_csv import LocalCSVAdapter, ZhidianDCAdapter
from powerkit.datasource.adapters.macro import CoalBenchmarkAdapter, TradingCalendarAdapter
from powerkit.datasource.adapters.news_crawler import PowerNewsCrawlerAdapter
from powerkit.datasource.adapters.open_meteo import OpenMeteoAdapter
from powerkit.datasource.adapters.public_quotes import ManualImportAdapter, WebScraperAdapter
from powerkit.datasource.adapters.rest_api import RestAPIAdapter

__all__ = [
    "LocalCSVAdapter",
    "ZhidianDCAdapter",
    "OpenMeteoAdapter",
    "ManualImportAdapter",
    "WebScraperAdapter",
    "TradingCalendarAdapter",
    "CoalBenchmarkAdapter",
    "RestAPIAdapter",
    "PowerNewsCrawlerAdapter",
]
