"""业务对账、金额精度、客户风险和文件输入输出的端到端回归。"""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from powerkit.cli import main
from powerkit.models import PowerInputError
from powerkit.service import PowerService
from powerkit.settings import Settings
from powerkit.settle import (
    CustomRulePack,
    export_portfolio_markdown,
    export_portfolio_xlsx,
    export_reconciliation_markdown,
    export_reconciliation_xlsx,
    load_statement_records,
    portfolio_to_items,
    reconcile_items,
    reconcile_run_with_statement,
    run_snapshot_to_items,
    settle_retail_portfolio,
    validate_rule_pack,
)
from powerkit.web import create_app


def account(code="001", **kw):
    return {
        "account_id": code,
        "actual_mwh": [2, 0],
        "declared_mwh": [1, 1],
        "contract": {"type": "fixed_price", "price_cny_mwh": 250},
        **kw,
    }


def cli(*args, expected=0):
    with redirect_stdout(StringIO()) as out:
        result = main([*map(str, args), "--json"])
    data = out.getvalue().splitlines()
    if result != expected or len(data) != 1:
        raise AssertionError((result, data[:1]))
    return json.loads(data[0])


class ReconciliationTests(unittest.TestCase):
    def test_empty_both_does_not_pass_and_missing_one_side_is_diagnosed(self):
        with self.assertRaises(PowerInputError):
            reconcile_items([], [])
        for expected, statement in (([{"code": 0, "amount": 0}], []), ([], [{"code": 0, "amount": 0}])):
            self.assertFalse(reconcile_items(expected, statement)["summary"]["passed"])

    def test_input_failures_are_never_assertions(self):
        row = {"item_code": "A", "amount": 100}
        for options in (
            {"qty_tol": None},
            {"price_tol": False},
            {"amount_tol": ""},
            {"top_n": "5"},
            {"top_n": -1},
            {"total_tol": -1},
            {"product_tol": "-0.001"},
            {"require_details": "true"},
        ):
            with self.subTest(options=options), self.assertRaises(PowerInputError):
                reconcile_items([row], [row], **options)
        for bad in (
            {"amount": "1,00"},
            {"qty": True},
            {"price": "NaN"},
            {"amount": "1e1000000"},
            {"item_code": []},
            {"slot": -1},
            {"amount_cny": 200},
        ):
            with self.subTest(bad=bad), self.assertRaises(PowerInputError):
                reconcile_items([row], [{**row, **bad}])

    def test_optional_product_check_finds_shared_errors_and_ignores_derived_amounts(self):
        row = {"code": "sale", "account_id": "A", "qty": 2, "price": 300, "amount": 650}
        self.assertTrue(reconcile_items([row], [row], require_details=True)["summary"]["passed"])
        report = reconcile_items([row], [row], product_tol="0.01", require_details=True)
        s, item = report["summary"], report["items"][0]
        self.assertFalse(s["passed"])
        self.assertEqual(
            (s["net_diff_raw"], s["product_checked_lines"], s["product_mismatch_items"]), ("0", 2, 1)
        )
        self.assertEqual(item["diagnosis"], "product_mismatch")
        self.assertEqual(
            (item["expected_product_diff_cny"], item["statement_product_diff_cny"]), ("50", "50")
        )
        self.assertFalse(report["by_account"][0]["passed"])
        self.assertIn("系统金额减量价乘积为 50 元", export_reconciliation_markdown(report))
        derived = {**row, "amount": None}
        valid = reconcile_items([derived], [{**row, "amount": "600.01"}], product_tol="0.01")
        self.assertTrue(valid["summary"]["passed"])
        self.assertEqual(valid["summary"]["product_checked_lines"], 1)
        self.assertIsNone(valid["items"][0]["expected_product_diff_cny"])
        self.assertIn("系统金额由量价计算", valid["items"][0]["hint"])

    def test_product_check_preserves_cross_table_and_missing_item_diagnostics(self):
        line = {"code": "a", "quantity_kwh": "-2000", "price_cny_kwh": "0.30", "amount": "-599.994"}
        other = {**line, "code": "b"}
        r = reconcile_items([{**line, "amount": "599.994"}], [line, other], product_tol="0.005")
        self.assertEqual([d["diagnosis"] for d in r["items"]], ["sign_flip", "extra_statement_item"])
        self.assertEqual([d["statement_product_diff_cny"] for d in r["items"]], ["0.006", "0.006"])
        self.assertEqual(r["summary"]["product_mismatch_items"], 2)
        self.assertEqual(r["summary"]["product_checked_lines"], 3)
        self.assertEqual(r["summary"]["missing_in_expected"], 1)

    def test_decimal_effects_rounding_and_order_of_failures(self):
        expected = [
            {"code": "mixed", "qty": 1, "price": "100.005"},
            {"code": "fine", "amount": 1},
            {"code": "zero", "qty": 5, "amount": 10},
        ]
        actual = [
            {"code": "mixed", "qty": 2, "price": 120, "amount": 241},
            {"code": "fine", "amount": "1.009"},
            {"code": "zero", "qty": 4, "amount": 10},
        ]
        r = reconcile_items(expected, actual, top_n=2)
        self.assertEqual([d["item_code"] for d in r["top_diffs"]], ["mixed", "zero"])
        mixed = r["top_diffs"][0]
        self.assertEqual(mixed["expected_amount"], "100.01")
        self.assertEqual(mixed["diagnosis"], "mixed_qty_price")
        self.assertEqual(mixed["residual_cny"], "1")
        self.assertEqual(
            sum(Decimal(mixed[k]) for k in ("qty_effect_cny", "price_effect_cny", "residual_cny")),
            Decimal(mixed["amount_diff_raw"]),
        )
        self.assertEqual(r["top_diffs"][1]["diagnosis"], "qty_driven")

    def test_net_tolerance_and_partial_checks_do_not_hide_discrepancies(self):
        ex = [{"code": "x", "amount": "1.00"}, {"code": "y", "amount": "12"}]
        act = [{"code": "x", "amount": "1.006"}, {"code": "y", "amount": "12.006"}]
        report = reconcile_items(ex, act, total_tol="0.01")
        self.assertEqual(report["summary"]["within_tolerance"], 2)
        self.assertEqual(report["summary"]["net_diff_raw"], "0.012")
        self.assertFalse(report["summary"]["passed"])
        self.assertFalse(report["summary"]["total_within_tolerance"])
        self.assertIn("整单净差额", export_reconciliation_markdown(report))
        self.assertEqual(reconcile_items(ex, ex)["summary"]["partial_checks"], 2)
        self.assertFalse(reconcile_items(ex, ex, require_details=True)["summary"]["passed"])
        balanced = reconcile_items(ex, [{"code": "x", "amount": "2"}, {"code": "y", "amount": "11"}])
        self.assertEqual(balanced["summary"]["net_diff_cny"], "0.00")
        self.assertEqual(balanced["summary"]["abs_diff_total_cny"], "2.00")
        self.assertFalse(balanced["summary"]["passed"])

    def test_account_date_slot_match_units_and_duplicate_rows(self):
        ex = [
            {"account_id": a, "slot": i, "trade_date": d, "code": "fee", "qty": 1, "price": 320}
            for a in ("001", "002")
            for d in ("2026-02-01", "2026-02-02")
            for i in (1, 2)
        ]
        act = [
            {
                "户号": line["account_id"],
                "时段": line["slot"],
                "交易日": line["trade_date"],
                "科目编码": "fee",
                "电量（kWh）": "1,000",
                "单价(元/kWh)": "0.32",
            }
            for line in reversed(ex)
        ]
        report = reconcile_items(ex, act, require_details=True)
        self.assertTrue(report["summary"]["passed"])
        self.assertEqual(report["items"][0]["statement_row"], 8)
        with self.assertRaisesRegex(PowerInputError, "第 1 和 9 行"):
            reconcile_items(ex, act + act[:1])
        with self.assertRaises(PowerInputError):
            reconcile_items(ex, [{**act[0], "qty": 1}])

    def test_review_snapshot_per_slot_and_total_match(self):
        with tempfile.TemporaryDirectory() as home:
            service = PowerService(Settings(Path(home)))
            for slots in (24, 96):
                snapshot = service.demo_sample(f"review{slots}")
                items = run_snapshot_to_items(snapshot, by_slot=True)
                self.assertEqual(len(items), slots * 3)
                for item in items:
                    item["trade_date"] = snapshot["delivery_date"]
                report = reconcile_run_with_statement(
                    snapshot, items[::-1], by_slot=True, require_details=True
                )
                self.assertTrue(report["summary"]["passed"])
                self.assertEqual(
                    report["summary"]["expected_total_cny"],
                    snapshot["result"]["summary"]["display"]["total_cost"],
                )
                self.assertIn("未核验", report["notice"])
                items[4]["amount_cny"] = "-13004"
                rep = reconcile_run_with_statement(snapshot, items, by_slot=True)
                self.assertFalse(rep["summary"]["passed"])
                self.assertEqual(rep["top_diffs"][0]["slot"], 2)
                self.assertEqual(rep["top_diffs"][0]["item_code"], "da_adjust_energy")


class PortfolioTests(unittest.TestCase):
    def test_zero_and_missing_declarations_are_distinct(self):
        r = settle_retail_portfolio(
            [200, 300],
            [
                account("undeclared", declared_mwh=None),
                account("zero", declared_mwh=[0, 0]),
            ],
        )
        self.assertEqual(r["summary"]["missing_declaration_accounts"], 1)
        self.assertEqual(r["summary"]["high_deviation_accounts"], 1)
        self.assertIsNone(r["accounts"][1]["deviation_ratio"])
        self.assertEqual(r["accounts"][0]["risk_flags"], ["missing_declaration"])
        self.assertEqual(r["accounts"][1]["risk_flags"], ["high_deviation"])

    def test_slot_penalties_do_not_cancel(self):
        pack = {"pack_id": "test1", "market": "SD", "deviation_penalty_cny_mwh": 50}
        aggregate = settle_retail_portfolio([200, 300], [account()], rule_pack=pack)
        pack["deviation_basis"] = "slot"
        slot = settle_retail_portfolio([200, 300], [account()], rule_pack=pack)
        self.assertEqual(aggregate["summary"]["gross_margin_cny"], "100.00")
        self.assertEqual(slot["accounts"][0]["excess_deviation_mwh"], "1.9")
        self.assertEqual(slot["summary"]["deviation_penalty_cny"], "95.00")
        self.assertEqual(slot["summary"]["gross_margin_cny"], "5.00")
        self.assertEqual(slot["summary"]["high_deviation_accounts"], 1)
        self.assertEqual(slot["accounts"][0]["worst_deviation_slot"], 1)
        self.assertEqual(portfolio_to_items(slot)[0]["amount_cny"], "500.00")

    def test_invalid_contracts_and_custom_pack_including_python_instances(self):
        for bad in (
            {"line_loss_rate": 1},
            {"status": "verified"},
            {"deviation_basis": "month"},
            {"gov_funds_cny_mwh": -1},
            {"deviation_band_ratio": "0.2%"},
        ):
            with self.subTest(bad=bad), self.assertRaises(PowerInputError):
                CustomRulePack("p", "SD", "1", **bad)
        with self.assertRaises(PowerInputError):
            validate_rule_pack({"pack_id": "p", "market": "SD", "deviaton_band_ratio": 0.2})
        pack = validate_rule_pack({"pack_id": "p", "market": "SD", "line_loss_rate": "0.03"})
        self.assertEqual(validate_rule_pack(pack.to_dict()), pack)
        for bad in (
            {"actual_mwh": [0, -1]},
            {"declared_mwh": [-1, 0]},
            {"account_id": True},
            {"contract": {"type": "spot_passthrough", "fee": 40}},
        ):
            with self.subTest(bad=bad), self.assertRaises(PowerInputError):
                settle_retail_portfolio([0, -50], [account(**bad)])
        for bad in ({"slot_periods": "AB"}, {"high_deviation_alert_ratio": -1}):
            with self.assertRaises(PowerInputError):
                settle_retail_portfolio([0, 10], [account()], **bad)

    def test_round_per_account_vs_after_sum(self):
        clients = [
            account(code, actual_mwh=[1, 0], contract={"type": "fixed_price", "price_cny_mwh": "2.005"})
            for code in ("001", "002")
        ]
        s = settle_retail_portfolio([0, 0], clients)["summary"]
        self.assertEqual(s["total_revenue_cny"], "4.01")
        self.assertEqual(s["billed_total_cny"], "4.02")
        self.assertEqual(s["billing_rounding_diff_cny"], "0.01")


class SettlementIOTests(unittest.TestCase):
    def test_source_numbers_sheet_header_and_uncalculated_formulas(self):
        with tempfile.TemporaryDirectory() as home:
            xlsx = Path(home) / "外部账单.xlsx"
            book = Workbook()
            sheet = book.create_sheet("账单")
            sheet.append(["打印标题"])
            sheet.append(["科目编码", "金额（元）"])
            sheet.append([None, None])
            sheet.append(["cost", 110])
            book.save(xlsx)
            records = load_statement_records(xlsx, sheet="账单", header=2)
            report = reconcile_items([{"code": "cost", "amount": 100}], records)
            self.assertEqual(report["items"][0]["statement_row"], 4)
            sheet["B4"] = "=100+10"
            book.save(xlsx)
            with self.assertRaisesRegex(PowerInputError, "未计算"):
                load_statement_records(xlsx, sheet="账单", header=2)
            xlsx.write_bytes(b"invalid")
            with self.assertRaises(PowerInputError):
                load_statement_records(xlsx)

    def test_duplicate_and_shifted_columns_and_json_precision(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "rows.csv"
            for data in ("code,amount,amount\nx,1,1", "code,amount\nx,1,000", 'code,amount\n"a,2'):
                path.write_text(data)
                with self.assertRaises(PowerInputError):
                    load_statement_records(path)
            js = path.with_suffix(".json")
            js.write_text('[{"code":"x","amount":1.000000000000000001}]')
            one = load_statement_records(js)
            r = reconcile_items([{"code": "x", "amount": 1}], one, amount_tol=0)
            self.assertFalse(r["summary"]["passed"])
            self.assertEqual(r["items"][0]["amount_diff_raw"], "0.000000000000000001")
            js.write_text('[{"code":"x","amount":1,"amount":2}]')
            with self.assertRaises(PowerInputError):
                load_statement_records(js)

    def test_excel_numeric_types_literal_text_and_markdown_escaping(self):
        name = "=SUM(1,2)|<tag>\n![x](somewhere)"
        record = {"code": "=2+2", "name": name, "amount": 100}
        report = reconcile_items([record], [record])
        portfolio = settle_retail_portfolio([250, 300], [account(name=name)])
        for text in (export_reconciliation_markdown(report), export_portfolio_markdown(portfolio)):
            self.assertNotIn("<tag>", text)
            self.assertNotIn("![x]", text)
            self.assertIn("&#124;", text)
        for blob, tab, col in (
            (export_reconciliation_xlsx(report), "逐项明细", "H2"),
            (export_portfolio_xlsx(portfolio), "客户明细", "O2"),
        ):
            book = load_workbook(BytesIO(blob))
            self.assertIsNotNone(book[tab].auto_filter.ref)
            self.assertIsNotNone(book[tab].freeze_panes)
            self.assertEqual(book[tab][col].data_type, "n")
            for sheet in book:
                for row in sheet:
                    self.assertFalse(any(cell.data_type == "f" for cell in row))
            book.close()

    def test_cli_portfolio_to_bill_output_protection_and_service(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            source = root / "portfolio.json"
            source.write_text(json.dumps({"accounts": [account()], "wholesale_prices": [300, 200]}))
            statement = root / "bill.csv"
            statement.write_text("户号,科目编码,金额（元）\n001,retail_bill,500.00\n")
            dest = root / "result.xlsx"
            cmd = ["settle-reconcile", "--portfolio", source, "--statement", statement, "--out", dest]
            report = cli(*cmd)
            self.assertTrue(report["summary"]["passed"])
            self.assertEqual(report["rule_pack"]["status"], "custom_unverified")
            dest.write_bytes(b"keep")
            cli(*cmd, expected=2)
            self.assertEqual(dest.read_bytes(), b"keep")
            cli(*cmd, "--overwrite")
            self.assertEqual(dest.read_bytes()[:2], b"PK")
            with patch.dict("os.environ", POWER_HOME=home):
                run = PowerService(Settings(root)).demo_sample("review24")
                js = root / "bill.json"
                js.write_text(json.dumps(run_snapshot_to_items(run, by_slot=True)))
                result = cli("settle-reconcile", "--statement", js, "--run", run["run_id"], "--by-slot")
                self.assertEqual(result["summary"]["matched"], 72)

    def test_endpoints_invalid_sources_and_export(self):
        with (
            tempfile.TemporaryDirectory() as home,
            TestClient(create_app(Settings(Path(home)))) as client,
        ):
            url = "/api/v1/settle/reconcile"
            data = {
                "expected_items": [{"code": "x", "amount": "1"}],
                "statement_items": [{"code": "x", "amount": "1"}],
            }
            for changes in (
                {"run_id": "ambiguous"},
                {"require_details": []},
                {"price_tol": None},
                {"top_n": 1.3},
                {"by_slot": True},
            ):
                self.assertEqual(client.post(url, json={**data, **changes}).status_code, 422)
            raw = json.dumps({**data, "amount_tol": 0}).replace('"1"', "1.000000000000000001", 1)
            resp = client.post(url, content=raw)
            self.assertEqual(resp.json()["summary"]["net_diff_raw"], "-0.000000000000000001")
            resp = client.post(url + "/export", json=data)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.content[:2], b"PK")
            self.assertEqual(resp.headers["cache-control"], "no-store")
            resp = client.post(url + "/export", json={**data, "format": "md"})
            self.assertIn("未核", resp.text)
            self.assertEqual(
                client.post(
                    url + "/export", json=data, headers={"Origin": "https://different.invalid"}
                ).status_code,
                403,
            )
