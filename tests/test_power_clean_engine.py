import base64
import io
import unittest

from openpyxl import Workbook, load_workbook

from powerkit.cleaner.service import perform
from powerkit.models import PowerInputError


def data(text, encoding="utf8"):
    return {
        "name": "input.csv",
        "data": base64.b64encode(text.encode(encoding)).decode(),
    }


class CleanEngineTests(unittest.TestCase):
    def test_encodings(self):
        source = data(
            "说明\n编号\t电价\n001\t１，０００\n002\t-10\n合计\t990", "gb18030"
        )
        info = perform("inspect", {"source": source}, None)
        self.assertEqual(info["header"], 2)
        result = perform("export", {"source": source}, None)
        self.assertEqual(result.decode(), "编号,电价\n001,1000\n002,-10\n")

    def test_grouped(self):
        source = data(
            "交易日期,时段,节点,平均负荷,结算价格\n2026-01-01,1,A,10,-30\n2026-01-01,3,A,30,10\n2026-01-01,1,B,90,50"
        )
        result = perform(
            "preview",
            {"source": source, "recipe": {"preset": "gridcheck", "fill": "linear"}},
            None,
        )
        self.assertEqual(result["rows"], 192)
        self.assertEqual(result["pairs"][1][2]["平均负荷"], "20")
        self.assertEqual(result["pairs"][97][2]["平均负荷"], "")
        self.assertEqual(result["pairs"][0][2]["结算价格"], "-30")

    def test_units(self):
        body = {
            "source": data("a,b,c\n10,1000,0.4"),
            "recipe": {"units": {"a": "MW", "b": "kWh", "c": "元/kWh"}},
        }
        self.assertEqual(perform("export", body, None), b"a,b,c\n2.5,1,400\n")

    def test_deleted_rows_cannot_supply_fill_values(self):
        for value, options in [
            ("999", {"outlier": "bounds", "lower": 0, "upper": 100, "action": "drop"}),
            ("", {"fills": {"a": "drop"}}),
        ]:
            for fields in (["a", "b"], ["b", "a"]):
                body = {
                    "source": data(f"id,a,b\nx,1,10\ny,{value},90\nz,2,"),
                    "recipe": {"numeric": fields, "fill": "ffill", **options},
                }
                self.assertEqual(
                    perform("export", body, None), b"id,a,b\nx,1,10\nz,2,10\n"
                )

    def test_long_decimal_conversion(self):
        body = {
            "source": data("a,b\nx,12345678901234567890123456789"),
            "recipe": {"units": {"b": "元/kWh"}},
        }
        self.assertEqual(
            perform("export", body, None), b"a,b\nx,12345678901234567890123456789000\n"
        )

    def test_workbook(self):
        book = Workbook()
        book.create_sheet("数据")
        sheet = book["数据"]
        sheet.append(["name", "value"])
        sheet.append(["a", "=1+1"])
        buf = io.BytesIO()
        book.save(buf)
        source = {
            "name": "a.xlsx",
            "data": base64.b64encode(buf.getvalue()).decode(),
            "sheet": "数据",
        }
        self.assertEqual(
            perform("inspect", {"source": source}, None)["formula_errors"], 1
        )
        out = perform("export", {"source": source, "format": "xlsx"}, None)
        self.assertEqual(
            load_workbook(io.BytesIO(out)).sheetnames, ["清洗结果", "清洗审计报告"]
        )

    def test_invalid(self):
        for source in (
            data("a,a\n1,2"),
            data("a,b\n1,2,3"),
            {"name": "a.xlsx", "data": "bad"},
        ):
            with self.assertRaises(PowerInputError):
                perform("inspect", {"source": source}, None)
