from contextlib import redirect_stdout
from datetime import date, datetime, time
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import Workbook

from powerkit.cli import main
from powerkit.ingest.mapping import parse_date, parse_period
from powerkit.ingest.tabular import inspect_file, validate_table
from powerkit.models import PowerInputError, PowerLimitError
from powerkit.service import PowerService, load_sample_files
from powerkit.settings import Settings


class TabularTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = PowerService(Settings(self.root))
        meta, self.csv, _ = load_sample_files("grid96")
        self.v1 = meta
        self.meta = dict(meta, kind="gridcheck_v2")
        self.path = self.root / "data.csv"
        self.path.write_text(self.csv, encoding="utf-8")
        self.columns = inspect_file(self.path)["suggested_mapping"]
        self.xlsx = self.root / "book.xlsx"

    def test_gbk_tsv_cli(self):
        path = self.root / "中文.tsv"
        path.write_text(self.csv.replace(",", "\t"), encoding="gbk")
        with self.assertRaises(PowerInputError):
            inspect_file(path)
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["inspect-file", "--file", str(path),
                                   "--encoding", "gb18030", "--json"]), 0)
        preview = json.loads(out.getvalue())
        self.assertEqual(len(preview["rows"]), 20)
        self.assertEqual(preview["rows"][1][2], "节点A")
        self.assertEqual(preview["suggested_mapping"], self.columns)
        self.assertNotIn("quantity_unit", preview["suggested_mapping"])
        mapping = self.root / "mapping.json"
        mapping.write_text(json.dumps({"columns": self.columns, "encoding": "gbk"}))
        meta = self.root / "meta.json"
        meta.write_text(json.dumps(self.meta))
        with patch.dict(os.environ, POWER_HOME=str(self.root)), redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["ingest-table", "--file", str(path), "--mapping", str(mapping),
                                   "--meta", str(meta), "--json"]), 0)
        dataset = json.loads(out.getvalue())["datasets"][0]
        series = self.service.run(dataset["dataset_id"], "check")["result"]["series"]
        self.assertEqual(series[0]["total_mwh"], "2400")

    def test_dates_and_times(self):
        for raw in ("2026/01/02", "2026年1月2日", date(2026, 1, 2), datetime(2026, 1, 2, 9)):
            self.assertEqual(parse_date(raw), date(2026, 1, 2))
        for raw in ("2026-01-02+08:00", "2026-01-02T00:00:00Z", 45000, "2026-02-29"):
            with self.assertRaises(ValueError):
                parse_date(raw)
        for raw in ("12:00", "12:00:00", 48, "第48时段", time(12), 0.5):
            self.assertEqual(parse_period(raw), 48)
        self.assertEqual(parse_period(1 / 96), 1)
        self.assertEqual(parse_period("24:00"), 96)
        self.assertEqual(parse_period(0, "start"), 1)
        for raw in ("00:17", "12:00:01", "97", time(12, 0, 1), 0.123):
            with self.assertRaises(ValueError):
                parse_period(raw)

    def test_excel_cached_and_uncalculated_formula_and_error(self):
        book = Workbook()
        ws = book.active
        ws.append(list(self.columns.values()))
        ws.append([datetime(2026, 12, 20), time(0, 15), "节点", "=1+2", "#DIV/0!"])
        ws.append([date(2026, 12, 20), 2 / 96, "节点", "=2+2", 300])
        source = self.root / "source.xlsx"
        book.save(source)
        with ZipFile(source) as original, ZipFile(self.xlsx, "w") as target:
            for name in original.namelist():
                data = original.read(name)
                if name.endswith("sheet1.xml"):
                    root = ElementTree.fromstring(data)
                    root.find(".//{*}c[@r='D3']/{*}v").text = "4"
                    data = ElementTree.tostring(root)
                target.writestr(name, data)
        preview = inspect_file(self.xlsx)
        self.assertEqual(preview["rows"][1][3:], ["[公式未计算]", "[Excel错误 #DIV/0!]"])
        results, _, _ = validate_table(self.xlsx, self.columns, self.meta)
        day = results[0]
        bad = [i for i in day.issues if i.code == "BAD_NUMBER"]
        self.assertEqual([i.source_rows for i in bad], [(2,), (2,)])
        self.assertIsNone(day.observations[0].normalized["energy_mwh"])
        self.assertEqual(day.observations[1].normalized["energy_mwh"], "1")
        self.assertEqual(day.observations[1].slot, 2)

    def test_gridcheck_conventions(self):
        book = Workbook()
        sheet = book.create_sheet("标准化底稿")
        sheet.append(["交易日", "序列", "时段编号", "数值", "换算电量 MWh", "价格（所选单位）"])
        for slot in range(1, 97):
            sheet.append(["2026年1月2日", "节点", slot, 100, 25, 300])
        notes = book.create_sheet("字段口径")
        notes.append(["字段", "原始列名", "原始列序号", "说明"])
        notes.append(["value", "负荷", 4, "单位：MW"])
        notes.append(["price", "电价", 5, "单位：元/MWh"])
        book.save(self.xlsx)
        preview = inspect_file(self.xlsx)
        self.assertEqual(preview["sheets"], ["Sheet", "标准化底稿", "字段口径"])
        mapping = preview["suggested_mapping"]
        self.assertEqual(mapping["quantity"], "换算电量 MWh")
        with self.assertRaisesRegex(PowerInputError, "MWh"):
            validate_table(self.xlsx, mapping, self.meta)
        meta = dict(self.meta, quantity_unit="MWh")
        result = self.service.ingest_table(self.xlsx, mapping, meta)
        data = self.service.run(result["datasets"][0]["dataset_id"], "check")
        series = data["result"]["series"][0]
        self.assertEqual((series["total_mwh"], series["total_amount"]), ("2400", "720000"))
        with self.assertRaises(PowerInputError):
            validate_table(self.xlsx, mapping, dict(meta, price_unit="CNY/kWh"))
        raw, _, _ = validate_table(self.xlsx, dict(mapping, quantity="数值"), self.meta)
        self.assertEqual(raw[0].observations[0].normalized["energy_mwh"], "25")

    def test_per_series_missing_day_and_reuse(self):
        body = self.csv.split("\n", 1)[1]
        self.path.write_text(self.csv.rstrip() + "\n" + body.replace("12-20", "12-22").rstrip()
                             + "\n" + body.replace("节点A", "节点B").replace("12-20", "12-21"))
        result = self.service.ingest_table(self.path, self.columns, self.meta)
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(result["issue_total"], 1)
        issue = result["issues"][0]
        self.assertEqual((issue["code"], issue["delivery_date"], issue["series_id"]),
                         ("MISSING_DAY", "2026-12-21", "节点A"))
        self.assertEqual([x["status"] for x in result["datasets"]], ["valid"] * 3)
        again = self.service.ingest_table(self.path, self.columns, self.meta)
        self.assertTrue(all(x["reused"] for x in again["datasets"]))
        mapping = dict(columns=self.columns, start="2026-12-19", end="2026-12-23")
        result = self.service.ingest_table(self.path, mapping, self.meta)
        self.assertEqual(result["missing_day_count"], 7)

    def test_source_rows_after_mapping(self):
        self.path.write_text("标题\n日,价格,列,量,点\n2026/12/20,1,A,1,第1时段\n"
                             "2026-12-20,1,A,1,00:15:00\n")
        columns = dict(zip(self.columns, ["日", "点", "列", "量", "价格"]))
        mapping = dict(columns=columns, header_row=2)
        result = self.service.ingest_table(self.path, mapping, self.meta)
        self.assertEqual(result["issues"][0]["source_rows"], [3, 4])
        self.assertEqual(result["issues"][0]["code"], "DUPLICATE_SLOT")

    def test_invalid_file_and_mapping(self):
        Workbook().save(self.xlsx)
        for path in (self.xlsx, self.root / "old.xls"):
            with self.assertRaises(PowerInputError):
                inspect_file(path)
        self.xlsx.write_bytes(b"invalid")
        with self.assertRaises(PowerInputError):
            inspect_file(self.xlsx)
        with self.assertRaises(PowerInputError):
            validate_table(self.path, dict(self.columns, quantity="结算价格"), self.meta)
        with self.assertRaises(PowerInputError):
            validate_table(self.path, self.columns, dict(self.meta, price_unit=None))

    def test_limits_and_v1(self):
        self.path.write_text(self.csv + "2026-12-20,1,A,1,1\n" * (10001 - 96))
        with self.assertRaises(PowerLimitError):
            validate_table(self.path, self.columns, self.v1)
        results, _, _ = validate_table(self.path, self.columns, self.meta)
        self.assertEqual(results[0].row_count, 10001)
        with patch("powerkit.ingest.tabular.MAX_TABLE_ROWS", 10000):
            with self.assertRaises(PowerLimitError):
                validate_table(self.path, self.columns, self.meta)
        with self.path.open("wb") as f:
            f.truncate(20 * 1024 * 1024 + 1)
        with self.assertRaises(PowerLimitError):
            inspect_file(self.path)

    def test_reject_bad_date_before_writing(self):
        self.path.write_text(self.csv.rstrip() + "\n46000,1,A,1,1\n")
        with self.assertRaisesRegex(PowerInputError, "98"):
            self.service.ingest_table(self.path, self.columns, self.meta)
        self.assertEqual(self.service.list_datasets()["total"], 0)

    def test_second_day_write_failure_rolls_back_first(self):
        from powerkit.storage import _insert_observations

        body = self.csv.split("\n", 1)[1]
        self.path.write_text(self.csv.rstrip() + "\n" + body.replace("12-20", "12-21"))

        def insert(conn, dataset_id, observations):
            if observations[0].source_row > 96:
                raise RuntimeError("second day")
            _insert_observations(conn, dataset_id, observations)

        with patch("powerkit.storage._insert_observations", side_effect=insert):
            with self.assertRaisesRegex(RuntimeError, "second day"):
                self.service.ingest_table(self.path, self.columns, self.meta)
        self.assertEqual(self.service.list_datasets()["total"], 0)
