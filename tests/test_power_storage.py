from __future__ import annotations

import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from powerkit.models import PowerNotFoundError, PowerStorageVersionError
from powerkit.service import PowerService
from powerkit.settings import Settings
from powerkit.storage import PowerStorage

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples"


def load_sample(name: str) -> tuple[dict, str]:
    base = SAMPLES / name
    meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
    data = (base / "data.csv").read_text(encoding="utf-8")
    return meta, data


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-storage-")
        self.home = Path(self.temp.name) / "home"
        self.settings = Settings(home=self.home)
        self.service = PowerService(self.settings)

    def test_dataset_index(self):
        first = self.service.import_sample("review24")
        second = self.service.import_sample("broken96")
        for item in (first, second):
            item.pop("reused")
        query = self.service.list_datasets
        self.assertEqual(query()["items"], [second, first])
        self.assertEqual(second["error_count"], 2)
        self.assertEqual(query(offset=1, limit=1), {"items": [first], "total": 2})
        filters = {k: first[k] for k in ("market", "delivery_date", "portfolio_id", "kind", "status")}
        self.assertEqual(query(**filters)["items"], [first])
        self.assertNotIn("source_url", first)
        self.assertNotIn("rows", first)
        rows = self.service.storage.list_datasets()
        with mock.patch.object(self.service.storage, "list_datasets", return_value=rows * 260):
            page = query(limit=999)
            self.assertEqual((len(page["items"]), page["total"]), (500, 520))

    def test_invalid_dataset_filters(self):
        from powerkit.models import PowerInputError

        for key, value in [("market", []), ("kind", "review"), ("status", "ok"),
                           ("delivery_date", "20260229"), ("delivery_date", "2026-02-29"),
                           ("portfolio_id", " "), ("limit", False), ("offset", -1)]:
            with self.assertRaises(PowerInputError) as error:
                self.service.list_datasets(**{key: value})
            self.assertEqual(error.exception.code, "INVALID_PARAMS")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _query_one(self, sql: str, params: tuple = ()):
        conn = sqlite3.connect(self.home / "power.sqlite3")
        try:
            return conn.execute(sql, params).fetchone()
        finally:
            conn.close()

    def test_schema_version_tables_and_isolated_files(self) -> None:
        summary = self.service.import_sample("review24")
        self.assertEqual(summary["status"], "valid")
        conn = sqlite3.connect(self.home / "power.sqlite3")
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertEqual(
                tables,
                {"datasets", "observations", "issues", "runs", "notices", "alerts", "sim_sessions"},
            )
            self.assertEqual(conn.execute("SELECT count(*) FROM datasets").fetchone()[0], 1)
            self.assertEqual(
                conn.execute("SELECT count(*) FROM observations").fetchone()[0], 24
            )
            self.assertEqual(conn.execute("SELECT count(*) FROM issues").fetchone()[0], 0)
            meta_json = conn.execute("SELECT meta_json FROM datasets").fetchone()[0]
            self.assertEqual(json.loads(meta_json)["kind"], "review_v1")
        finally:
            conn.close()
        files = sorted(path.name for path in self.home.iterdir())
        self.assertEqual(files, ["power.sqlite3"])

    def test_duplicate_import_returns_existing_batch(self) -> None:
        first = self.service.import_sample("review24")
        second = self.service.import_sample("review24")
        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.assertEqual(first["dataset_id"], second["dataset_id"])
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        meta, data = load_sample("review24")
        third = self.service.import_dataset(meta, data)
        self.assertTrue(third["reused"])
        self.assertEqual(third["dataset_id"], first["dataset_id"])
        self.assertEqual(
            self._query_one("SELECT count(*) FROM datasets")[0], 1
        )

        changed_market = copy.deepcopy(meta)
        changed_market["market"] = "GD"
        fourth = self.service.import_dataset(changed_market, data)
        self.assertFalse(fourth["reused"])
        self.assertNotEqual(fourth["dataset_id"], first["dataset_id"])
        changed_time = copy.deepcopy(meta)
        changed_time["available_at"] = "2026-12-21T10:00:00+08:00"
        fifth = self.service.import_dataset(changed_time, data)
        self.assertFalse(fifth["reused"])
        self.assertNotEqual(fifth["dataset_id"], first["dataset_id"])
        self.assertEqual(self._query_one("SELECT count(*) FROM datasets")[0], 3)

    def test_concurrent_import_creates_single_dataset(self) -> None:
        PowerStorage(self.home).ensure_initialized()
        meta, data = load_sample("review24")
        barrier = threading.Barrier(4)
        results: list[dict] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker() -> None:
            try:
                service = PowerService(self.settings)
                barrier.wait(timeout=10)
                result = service.import_dataset(meta, data)
                with lock:
                    results.append(result)
            except BaseException as exc:  # pragma: no cover - 并发失败时记录
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4)
        self.assertEqual(len({item["dataset_id"] for item in results}), 1)
        self.assertEqual(sum(1 for item in results if not item["reused"]), 1)
        self.assertEqual(self._query_one("SELECT count(*) FROM datasets")[0], 1)
        self.assertEqual(
            self._query_one("SELECT count(*) FROM observations")[0], 24
        )

    def test_failed_write_rolls_back_whole_batch(self) -> None:
        meta, data = load_sample("review24")
        with mock.patch(
            "powerkit.storage._insert_issues", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(RuntimeError):
                self.service.import_dataset(meta, data)
        self.assertEqual(self._query_one("SELECT count(*) FROM datasets")[0], 0)
        self.assertEqual(
            self._query_one("SELECT count(*) FROM observations")[0], 0
        )
        self.assertEqual(self._query_one("SELECT count(*) FROM issues")[0], 0)
        recovered = self.service.import_dataset(meta, data)
        self.assertFalse(recovered["reused"])
        self.assertEqual(self._query_one("SELECT count(*) FROM datasets")[0], 1)
        self.assertEqual(
            self._query_one("SELECT count(*) FROM observations")[0], 24
        )

        with mock.patch(
            "powerkit.storage._insert_observations", side_effect=RuntimeError("boom2")
        ):
            other = copy.deepcopy(meta)
            other["market"] = "ZJ"
            with self.assertRaises(RuntimeError):
                self.service.import_dataset(other, data)
        self.assertEqual(self._query_one("SELECT count(*) FROM datasets")[0], 1)
        self.assertEqual(
            self._query_one("SELECT count(*) FROM observations")[0], 24
        )

    def test_higher_unknown_schema_version_refuses_write(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.home / "power.sqlite3")
        conn.execute("PRAGMA user_version = 99")
        conn.close()
        with self.assertRaises(PowerStorageVersionError) as ctx:
            self.service.import_sample("review24")
        self.assertEqual(ctx.exception.code, "STORAGE_VERSION_UNSUPPORTED")
        conn = sqlite3.connect(self.home / "power.sqlite3")
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 99)
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertNotIn("datasets", tables)
        finally:
            conn.close()

    def test_old_version_database_backed_up_before_migration(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        db_path = self.home / "power.sqlite3"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE legacy(value INTEGER)")
        conn.execute("INSERT INTO legacy(value) VALUES (7)")
        conn.commit()
        conn.close()

        PowerStorage(self.home).ensure_initialized()
        backups = list(self.home.glob("power.sqlite3.bak-v0-*"))
        self.assertEqual(len(backups), 1)
        backup = sqlite3.connect(backups[0])
        try:
            self.assertEqual(
                backup.execute("SELECT value FROM legacy").fetchone()[0], 7
            )
        finally:
            backup.close()
        conn = sqlite3.connect(db_path)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertTrue({"datasets", "sim_sessions", "legacy"}.issubset(tables))
        finally:
            conn.close()

    def test_run_dedupes_and_stored_snapshot_is_not_recomputed(self) -> None:
        summary = self.service.import_sample("grid96")
        first = self.service.run(summary["dataset_id"], "check", {})
        second = self.service.run(summary["dataset_id"], "check", {})
        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["result"], second["result"])
        self.assertEqual(self._query_one("SELECT count(*) FROM runs")[0], 1)
        row = self._query_one(
            "SELECT params_json, result_json FROM runs WHERE id = ?",
            (first["run_id"],),
        )
        self.assertEqual(json.loads(row[0]), {})
        stored = json.loads(row[1])
        self.assertNotIn("reused", stored)
        self.assertEqual(stored["run_id"], first["run_id"])
        self.assertEqual(stored["result"], first["result"])

        # 直接改动观测行后，已固化运行仍返回原快照；再次同参运行也复用旧快照。
        conn = sqlite3.connect(self.home / "power.sqlite3")
        try:
            conn.execute(
                "UPDATE observations SET normalized_json = ? WHERE source_row = 2",
                (
                    json.dumps(
                        {
                            "node": "节点A",
                            "slot": 1,
                            "energy_mwh": "0",
                            "avg_load_mw": "0",
                            "price": "300",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        reread = self.service.get_run(first["run_id"])
        self.assertEqual(reread["result"]["series"][0]["total_amount"], "720000")
        again = self.service.run(summary["dataset_id"], "check", {})
        self.assertEqual(again["run_id"], first["run_id"])
        self.assertTrue(again["reused"])
        self.assertEqual(again["result"]["series"][0]["total_amount"], "720000")

        other_meta = copy.deepcopy(
            json.loads((SAMPLES / "grid96" / "meta.json").read_text(encoding="utf-8"))
        )
        other_meta["available_at"] = "2026-12-21T10:00:00+08:00"
        other_data = (SAMPLES / "grid96" / "data.csv").read_text(encoding="utf-8")
        other_summary = self.service.import_dataset(other_meta, other_data)
        other_run = self.service.run(other_summary["dataset_id"], "check", {})
        self.assertNotEqual(other_run["run_id"], first["run_id"])
        self.assertEqual(other_run["result"]["series"][0]["total_amount"], "720000")

    def test_list_runs_and_missing_ids(self) -> None:
        summary = self.service.import_sample("grid96")
        run = self.service.run(summary["dataset_id"], "check", {})
        listed = self.service.list_runs(summary["dataset_id"])
        self.assertEqual(listed["total"], 1)
        item = listed["items"][0]
        self.assertEqual(item["run_id"], run["run_id"])
        self.assertEqual(item["operation"], "check")
        self.assertEqual(item["params"], {})
        self.assertEqual(item["model_id"], "energy_check_v1")

        with self.assertRaises(PowerNotFoundError) as ctx:
            self.service.get_run("run_missing")
        self.assertEqual(ctx.exception.status_code, 404)
        for call in (
            lambda: self.service.get_dataset("ds_missing"),
            lambda: self.service.list_issues("ds_missing"),
            lambda: self.service.list_rows("ds_missing"),
            lambda: self.service.list_runs("ds_missing"),
            lambda: self.service.run("ds_missing", "check", {}),
        ):
            with self.assertRaises(PowerNotFoundError) as ctx:
                call()
            self.assertEqual(ctx.exception.status_code, 404)
            self.assertEqual(ctx.exception.code, "NOT_FOUND")

    def test_invalid_batch_observations_and_issues_saved_entirely(self) -> None:
        summary = self.service.import_sample("broken96")
        self.assertEqual(summary["status"], "invalid")
        self.assertEqual(summary["error_count"], 2)
        self.assertEqual(self._query_one("SELECT count(*) FROM datasets")[0], 1)
        self.assertEqual(
            self._query_one("SELECT count(*) FROM observations")[0], 96
        )
        self.assertEqual(self._query_one("SELECT count(*) FROM issues")[0], 2)
        dataset = self.service.get_dataset(summary["dataset_id"])
        self.assertEqual(dataset["allowed_operations"], [])
        self.assertEqual(dataset["error_count"], 2)
        self.assertEqual(dataset["series"], ["DEMO_POINT"])


if __name__ == "__main__":
    unittest.main()
