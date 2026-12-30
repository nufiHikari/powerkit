"""power-quant：现货行情特征、电价预测回测与储能商业测算子包。

不依赖 powerkit.sim 或 powerkit.settle；直接复用 datasource.store / features
与 engine.storage_dispatch 的核心计算原语。
"""

from powerkit._exports import lazy_exports

__all__, __getattr__, __dir__ = lazy_exports(
    globals(),
    {
        "analyze_storage_economics": (".storage_economics", "analyze_storage_economics"),
        "analyze_storage_frame": (".storage_economics", "analyze_storage_frame"),
        "analyze_storage_from_store": (".storage_economics", "analyze_storage_from_store"),
        "backtest_prices_from_store": (".price_forecast", "backtest_prices_from_store"),
        "build_feature_wide_table": ("powerkit.datasource.features", "build_feature_wide_table"),
        "evaluate_price_forecast": ("powerkit.datasource.features", "evaluate_price_forecast"),
        "export_backtest_xlsx": (".exports", "backtest_xlsx"),
        "export_storage_xlsx": (".exports", "storage_xlsx"),
        "export_pyomo_arbitrage_script": (
            "powerkit.datasource.features",
            "export_pyomo_arbitrage_script",
        ),
        "rolling_price_backtest": (".price_forecast", "rolling_price_backtest"),
        "to_storage_sim_payload": ("powerkit.datasource.features", "to_storage_sim_payload"),
    },
)
