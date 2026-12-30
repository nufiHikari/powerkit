from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
import pandas as pd

from powerkit.datasource.adapters import (
    CoalBenchmarkAdapter,
    LocalCSVAdapter,
    ManualImportAdapter,
    OpenMeteoAdapter,
    RestAPIAdapter,
    TradingCalendarAdapter,
    WebScraperAdapter,
    ZhidianDCAdapter,
)
from powerkit.datasource.store import MarketDataStore
from powerkit.datasource.adapters.local_csv import normalize_spot_dataframe

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples" / "datasource"


class DatasourceAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-ds-adapters-")
        self.root = Path(self.temp.name)
        self.store = MarketDataStore(db_path=self.root / "market_data.sqlite3")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_multiple_hourly_sources_and_mixed_granularity_are_independent(self):
        def price_file(source, count):
            return pd.DataFrame({"trade_date": "2026-11-01", "source_id": source,
                                 "point_id": range(1, count + 1), "rt_price": range(count)})

        raw = pd.concat([price_file("first", 24), price_file("other", 24), price_file("quarter", 96)])
        for mode, count in [("keep_hourly", 24), ("expand_96", 96)]:
            out = normalize_spot_dataframe(raw, default_province="SD", source_id="default", hourly_mode=mode)
            for source in ("first", "other"):
                hourly = out.loc[out["source_id"] == source]
                self.assertEqual(len(hourly), count)
                self.assertEqual(hourly["point_id"].tolist(), list(range(1, 97, 96 // count)))
                self.assertEqual(hourly["rt_price"].tolist(), [i * 24 // count for i in range(count)])
            self.assertEqual(out.loc[out["source_id"] == "quarter", "rt_price"].tolist(), list(range(96)))

    def test_local_clock_validation_and_per_source_end_labels(self):
        options = {"default_province": "SD", "source_id": "local", "hourly_mode": "keep_hourly"}
        for changes in ({"point_id": 1.4}, {"point_id": 0}, {"point_id": 97}, {"time": "00:00:01"},
                        {"time": "00:10"}, {"time": "01:00", "point_id": 7},
                        {"timestamp": "2026-11-02 00:00:00"}, {"timestamp": "2026-11-01 00:00:30"}):
            raw = pd.DataFrame([{"trade_date": "2026-11-01", "rt_price": 200, **changes}])
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                normalize_spot_dataframe(raw, **options)
        raw = pd.DataFrame([{"trade_date": "2026-11-01", "source_id": key,
                             "time": f"{i:02d}:00", "rt_price": i}
                            for key, start in (("a", 0), ("b", 1)) for i in range(start, start + 24)])
        for frame in (raw, raw.assign(timestamp=raw.trade_date + " " + raw.time).drop(columns="time")):
            out = normalize_spot_dataframe(frame, **options)
            self.assertEqual(out["point_id"].tolist(), list(range(1, 97, 4)) * 2)
            self.assertEqual(out["trade_date"].unique().tolist(), ["2026-11-01"])

    def test_local_csv_sd_96_spot_and_auto_net_load(self) -> None:
        adapter = LocalCSVAdapter(store=self.store, file_path=SAMPLES / "sd_spot_96.csv")
        res = adapter.run_pipeline("山东", "2026-12-20", "2026-12-20")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["record_count"], 96)
        self.assertTrue(res["is_valid"])

        df = self.store.query_spot_prices("SD", "2026-12-20", "2026-12-20")
        self.assertEqual(len(df), 96)
        self.assertEqual(df["point_id"].tolist(), list(range(1, 97)))
        self.assertTrue((df["is_negative"] == 1).any())
        self.assertTrue(df["net_load"].notna().all())
        self.assertTrue(df["price_gap"].notna().all())
        # 校验 price_gap == rt_price - da_price
        diffs = (df["rt_price"] - df["da_price"] - df["price_gap"]).abs().max()
        self.assertLess(diffs, 1e-9)

        # 账本记录完整
        tasks = self.store.list_tasks(adapter_name="LocalCSVAdapter")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "SUCCESS")

    def test_local_csv_gd_96_and_zhidian_tou(self) -> None:
        gd = LocalCSVAdapter(store=self.store, file_path=SAMPLES / "gd_spot_96.csv")
        self.assertEqual(gd.run_pipeline("GD", "2026-12-20", "2026-12-20")["status"], "SUCCESS")

        tou = ZhidianDCAdapter(store=self.store, file_path=SAMPLES / "zhidian_tou_sample.csv")
        res = tou.run_pipeline("GD", "2026-12-01", "2026-12-31")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["record_count"], 15)
        self.assertEqual(len(self.store.query_tou_tariffs("GD", effective_month="2026-12")), 5)
        self.assertEqual(len(self.store.query_tou_tariffs("SD", effective_month="2026-12")), 5)
        self.assertEqual(len(self.store.query_tou_tariffs("SX", effective_month="2026-12")), 5)

    def test_local_csv_24h_expand_end_label_2400_and_kwh_conversion(self) -> None:
        csv_path = self.root / "hourly_end_kwh.csv"
        rows = ["trade_date,time,rq_price(元/kWh),ss_price(元/kWh),total_load"]
        for h in range(1, 25):
            rows.append(f"2026-12-20,{h:02d}:00,0.30,0.35,50000")
        csv_path.write_text("\n".join(rows), encoding="utf-8")

        adapter = LocalCSVAdapter(store=self.store, file_path=csv_path, hourly_mode="expand_96")
        res = adapter.run_pipeline("GD", "2026-12-20", "2026-12-20")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["record_count"], 96)
        df = self.store.query_spot_prices("GD", "2026-12-20", "2026-12-20")
        self.assertEqual(df.loc[0, "timestamp"], "2026-12-20 00:00:00")
        self.assertEqual(df.loc[95, "timestamp"], "2026-12-20 23:45:00")
        self.assertAlmostEqual(float(df.loc[0, "da_price"]), 300.0)
        self.assertAlmostEqual(float(df.loc[0, "rt_price"]), 350.0)
        self.assertAlmostEqual(float(df.loc[0, "price_gap"]), 50.0)

    def test_local_csv_validation_partial_and_failed(self) -> None:
        # 缺 1 点且价格超过山东上限 -> PARTIAL（仍写入 95 条，记录审计说明）
        src = pd.read_csv(SAMPLES / "sd_spot_96.csv")
        partial_df = src.iloc[:-1].copy()
        partial_df.loc[0, "rt_price"] = 2500.0
        partial_path = self.root / "partial.csv"
        partial_df.to_csv(partial_path, index=False)

        partial_res = LocalCSVAdapter(store=self.store, file_path=partial_path).run_pipeline(
            "SD", "2026-12-20", "2026-12-20"
        )
        self.assertEqual(partial_res["status"], "PARTIAL")
        self.assertEqual(partial_res["record_count"], 95)
        self.assertFalse(partial_res["is_valid"])
        self.assertGreaterEqual(len(partial_res["audit_notes"]), 2)

        # 重复主键 -> FAILED（不写入）
        dup_df = pd.concat([src, src.iloc[[0]]], ignore_index=True)
        dup_path = self.root / "dup.csv"
        dup_df.to_csv(dup_path, index=False)
        dup_res = LocalCSVAdapter(store=self.store, file_path=dup_path, source_id="dup_src").run_pipeline(
            "SD", "2026-12-20", "2026-12-20"
        )
        self.assertEqual(dup_res["status"], "FAILED")
        self.assertEqual(dup_res["record_count"], 0)
        self.assertTrue(self.store.query_spot_prices("SD", source_id="dup_src").empty)

    def test_open_meteo_mock_transport_and_interpolation(self) -> None:
        sample_payload = json.loads((SAMPLES / "open_meteo_sd_sample.json").read_text(encoding="utf-8"))
        seen_requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            return httpx.Response(200, json=sample_payload)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            adapter = OpenMeteoAdapter(
                store=self.store,
                http_client=client,
                station_tag="SD_PV_BASE",
                resample_to_15min=True,
            )
            res = adapter.run_pipeline("SD", "2026-12-20", "2026-12-20")

        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["record_count"], 96)
        self.assertEqual(len(seen_requests), 1)
        params = dict(seen_requests[0].url.params)
        self.assertEqual(params["wind_speed_unit"], "ms")
        self.assertEqual(params["timezone"], "Asia/Shanghai")
        self.assertIn("wind_speed_100m", params["hourly"])
        self.assertIn("shortwave_radiation", params["hourly"])

        weather = self.store.query_weather_features("SD", "2026-12-20", "2026-12-20", station_tag="SD_PV_BASE")
        self.assertEqual(len(weather), 96)
        # 校验线性插值精度：08:30 应为 08:00 与 09:00 均值
        t_08 = sample_payload["hourly"]["temperature_2m"][8]
        t_09 = sample_payload["hourly"]["temperature_2m"][9]
        row_0830 = weather.loc[weather["timestamp"] == "2026-12-20 08:30:00"].iloc[0]
        self.assertAlmostEqual(float(row_0830["temperature"]), (t_08 + t_09) / 2.0, places=5)
        self.assertTrue((weather["humidity"].between(0.0, 100.0)).all())
        self.assertTrue((weather["wind_speed_100m"] >= 0.0).all())
        self.assertTrue((weather["shortwave_rad"] >= 0.0).all())

    def test_open_meteo_error_records_failed_ledger(self) -> None:
        def fail_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="service unavailable")

        with httpx.Client(transport=httpx.MockTransport(fail_handler)) as client:
            adapter = OpenMeteoAdapter(store=self.store, http_client=client, station_tag="GD_LOAD_CENTER")
            res = adapter.run_pipeline("GD", "2026-12-20", "2026-12-20")

        self.assertEqual(res["status"], "FAILED")
        self.assertEqual(res["record_count"], 0)
        tasks = self.store.list_tasks(adapter_name="OpenMeteoAdapter", status="FAILED")
        self.assertEqual(len(tasks), 1)

    def test_manual_and_web_scraper_adapters(self) -> None:
        records = [
            {"trade_date": "2026-12-20", "point_id": i, "da_price": 300.0, "rt_price": 320.0}
            for i in range(1, 97)
        ]
        m_res = ManualImportAdapter(store=self.store).run_pipeline(
            "SX", "2026-12-20", "2026-12-20", records=records
        )
        self.assertEqual(m_res["status"], "SUCCESS")
        self.assertEqual(m_res["record_count"], 96)

        html_rows = "".join(
            f"<tr><td>2026-12-20</td><td>{i}</td><td>280</td><td>295</td></tr>"
            for i in range(1, 97)
        )
        html = f"<table><tr><th>trade_date</th><th>point_id</th><th>da_price</th><th>rt_price</th></tr>{html_rows}</table>"
        w_res = WebScraperAdapter(store=self.store, fetcher=lambda p, s, e: html).run_pipeline(
            "GD", "2026-12-20", "2026-12-20"
        )
        self.assertEqual(w_res["status"], "SUCCESS")
        self.assertEqual(w_res["record_count"], 96)

    def test_calendar_and_coal_adapters(self) -> None:
        cal_res = TradingCalendarAdapter(store=self.store).run_pipeline(
            "SD", "2026-10-01", "2026-10-10"
        )
        self.assertEqual(cal_res["status"], "SUCCESS")
        cal = self.store.query_calendar("2026-10-01", "2026-10-10")
        self.assertEqual(len(cal), 10)
        oct1 = cal.loc[cal["trade_date"] == "2026-10-01"].iloc[0]
        self.assertEqual(oct1["day_type"], "holiday")
        self.assertEqual(oct1["holiday_name"], "国庆节")

        coal_res = CoalBenchmarkAdapter(store=self.store).run_pipeline(
            "SD",
            "2026-12-15",
            "2026-12-20",
            records=[
                {"trade_date": "2026-12-18", "price_cny_per_ton": 812.5},
                {"trade_date": "2026-12-19", "price_cny_per_ton": 815.0},
            ],
        )
        self.assertEqual(coal_res["status"], "SUCCESS")
        self.assertEqual(coal_res["record_count"], 2)

    def test_rest_api_adapter_token_auth(self) -> None:
        # 无 Token 时必须 FAILED 且记账
        with patch.dict("os.environ", {}, clear=True):
            adapter_no_token = RestAPIAdapter(store=self.store, base_url="https://api.example.invalid")
            fail_res = adapter_no_token.run_pipeline("GD", "2026-12-20", "2026-12-20")
            self.assertEqual(fail_res["status"], "FAILED")
            self.assertIn("Token", fail_res["audit_notes"][0])

        captured_auth: list[str] = []

        def api_handler(request: httpx.Request) -> httpx.Response:
            captured_auth.append(request.headers.get("Authorization", ""))
            return httpx.Response(200, json={
                "data": [
                    {"dt": "2026-12-20", "idx": i, "rq": 310.0, "ss": 335.0}
                    for i in range(1, 97)
                ]
            })

        with httpx.Client(transport=httpx.MockTransport(api_handler)) as client:
            adapter = RestAPIAdapter(
                store=self.store,
                source_id="cmaipower",
                base_url="https://api.example.invalid",
                endpoint="/v1/spot",
                api_token="secret-demo-token",
                http_client=client,
                field_mapping={"dt": "trade_date", "idx": "point_id", "rq": "da_price", "ss": "rt_price"},
            )
            ok_res = adapter.run_pipeline("GD", "2026-12-20", "2026-12-20")
        self.assertEqual(ok_res["status"], "SUCCESS")
        self.assertEqual(ok_res["record_count"], 96)
        self.assertEqual(captured_auth, ["Bearer secret-demo-token"])


if __name__ == "__main__":
    unittest.main()
