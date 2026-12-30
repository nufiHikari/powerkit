"""power-quant 单元测试：储能商业测算、电价滚动回测、CLI 与 HTTP API。"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from powerkit.cli import main as cli_main
from powerkit.datasource.store import MarketDataStore
from powerkit.models import PowerInputError
from powerkit.quant import (
    analyze_storage_economics,
    analyze_storage_from_store,
    backtest_prices_from_store,
    rolling_price_backtest,
)
from powerkit.settings import Settings
from powerkit.web import create_app


def _make_spot_df(days: int = 22, slots_per_day: int = 24) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    start = date(2026, 11, 1)
    rows = []
    for d in range(days):
        day = start + timedelta(days=d)
        is_workday = 1 if day.weekday() < 5 else 0
        for s in range(1, slots_per_day + 1):
            hour = s - 1
            diurnal = 120.0 * math.sin(2.0 * math.pi * (hour - 6) / 24.0)
            base = 350.0 + (40.0 if is_workday else -25.0) + diurnal
            da = round(base + float(rng.normal(0, 8)), 2)
            rt = round(da + float(rng.normal(0, 12)) + 0.05 * diurnal, 2)
            rows.append(
                {
                    "province": "SD",
                    "trade_date": day.isoformat(),
                    "point_id": s,
                    "timestamp": f"{day.isoformat()} {hour:02d}:00:00",
                    "da_price": da,
                    "rt_price": rt,
                    "price_gap": round(rt - da, 2),
                    "total_load": round(40000 + 8000 * is_workday + 50 * diurnal, 2),
                    "net_load": round(32000 + 7000 * is_workday + 40 * diurnal, 2),
                    "is_negative": int(rt < 0),
                    "source_id": "unit_test",
                }
            )
    return pd.DataFrame(rows)


class PowerQuantStorageTests(unittest.TestCase):
    def test_capex_derives_wear_cost_and_payback(self):
        # 24 小时典型谷峰电价
        prices = [100] * 6 + [300] * 6 + [200] * 4 + [600] * 4 + [250] * 4
        res = analyze_storage_economics(
            {
                "prices": prices,
                "dt_hours": "1",
                "power_mw": "1",
                "energy_min_mwh": "0",
                "energy_max_mwh": "2",
                "energy_step_mwh": "0.5",
                "eta_c": "0.9",
                "eta_d": "0.9",
                "capex_cny_per_kwh": "1200",
                "replacement_fraction": "0.6",
                "cycle_life": "6000",
                "calendar_degradation_pct_per_year": "1.0",
                "vat_rate": "0.13",
            }
        )
        # 1200 元/kWh * 1000 * 0.6 / 6000 = 120 元/MWh（典型磷酸铁锂度电折旧口径）
        self.assertEqual(res["assumptions"]["wear_cost_source"], "derived_from_capex")
        self.assertEqual(Decimal(res["assumptions"]["effective_wear_cost_cny_per_mwh"]), Decimal("120"))
        self.assertEqual(res["assumptions"]["capex_total_cny"], "2400000.00")

        hs = res["strategies"]["hindsight_upper_bound"]
        self.assertEqual(hs["capture_ratio"], "1")
        self.assertGreater(Decimal(hs["gross_arbitrage_cny"]), 0)
        self.assertGreater(Decimal(hs["equivalent_full_cycles"]), 0)
        self.assertLess(Decimal(hs["pre_tax_net_profit_cny"]), Decimal(hs["net_profit_cny"]))
        self.assertEqual(res["spread_stats"]["negative_price_hours"], 0.0)
        self.assertEqual(res["spread_stats"]["overall_spread"], 500.0)

    def test_high_wear_suppresses_arbitrage(self):
        # 价差仅 50 元/MWh，但磨损成本设为 100 元/MWh -> 事后最优也应选择不循环
        res = analyze_storage_economics(
            {
                "prices": [200, 250, 200, 250],
                "dt_hours": "1",
                "power_mw": "1",
                "energy_min_mwh": "0",
                "energy_max_mwh": "1",
                "energy_step_mwh": "0.5",
                "eta_c": "1",
                "eta_d": "1",
                "wear_cost": "100",
            }
        )
        hs = res["strategies"]["hindsight_upper_bound"]
        self.assertEqual(hs["discharged_mwh"], "0")
        self.assertEqual(hs["net_profit_cny"], "0.00")

    def test_demand_shaving_and_multi_day_daily_mode(self):
        # 两天 48 小时：每天峰荷 10MW，放电 1MW 可削峰 1MW
        prices = ([100] * 12 + [500] * 12) * 2
        baseline = ([5] * 12 + [10] * 12) * 2
        res = analyze_storage_economics(
            {
                "prices": prices,
                "forecast_prices": prices,
                "baseline_load_mw": baseline,
                "demand_charge_cny_per_kw_month": "30",
                "dt_hours": "1",
                "power_mw": "1",
                "energy_min_mwh": "0",
                "energy_max_mwh": "2",
                "energy_step_mwh": "0.5",
                "eta_c": "1",
                "eta_d": "1",
                "mode": "daily",
            }
        )
        self.assertEqual(res["mode"], "daily")
        self.assertEqual(len(res["daily_breakdown"]), 2)
        hs = res["strategies"]["hindsight_upper_bound"]
        self.assertGreaterEqual(Decimal(hs["demand_shaving_cny"]), 0)
        self.assertEqual(res["strategies"]["ex_ante_plan"]["capture_ratio"], "1")

    def test_invalid_inputs_raise_power_input_error(self):
        with self.assertRaises(PowerInputError):
            analyze_storage_economics({"prices": []})
        with self.assertRaises(PowerInputError):
            analyze_storage_economics({"prices": [100, 200], "forecast_prices": [100]})


class PowerQuantForecastTests(unittest.TestCase):
    def test_rolling_price_backtest_leaderboard_and_bands(self):
        df = _make_spot_df(days=24, slots_per_day=24)
        res = rolling_price_backtest(
            df,
            target_col="rt_price",
            train_days=14,
            min_calib_residuals=48,
        )
        self.assertEqual(res["test_days"], 10)
        self.assertEqual(res["test_points"], 240)
        self.assertIn("da_price", res["exog_features_used"])
        models = {r["model"] for r in res["leaderboard"]}
        self.assertEqual(models, {"lag_1d", "lag_7d", "similar_day_weighted", "ridge_regression"})
        # ridge 含 da_price，应显著优于朴素滞后
        by_model = {r["model"]: r for r in res["leaderboard"]}
        self.assertLess(by_model["ridge_regression"]["mae"], by_model["lag_1d"]["mae"])
        self.assertIsNotNone(by_model["ridge_regression"]["picp_80"])
        self.assertGreater(by_model["ridge_regression"]["band_points"], 0)
        self.assertEqual(len(res["sample_predictions"]), 24)

    def test_store_integration_and_api_and_cli(self):
        df = _make_spot_df(days=20, slots_per_day=24)
        with tempfile.TemporaryDirectory() as home:
            home_path = Path(home)
            store = MarketDataStore(home_path / "market_data.sqlite3")
            store.upsert_spot_prices(df)

            st_res = analyze_storage_from_store(
                store,
                "SD",
                "2026-11-01",
                "2026-11-02",
                dt_hours="1",
                energy_max_mwh="2",
                energy_step_mwh="0.5",
            )
            self.assertEqual(st_res["source"]["row_count"], 48)

            bt_res = backtest_prices_from_store(
                store,
                "SD",
                "2026-11-01",
                "2026-11-20",
                train_days=14,
                min_calib_residuals=24,
            )
            self.assertEqual(bt_res["test_days"], 6)

            app = create_app(Settings(home=home_path))
            client = TestClient(app)
            storage_input = {
                "prices": [100, 300, 150, 400],
                "dt_hours": "1",
                "energy_max_mwh": "1",
                "energy_step_mwh": "0.5",
            }
            r1 = client.post("/api/v1/quant/storage/analyze", json=storage_input)
            self.assertEqual(r1.status_code, 200, r1.text)
            self.assertIn("strategies", r1.json())

            r2 = client.post(
                "/api/v1/quant/price/backtest",
                json={
                    "province": "SD",
                    "start_date": "2026-11-01",
                    "end_date": "2026-11-20",
                    "train_days": 14,
                },
            )
            self.assertEqual(r2.status_code, 200, r2.text)
            self.assertIn("leaderboard", r2.json())

            # CLI smoke check
            in_json = home_path / "storage.json"
            in_json.write_text(json.dumps(storage_input))
            with redirect_stdout(StringIO()) as output:
                code = cli_main(["quant-storage-analyze", "--input", str(in_json), "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())["strategies"], r1.json()["strategies"])


if __name__ == "__main__":
    unittest.main()
