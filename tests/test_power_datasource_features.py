from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import pandas as pd

from powerkit.datasource.adapters import (
    CoalBenchmarkAdapter,
    LocalCSVAdapter,
    OpenMeteoAdapter,
    TradingCalendarAdapter,
)
from powerkit.datasource.features import (
    build_feature_wide_table,
    evaluate_price_forecast,
    export_pyomo_arbitrage_script,
    to_storage_sim_payload,
)
from powerkit.datasource.store import MarketDataStore
from powerkit.engine.storage_dispatch import simulate_storage

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples" / "datasource"


class DatasourceFeatureAndCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-ds-feat-")
        self.home = Path(self.temp.name)
        self.store = MarketDataStore(db_path=self.home / "market_data.sqlite3")
        LocalCSVAdapter(store=self.store, file_path=SAMPLES / "sd_spot_96.csv").run_pipeline(
            "SD", "2026-12-20", "2026-12-20"
        )
        OpenMeteoAdapter(store=self.store, station_tag="SD_PV_BASE").run_pipeline(
            "SD", "2026-12-20", "2026-12-20", raw_json_path=SAMPLES / "open_meteo_sd_sample.json"
        )
        TradingCalendarAdapter(store=self.store).run_pipeline("SD", "2026-12-01", "2026-12-31")
        CoalBenchmarkAdapter(store=self.store).run_pipeline(
            "SD", "2026-12-01", "2026-12-31",
            records=[{"trade_date": "2026-12-18", "price_cny_per_ton": 815.0}],
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_wide_table_and_storage_bridge(self) -> None:
        wide = build_feature_wide_table(
            self.store, "SD", "2026-12-20", "2026-12-20", station_tag="SD_PV_BASE"
        )
        self.assertEqual(len(wide), 96)
        for col in (
            "da_price",
            "rt_price",
            "net_load",
            "net_load_ramp",
            "is_negative",
            "is_spike",
            "pumped_storage_regime",
            "temperature",
            "wind_speed_100m",
            "shortwave_rad",
            "day_type",
            "coal_price_cny_per_ton",
        ):
            self.assertIn(col, wide.columns)

        self.assertGreater(int(wide["is_negative"].sum()), 0)
        self.assertGreater(int(wide["is_spike"].sum()), 0)
        self.assertTrue(wide["temperature"].notna().all())
        self.assertTrue((wide["coal_price_cny_per_ton"] == 815.0).all())
        self.assertEqual(set(wide["pumped_storage_regime"].unique()), {-1, 0, 1})

        # 与既有 storage_dispatch.simulate_storage 端到端联动
        payload = to_storage_sim_payload(
            wide,
            power_mw=1,
            energy_min_mwh=0,
            energy_max_mwh=2,
            initial_mwh=0,
            energy_step_mwh="0.25",
            eta_c="1",
            eta_d="1",
        )
        sim_result = simulate_storage(payload)
        hindsight = float(sim_result["strategies"]["hindsight_upper_bound"]["net_revenue"])
        self.assertGreater(hindsight, 0.0)

        script = export_pyomo_arbitrage_script(wide)
        self.assertIn("pyomo.environ", script)
        self.assertIn("appsi_highs", script)
        self.assertIn("soc_terminal", script)

    def test_forecast_metrics_and_dm(self) -> None:
        y_true = [100.0, 200.0, 300.0, 400.0, 500.0]
        y_pred = [110.0, 190.0, 310.0, 390.0, 510.0]
        y_naive = [150.0, 150.0, 200.0, 300.0, 400.0]
        metrics = evaluate_price_forecast(y_true, y_pred, y_naive=y_naive)
        self.assertAlmostEqual(metrics["mae"], 10.0)
        self.assertAlmostEqual(metrics["rmse"], 10.0)
        self.assertIsNotNone(metrics["smape"])
        self.assertLess(metrics["mase"], 1.0)
        self.assertLess(metrics["dm_stat"], 0.0)
        self.assertTrue(0.0 <= metrics["p_value"] <= 1.0)

        perfect = evaluate_price_forecast(y_true, y_true)
        self.assertEqual(perfect["mae"], 0.0)
        self.assertEqual(perfect["smape"], 0.0)

    def test_cli_datasource_commands(self) -> None:
        cli_home = self.home / "cli-home"
        env = {
            **os.environ,
            "POWER_HOME": str(cli_home),
            "PYTHONPATH": str(REPO),
        }

        def run_json(*args: str, expected_code: int = 0) -> dict:
            proc = subprocess.run(
                [sys.executable, "-m", "powerkit.cli", *args, "--json"],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=45,
            )
            self.assertEqual(proc.returncode, expected_code, f"{args}\n{proc.stdout}\n{proc.stderr}")
            lines = proc.stdout.strip().splitlines()
            self.assertEqual(len(lines), 1, proc.stdout)
            return json.loads(lines[0])

        spot = run_json(
            "ds-ingest-csv", "--province", "SD",
            "--start", "2026-12-20", "--end", "2026-12-20",
            "--file", str(SAMPLES / "sd_spot_96.csv"),
        )
        self.assertEqual((spot["status"], spot["record_count"]), ("SUCCESS", 96))

        tou = run_json(
            "ds-ingest-csv", "--province", "SD",
            "--start", "2026-12-01", "--end", "2026-12-31",
            "--file", str(SAMPLES / "zhidian_tou_sample.csv"),
            "--dataset-type", "tou",
        )
        self.assertEqual((tou["status"], tou["record_count"]), ("SUCCESS", 15))

        weather = run_json(
            "ds-fetch-weather", "--province", "SD",
            "--start", "2026-12-20", "--end", "2026-12-20",
            "--station-tag", "SD_PV_BASE",
            "--raw-json", str(SAMPLES / "open_meteo_sd_sample.json"),
        )
        self.assertEqual((weather["status"], weather["record_count"]), ("SUCCESS", 96))

        cal = run_json("ds-sync-calendar", "--start", "2026-12-01", "--end", "2026-12-31")
        self.assertEqual((cal["status"], cal["record_count"]), ("SUCCESS", 31))

        out_csv = cli_home / "features.csv"
        feat = run_json(
            "ds-features", "--province", "SD",
            "--start", "2026-12-20", "--end", "2026-12-20",
            "--station-tag", "SD_PV_BASE",
            "--out", str(out_csv),
        )
        self.assertEqual(feat["row_count"], 96)
        self.assertGreater(feat["negative_count"], 0)
        self.assertTrue(out_csv.is_file())
        self.assertEqual(len(pd.read_csv(out_csv)), 96)

        ledger = run_json("ds-ledger")
        self.assertEqual(ledger["total"], 4)

        missing = run_json(
            "ds-ingest-csv", "--province", "SD",
            "--start", "2026-12-20", "--end", "2026-12-20",
            "--file", str(cli_home / "nope.csv"),
            expected_code=3,
        )
        self.assertEqual(missing["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
