import os
import tempfile
import unittest
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from powerkit.cli import main
from powerkit.models import PowerInputError
from powerkit.reports import _append, render_report, write_report
from powerkit.service import PowerService
from powerkit.settings import Settings
from powerkit.web import create_app


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.settings = Settings(home=self.home)
        self.service = PowerService(self.settings)

    def snapshot(self, name="review24"):
        return self.service.demo_sample(name)["run_id"]

    def book(self, name):
        run = self.snapshot(name)
        with (
            patch.object(PowerService, "run", side_effect=AssertionError),
            patch.object(PowerService, "_compute_review", side_effect=AssertionError),
        ):
            _filename, data = render_report(self.service, run, "xlsx")
        return load_workbook(BytesIO(data))

    def test_review_formulas(self):
        for count in (24, 96):
            book = self.book(f"review{count}")
            self.assertEqual(
                book.sheetnames,
                ["口径与来源", "原始数据", "逐时复算", "日报", "数据问题"],
            )
            self.assertEqual(book["数据问题"].max_row, 1)
            self.assertEqual(book["日报"]["B8"].value, 85400)
            ws = book["逐时复算"]
            self.assertEqual(
                [c.value for c in ws[2][7:]],
                [
                    "=B2*C2",
                    "=(D2-B2)*E2",
                    "=(F2-D2)*G2",
                    "=SUM(H2:J2)",
                    "=B2*C2+(F2-B2)*E2",
                    "=K2-L2",
                    3500 if count == 24 else 875,
                    0,
                    "=K2-N2",
                ],
            )
            n = count + 2
            for col in "BDFHIJKLMNOP":
                self.assertEqual(ws[f"{col}{n}"].value, f"=SUM({col}2:{col}{n - 1})")
                self.assertEqual(ws[f"{col}{n}"].number_format, "#,##0.00")
            self.assertEqual(ws[f"B{n + 1}"].value, f'=IF(F{n}=0,"",K{n}/F{n})')
            self.assertEqual(ws[f"B{n + 1}"].number_format, "#,##0.0000")

    def test_compare(self):
        book = self.book("plan24")
        self.assertEqual(
            book.sheetnames,
            ["口径与来源", "计划输入", "情景参数", "逐时对比", "情景汇总"],
        )
        self.assertFalse({"q_actual", "p_rt"} & {c.value for c in book["计划输入"][1]})
        self.assertEqual(book["情景参数"]["D3"].value, -400)
        self.assertEqual(book["情景汇总"]["A4"].value, "worst_by_plan")

    def test_check(self):
        book = self.book("grid96")
        self.assertEqual(
            book.sheetnames, ["口径与来源", "质量统计", "单价金额", "逐行明细"]
        )
        self.assertEqual(book["单价金额"]["A2"].value, "节点A")
        self.assertEqual(book["单价金额"]["D2"].value, 720000)
        self.assertEqual(book["逐行明细"].max_row, 97)
        text = str([list(ws.values) for ws in book])
        self.assertIn("单价金额检查，合约信息不足", text)
        self.assertNotIn("利润", text)
        self.assertNotIn("合约费用", text)

    def test_text_safety(self):
        book = Workbook()
        _append(book.active, ["  =1", "+1", "-2", "@x", "\tX", "\rX", Decimal(-2)])
        buf = BytesIO()
        book.save(buf)
        cells = load_workbook(buf).active[1]
        for cell in cells[:-1]:
            self.assertEqual(cell.data_type, "s")
            self.assertTrue(cell.value.startswith("'"))
        self.assertEqual(cells[-1].value, -2)

    def test_markdown_snapshot(self):
        key = self.snapshot()
        with patch.object(PowerService, "run", side_effect=AssertionError):
            text = render_report(self.service, key, "md")[1].decode()
        for word in [
            key,
            "第 19 时段多用 1 MWh",
            "增加成本 200.00 元",
            "351.4403",
            "未覆盖费用",
            "建议核对",
        ]:
            self.assertIn(word, text)

    def test_http(self):
        key = self.snapshot()
        url = f"/api/v1/runs/{key}/export"
        with TestClient(create_app(self.settings)) as client:
            for fmt in ["xlsx", "md"]:
                response = client.get(url + "?format=" + fmt)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.headers["content-disposition"],
                    f'attachment; filename="review.{fmt}"',
                )
            self.assertEqual(client.get(url + "?format=csv").status_code, 422)
            self.assertEqual(
                client.get(url.replace(key, "missing") + "?format=md").status_code, 404
            )

    def test_cli_overwrite(self):
        path = self.home / "日报.md"
        path.write_bytes(b"old")
        args = [
            "export",
            "--run",
            self.snapshot(),
            "--out",
            str(path),
            "--format",
            "md",
        ]
        with patch.dict(os.environ, POWER_HOME=str(self.home)):
            self.assertEqual(main(args), 2)
            self.assertEqual(path.read_bytes(), b"old")
            self.assertEqual(main(args + ["--overwrite"]), 0)
            self.assertIn("85400.00", path.read_text())

    def test_atomic_failure(self):
        path = self.home / "test.xlsx"
        path.write_bytes(b"old")
        before = set(self.home.iterdir())
        with (
            patch("powerkit.reports.os.replace", side_effect=OSError),
            self.assertRaises(PowerInputError),
        ):
            write_report(path, b"new", True)
        self.assertEqual(path.read_bytes(), b"old")
        self.assertEqual(before, set(self.home.iterdir()))
