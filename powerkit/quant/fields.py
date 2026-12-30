"""储能与回测入口共用的参数名，注册路由时不加载数值计算依赖。"""

from powerkit.engine.storage_dispatch import FIELDS

STORAGE_FIELDS = (
    *FIELDS,
    "capex_cny_per_kwh",
    "replacement_fraction",
    "cycle_life",
    "calendar_degradation_pct_per_year",
    "om_var_cny_per_mwh",
    "auxiliary_loss_mw",
    "aux_tariff_cny_per_mwh",
    "demand_charge_cny_per_kw_month",
    "baseline_load_mw",
    "vat_rate",
    "spike_threshold",
    "mode",
    "include_periods",
    "start_date",
)
QUERY_FIELDS = ("province", "start_date", "end_date")
STORE_STORAGE_FIELDS = ("province", "end_date", "price_col", "forecast_col", "source_id", "records")
BACKTEST_FIELDS = (
    "records",
    *QUERY_FIELDS,
    "spot_source_id",
    "station_tag",
    "target_col",
    "date_col",
    "slot_col",
    "train_days",
    "models",
    "ridge_alpha",
    "similar_decay",
    "benchmark_model",
    "min_calib_residuals",
    "exog_cols",
    "include_predictions",
    "storage_model",
    "storage_params",
)
