"""回测时点、数据质量和 CLI/API 一致性。"""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from powerkit.cli import main
from powerkit.datasource.store import MarketDataStore
from powerkit.models import PowerInputError
from powerkit.quant import backtest_prices_from_store, rolling_price_backtest
from powerkit.settings import Settings
from powerkit.web import create_app


def spot(days=22, slots=24):
    ts = pd.date_range("2026-10-01", periods=days * slots, freq=f"{1440 // slots}min")
    x = np.arange(len(ts))
    base = 300 + np.sin(2 * np.pi * x / slots) * 120 + 10 * (ts.day_of_week < 5)
    return pd.DataFrame(
        {
            "timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "trade_date": ts.strftime("%Y-%m-%d"),
            "point_id": 1 + x % slots,
            "province": "SD",
            "rt_price": base + np.sin(x * 0.8) * 8,
            "da_price": base + np.sin(x * 0.7) * 5,
            "price_gap": np.sin(x * 0.8) * 8 - np.sin(x * 0.7) * 5,
            "total_load": 1000,
            "net_load": base * 10,
            "is_negative": 0,
            "source_id": "test",
        }
    )


class CausalBacktestTests(unittest.TestCase):
    def test_ridge_distinguishes_corrupt_features_from_missing_forecasts(self):
        frame = spot(16)
        frame.loc[frame.index[-1], "da_price"] = np.nan
        report = rolling_price_backtest(frame)
        self.assertEqual(report["exog_feature_days"], {"da_price": 2})
        self.assertEqual(report["exog_imputed_points"], {"da_price": 1})
        self.assertTrue(any("缺失 1 点" in text for text in report["warnings"]))
        frame["da_price"] = np.nan
        report = rolling_price_backtest(frame)
        self.assertEqual(report["exog_features_used"], [])
        self.assertEqual(report["exog_imputed_points"], {"da_price": 0})
        self.assertTrue(any("2 个预测日" in text for text in report["warnings"]))
        frame["da_price"] = frame["da_price"].astype(object)
        for value in ("错填", True, "inf", "1e999"):
            with self.subTest(value=value), self.assertRaisesRegex(PowerInputError, "da_price 第 2 条"):
                frame.at[1, "da_price"] = value
                rolling_price_backtest(frame)

    def test_new_observations_cannot_change_history_or_previously_available_features(self):
        frame = spot(28, 96)
        future = frame.trade_date > "2026-10-17"
        opts = dict(train_days=10, include_predictions=True)
        original = rolling_price_backtest(frame[~future], **opts)
        frame.loc[future, "rt_price"] = -800
        frame.loc[future, "da_price"] = np.nan
        frame.loc[:, "net_load"] = frame.rt_price  # 默认不可用的事后实测值
        extended = rolling_price_backtest(frame, **opts)
        self.assertEqual(extended["exog_features_used"], ["da_price"])
        for model, rows in original["predictions"].items():
            self.assertEqual(rows, extended["predictions"][model][: len(rows)], model)
            self.assertIsNone(rows[0]["p50"])
            self.assertLessEqual(rows[-1]["p10"], rows[-1]["p50"])
            self.assertLessEqual(rows[-1]["p50"], rows[-1]["p90"])

    def test_target_day_observations_do_not_change_prediction_or_bands(self):
        df = spot()
        first = rolling_price_backtest(df, include_predictions=True)
        df.loc[df.trade_date == "2026-10-22", "rt_price"] = 99999
        second = rolling_price_backtest(df, include_predictions=True)
        for model in first["predictions"]:
            for a, b in zip(first["predictions"][model][-24:], second["predictions"][model][-24:]):
                for key in ("predicted", "p10", "p50", "p90"):
                    self.assertEqual(a[key], b[key])

    def test_window_is_bounded_and_zero_ridge_handles_collinearity(self):
        frame = spot(36)  # 8 日校准 + 8 日拟合 + 7 日滞后均已离开修改区间
        opts = dict(train_days=8, ridge_alpha=0, include_predictions=True)
        r = rolling_price_backtest(frame, **opts)
        frame.loc[frame.trade_date < "2026-10-11", "rt_price"] = 100
        other = rolling_price_backtest(frame, **opts)
        for model in r["predictions"]:
            self.assertEqual(r["predictions"][model][-24:], other["predictions"][model][-24:])
        base = next(m for m in r["leaderboard"] if m["model"] == "lag_1d")
        self.assertEqual(base["relative_mae"], 1)
        self.assertIsNone(base["dm_stat"])
        self.assertIsNone(base["dm_pvalue"])

    def test_24_96_rolling_replay_and_no_hindsight_model(self):
        for slots in (24, 96):
            report = rolling_price_backtest(
                spot(16, slots).sample(frac=1, random_state=2),
                storage_model="lag_1d",
                storage_params={"include_periods": True},
                include_predictions=True,
            )
            self.assertEqual(report["storage_model"], "lag_1d")
            self.assertEqual(report["test_points"], slots * 2)
            self.assertEqual(report["storage"]["assumptions"]["total_days"], "2")
            self.assertEqual(report["storage"]["spread_stats"]["total_hours"], 48)
            self.assertEqual(len(report["storage"]["strategies"]["ex_ante_plan"]["periods"]), 2 * slots)
            self.assertEqual(report["storage"]["forecast_mode"], "provided")
            self.assertEqual(report["storage"]["daily_breakdown"][0]["trade_date"], "2026-10-15")
        for options in (
            {"storage_model": "best_model"},
            {"storage_params": {}},
            {"storage_model": "lag_7d", "storage_params": {"mode": "horizon"}},
        ):
            with self.assertRaises(PowerInputError):
                rolling_price_backtest(spot(), **options)

    def test_grid_missing_slots_days_nonfinite_and_mixed_sources(self):
        df = spot(15)
        for invalid in (
            df.drop(7),
            df.loc[df.trade_date != "2026-10-04"],
            df.assign(rt_price=np.inf),
            df.assign(point_id=1),
            df.assign(point_id=1.5),
            df.assign(source_id=["x", "y"] * (len(df) // 2)),
            df.assign(trade_date="2026-13-41"),
            df.assign(timestamp=df.timestamp.shift(1)),
        ):
            with self.subTest(rows=len(invalid)), self.assertRaises(PowerInputError):
                rolling_price_backtest(invalid, train_days=7)
        for kw in (
            {"models": ["lag_1d", "lag_1d"]},
            {"exog_cols": ["price_gap"]},
            {"exog_cols": ["rt_price"]},
            {"train_days": 7.1},
            {"ridge_alpha": "inf"},
            {"min_calib_residuals": 0},
            {"include_predictions": "false"},
        ):
            with self.subTest(kw=kw), self.assertRaises(PowerInputError):
                rolling_price_backtest(df, **kw)

    def test_store_rejects_truncated_coverage_and_ambiguous_source(self):
        with tempfile.TemporaryDirectory() as home:
            store = MarketDataStore(Path(home) / "market_data.sqlite3")
            frame = spot(16)
            store.upsert_spot_prices(frame)
            store.upsert_spot_prices(frame.assign(source_id="second"))
            args = store, "山东", "2026-10-01", "2026-10-16"
            with self.assertRaisesRegex(PowerInputError, "spot_source_id"):
                backtest_prices_from_store(*args)
            report = backtest_prices_from_store(*args, spot_source_id="test")
            self.assertEqual(report["source"]["source_id"], "test")
            with self.assertRaisesRegex(PowerInputError, "仅覆盖"):
                backtest_prices_from_store(*args[:3], "2026-10-17", spot_source_id="test")

    def test_cli_api_and_invalid_inputs(self):
        frame = spot(16)
        with (
            tempfile.TemporaryDirectory() as home,
            TestClient(create_app(Settings(Path(home)))) as client,
        ):
            url = "/api/v1/quant/price/backtest"
            options = {"records": frame.to_dict("records"), "storage_model": "lag_7d", "exog_cols": []}
            response = client.post(url, json=options)
            self.assertEqual(response.status_code, 200, response.text[:240])
            path = Path(home) / "prices.csv"
            frame.to_csv(path, index=False)
            with redirect_stdout(StringIO()) as out:
                code = main(
                    [
                        "quant-price-backtest",
                        "--file",
                        str(path),
                        "--storage-model",
                        "lag_7d",
                        "--exog-cols",
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertEqual(response.json(), json.loads(out.getvalue()))
            for kw in (
                {"train_days": "8"},
                {"models": {}},
                {"target_col": []},
                {"province": "SD"},
                {"storage_params": {"mode": "horizon"}},
            ):
                with self.subTest(kw=kw):
                    self.assertEqual(client.post(url, json={**options, **kw}).status_code, 422)
            file = Path(home) / "bad.json"
            file.write_text("{")
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["quant-price-backtest", "--file", str(file), "--json"]), 2)
            self.assertEqual(json.loads(out.getvalue())["error"]["code"], "INVALID_FILE")
