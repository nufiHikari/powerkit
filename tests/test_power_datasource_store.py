from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

import pandas as pd

from powerkit.datasource.profiles import (
    PROVINCE_PROFILES,
    WEATHER_STATIONS,
    get_province_profile,
    normalize_news_scope,
    normalize_province,
    resolve_weather_station,
)
from powerkit.datasource.store import (
    CALENDAR_COLUMNS,
    FUEL_COLUMNS,
    NEWS_COLUMNS,
    SPOT_COLUMNS,
    TOU_COLUMNS,
    WEATHER_COLUMNS,
    MarketDataStore,
)
from powerkit.models import PowerStorageVersionError
from powerkit.service import PowerService
from powerkit.settings import Settings


class DatasourceStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-ds-store-")
        self.home = Path(self.temp.name)
        self.db_path = self.home / "market_data.sqlite3"
        self.store = MarketDataStore(db_path=self.db_path)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_lazy_init_and_isolation_from_teaching_db(self) -> None:
        # 构造 Store 不得提前创建目录或数据库文件
        nested_db = self.home / "lazy" / "market_data.sqlite3"
        lazy_store = MarketDataStore(db_path=nested_db)
        self.assertFalse(nested_db.exists())
        self.assertFalse(nested_db.parent.exists())

        # 调用教学 PowerService 不得生成 market_data.sqlite3
        service = PowerService(Settings(home=self.home))
        service.import_sample("review24")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["power.sqlite3"])

        # 初始化数据源库后，教学库 schema 与表集合仍完全不变
        lazy_store.ensure_initialized()
        self.assertTrue(nested_db.exists())
        with closing(sqlite3.connect(self.home / "power.sqlite3")) as teaching_db:
            self.assertEqual(teaching_db.execute("PRAGMA user_version").fetchone()[0], 3)
            tables = {
                row[0]
                for row in teaching_db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertEqual(
                tables,
                {"datasets", "observations", "issues", "runs", "notices", "alerts", "sim_sessions"},
            )

    def test_schema_tables_and_exact_columns(self) -> None:
        self.store.ensure_initialized()
        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            expected_tables = {
                "market_spot_prices",
                "market_tou_tariffs",
                "weather_boundary_features",
                "task_ledger",
                "market_calendar",
                "macro_fuel_benchmarks",
                "market_news",
            }
            self.assertEqual(tables, expected_tables)

            for table, expected_cols in (
                ("market_spot_prices", SPOT_COLUMNS),
                ("market_tou_tariffs", TOU_COLUMNS),
                ("weather_boundary_features", WEATHER_COLUMNS),
                ("market_calendar", CALENDAR_COLUMNS),
                ("macro_fuel_benchmarks", FUEL_COLUMNS),
                ("market_news", NEWS_COLUMNS),
                ("task_ledger", ("task_id", "adapter_name", "target_date", "status", "record_count", "audit_notes", "created_at")),
            ):
                actual_cols = tuple(row[1] for row in conn.execute(f"PRAGMA table_info({table})"))
                self.assertEqual(actual_cols, expected_cols, table)

    def test_v1_to_v2_migration_backup_and_news_crud(self) -> None:
        v1_db = self.home / "v1_market.sqlite3"
        with closing(sqlite3.connect(v1_db)) as conn:
            conn.executescript(
                """
                CREATE TABLE market_spot_prices (
                    province TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    point_id INTEGER,
                    timestamp TEXT NOT NULL,
                    da_price REAL,
                    rt_price REAL,
                    price_gap REAL,
                    total_load REAL,
                    net_load REAL,
                    is_negative INTEGER NOT NULL DEFAULT 0 CHECK (is_negative IN (0, 1)),
                    source_id TEXT NOT NULL,
                    PRIMARY KEY (province, timestamp, source_id)
                );
                INSERT INTO market_spot_prices
                VALUES ('SD', '2026-12-20', 1, '2026-12-20 00:00:00', 220.0, 200.0, -20.0, 50000.0, 42000.0, 0, 'legacy');
                PRAGMA user_version = 1;
                """
            )
        migrated = MarketDataStore(db_path=v1_db)
        migrated.ensure_initialized()

        backups = list(self.home.glob("v1_market.sqlite3.bak-v1-*"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as old_conn:
            self.assertEqual(old_conn.execute("PRAGMA user_version").fetchone()[0], 1)
        with closing(sqlite3.connect(v1_db)) as new_conn:
            self.assertEqual(new_conn.execute("PRAGMA user_version").fetchone()[0], 2)

        spot_df = migrated.query_spot_prices("SD", "2026-12-20", "2026-12-20")
        self.assertEqual(len(spot_df), 1)
        self.assertEqual(spot_df.loc[0, "source_id"], "legacy")

        news_df = pd.DataFrame([
            {
                "news_id": "n1",
                "province": "JS",
                "publish_date": "2026-12-25",
                "published_at": "2026-12-25 10:00:00",
                "category": "spot",
                "title": "江苏电力现货市场转正式运行",
                "url": "https://example.invalid/js-spot",
                "source_id": "unit_src",
                "doc_number": None,
                "summary": "现货转正式运行摘要",
                "content": "正文内容 100%",
                "content_hash": "h1",
                "fetched_at": "2026-12-26T00:00:00+00:00",
            },
            {
                "news_id": "n2",
                "province": "NATIONAL",
                "publish_date": "2026-12-24",
                "published_at": "2026-12-24 09:00:00",
                "category": "policy",
                "title": "国家能源局印发电力市场规则",
                "url": "https://example.invalid/national-policy",
                "source_id": "unit_src",
                "doc_number": "国能发监管〔2026〕1号",
                "summary": "规则摘要",
                "content": "全国规则正文",
                "content_hash": "h2",
                "fetched_at": "2026-12-26T00:00:00+00:00",
            },
        ])
        self.assertEqual(migrated.upsert_news(news_df), 2)
        # 幂等更新
        news_df_update = news_df.iloc[[0]].copy()
        news_df_update["summary"] = "修订后摘要"
        news_df_update["content_hash"] = "h1-rev2"
        self.assertEqual(migrated.upsert_news(news_df_update), 1)
        self.assertEqual(len(migrated.query_news()), 2)

        js_only = migrated.query_news(province="江苏")
        self.assertEqual(js_only["news_id"].tolist(), ["n1"])
        self.assertEqual(js_only.loc[0, "summary"], "修订后摘要")

        js_with_nat = migrated.query_news(province="JS", include_national=True)
        self.assertEqual(js_with_nat["news_id"].tolist(), ["n1", "n2"])

        kw_hit = migrated.query_news(keyword="100%")
        self.assertEqual(kw_hit["news_id"].tolist(), ["n1"])
        self.assertTrue(migrated.query_news(keyword="%").empty or migrated.query_news(keyword="%")["news_id"].tolist() == ["n1"])
        self.assertEqual(normalize_news_scope("全国"), "NATIONAL")
        self.assertEqual(normalize_news_scope("all"), "ALL")
        self.assertEqual(normalize_news_scope("山东"), "SD")

    def test_future_schema_version_rejected(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("PRAGMA user_version = 99")
        with self.assertRaises(PowerStorageVersionError):
            self.store.ensure_initialized()

    def test_idempotent_upsert_and_nan_to_null(self) -> None:
        df1 = pd.DataFrame([{
            "province": "SD",
            "trade_date": "2026-12-20",
            "point_id": 1,
            "timestamp": "2026-12-20 00:00:00",
            "da_price": 200.0,
            "rt_price": float("nan"),
            "price_gap": float("nan"),
            "total_load": 55000.0,
            "net_load": float("nan"),
            "is_negative": 0,
            "source_id": "test_src",
        }])
        self.assertEqual(self.store.upsert_spot_prices(df1), 1)
        queried = self.store.query_spot_prices("山东", "2026-12-20", "2026-12-20")
        self.assertEqual(len(queried), 1)
        self.assertTrue(pd.isna(queried.loc[0, "rt_price"]))
        self.assertTrue(pd.isna(queried.loc[0, "net_load"]))

        df2 = df1.copy()
        df2["rt_price"] = -30.5
        df2["price_gap"] = -230.5
        df2["is_negative"] = 1
        self.assertEqual(self.store.upsert_spot_prices(df2), 1)
        updated = self.store.query_spot_prices("sd", source_id="test_src")
        self.assertEqual(len(updated), 1)
        self.assertAlmostEqual(float(updated.loc[0, "rt_price"]), -30.5)
        self.assertEqual(int(updated.loc[0, "is_negative"]), 1)

    def test_concurrent_task_ledger_and_queries(self) -> None:
        def write_one(idx: int):
            return self.store.record_task(
                task_id=f"task-{idx}",
                adapter_name="LocalCSVAdapter",
                target_date="2026-12-20",
                status="SUCCESS" if idx % 2 == 0 else "PARTIAL",
                record_count=96,
                audit_notes="" if idx % 2 == 0 else "mock warning",
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write_one, range(8)))

        all_tasks = self.store.list_tasks(adapter_name="LocalCSVAdapter")
        self.assertEqual(len(all_tasks), 8)
        partials = self.store.list_tasks(status="PARTIAL", target_date="2026-12-20")
        self.assertEqual(len(partials), 4)

    def test_province_profiles_and_stations(self) -> None:
        self.assertEqual(len(PROVINCE_PROFILES), 31)
        self.assertEqual(normalize_province("广东省"), "GD")
        self.assertEqual(normalize_province("sd"), "SD")
        self.assertEqual(normalize_province("内蒙古自治区"), "MG")
        self.assertEqual(get_province_profile("山东").min_price_mwh, -100.0)
        with self.assertRaises(ValueError):
            normalize_province("不存在的省份")

        station = resolve_weather_station("SD", station_tag="SD_PV_BASE")
        self.assertEqual(station, WEATHER_STATIONS["SD_PV_BASE"])
        custom = resolve_weather_station("GD", latitude=22.54, longitude=114.05, station_tag="SZ_TEST")
        self.assertEqual((custom.province, custom.station_tag), ("GD", "SZ_TEST"))
        with self.assertRaises(ValueError):
            resolve_weather_station("GD", latitude=22.54)


if __name__ == "__main__":
    unittest.main()
