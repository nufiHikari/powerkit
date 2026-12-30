"""power-settle 单元测试：规则包校验、结算对账归因、多户零售组合、CLI 与 HTTP API。"""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from powerkit.cli import main as cli_main
from powerkit.models import PowerInputError
from powerkit.service import PowerService
from powerkit.settings import Settings
from powerkit.settle import (
    export_portfolio_markdown,
    export_portfolio_xlsx,
    export_reconciliation_markdown,
    export_reconciliation_xlsx,
    reconcile_items,
    reconcile_run_with_statement,
    settle_retail_portfolio,
    validate_rule_pack,
)
from powerkit.web import create_app


class PowerSettleReconcileTests(unittest.TestCase):
    def test_diagnoses_sign_flip_scale_error_qty_price_and_missing(self):
        expected = [
            {
                "item_code": "ok",
                "item_name": "完全一致",
                "quantity_mwh": "10",
                "price_cny_mwh": "300",
                "amount_cny": "3000",
            },
            {
                "item_code": "tol",
                "item_name": "舍入容差",
                "quantity_mwh": "10",
                "price_cny_mwh": "300",
                "amount_cny": "3000",
            },
            {
                "item_code": "flip",
                "item_name": "正负反转",
                "quantity_mwh": "5",
                "price_cny_mwh": "200",
                "amount_cny": "1000",
            },
            {
                "item_code": "scale",
                "item_name": "单位错配",
                "quantity_mwh": "2",
                "price_cny_mwh": "500",
                "amount_cny": "1000",
            },
            {
                "item_code": "q_bad",
                "item_name": "电量差",
                "quantity_mwh": "10",
                "price_cny_mwh": "300",
                "amount_cny": "3000",
            },
            {
                "item_code": "p_bad",
                "item_name": "单价差",
                "quantity_mwh": "10",
                "price_cny_mwh": "300",
                "amount_cny": "3000",
            },
            {
                "item_code": "miss_stmt",
                "item_name": "账单缺项",
                "quantity_mwh": "1",
                "price_cny_mwh": "100",
                "amount_cny": "100",
            },
        ]
        statement = [
            {"item_code": "ok", "quantity_mwh": "10", "price_cny_mwh": "300", "amount_cny": "3000"},
            {"item_code": "tol", "quantity_mwh": "10", "price_cny_mwh": "300", "amount_cny": "3000.01"},
            {"item_code": "flip", "quantity_mwh": "5", "price_cny_mwh": "200", "amount_cny": "-1000"},
            {"item_code": "scale", "quantity_mwh": "2", "price_cny_mwh": "0.5", "amount_cny": "1"},
            {"item_code": "q_bad", "quantity_mwh": "12", "price_cny_mwh": "300", "amount_cny": "3600"},
            {"item_code": "p_bad", "quantity_mwh": "10", "price_cny_mwh": "310", "amount_cny": "3100"},
            {"item_code": "extra_stmt", "item_name": "辅助服务分摊", "amount_cny": "250"},
        ]
        rep = reconcile_items(expected, statement)
        by_code = {i["item_code"]: i for i in rep["items"]}
        self.assertFalse(rep["summary"]["passed"])
        self.assertEqual(by_code["ok"]["status"], "matched")
        self.assertEqual(by_code["tol"]["status"], "within_tolerance")
        self.assertEqual(by_code["flip"]["diagnosis"], "sign_flip")
        self.assertEqual(by_code["scale"]["diagnosis"], "scale_1000x")
        self.assertEqual(by_code["q_bad"]["diagnosis"], "qty_driven")
        self.assertEqual(by_code["p_bad"]["diagnosis"], "price_driven")
        self.assertEqual(by_code["miss_stmt"]["status"], "missing_in_statement")
        self.assertEqual(by_code["extra_stmt"]["status"], "missing_in_expected")

        xlsx_bytes = export_reconciliation_xlsx(rep)
        wb = load_workbook(BytesIO(xlsx_bytes))
        self.assertEqual(wb.sheetnames, ["对账汇总", "逐项明细"])
        wb.close()
        md = export_reconciliation_markdown(rep)
        self.assertIn("结算单对账审计报告", md)

    def test_reconcile_review_run_snapshot(self):
        with tempfile.TemporaryDirectory() as home:
            service = PowerService(Settings(Path(home)))
            run = service.demo_sample("review24")
            summary = run["result"]["summary"]
            stmt = [
                {"item_code": "contract_energy", "amount_cny": summary["contract_cost"]},
                {"item_code": "da_adjust_energy", "amount_cny": summary["da_adjust_cost"]},
                {"item_code": "rt_deviation_energy", "amount_cny": summary["rt_deviation_cost"]},
            ]
            rep = reconcile_run_with_statement(run, stmt)
            self.assertTrue(rep["summary"]["passed"])
            self.assertEqual(rep["summary"]["match_rate"], "1.0000")


class PowerSettlePortfolioTests(unittest.TestCase):
    def test_forbids_spoofing_verified_rule_pack(self):
        with self.assertRaises(PowerInputError):
            validate_rule_pack({"pack_id": "fake", "market": "JS", "status": "verified"})

    def test_portfolio_four_contract_types_fees_and_alerts(self):
        wholesale = ["300", "500"]
        periods = ["valley", "peak"]
        rule_pack = {
            "pack_id": "js_draft_v1",
            "market": "JS",
            "version": "1.0.0",
            "td_tariff_cny_mwh": "100",
            "line_loss_rate": "0.02",
            "gov_funds_cny_mwh": "20",
            "ancillary_fee_cny_mwh": "10",
            "deviation_band_ratio": "0.05",
            "deviation_penalty_cny_mwh": "50",
        }
        accounts = [
            {
                "account_id": "A1",
                "name": "低价亏损户",
                "contract": {"type": "fixed_price", "price_cny_mwh": "320"},
                "actual_mwh": ["10", "10"],
                "declared_mwh": ["10", "10"],
            },
            {
                "account_id": "A2",
                "name": "分时高偏差户",
                "contract": {"type": "tou_fixed", "tou_prices": {"valley": "280", "peak": "650"}},
                "actual_mwh": ["10", "15"],
                "declared_mwh": ["10", "10"],
            },
            {
                "account_id": "A3",
                "name": "现货联动户",
                "contract": {"type": "spot_passthrough", "service_fee_cny_mwh": "25"},
                "actual_mwh": ["5", "5"],
            },
            {
                "account_id": "A4",
                "name": "封顶保底户",
                "contract": {
                    "type": "capped_spread",
                    "service_fee_cny_mwh": "30",
                    "floor_price_cny_mwh": "350",
                    "cap_price_cny_mwh": "480",
                },
                "actual_mwh": ["5", "5"],
            },
        ]
        rep = settle_retail_portfolio(wholesale, accounts, slot_periods=periods, rule_pack=rule_pack)
        self.assertEqual(rep["rule_pack"]["status"], "custom_unverified")
        by_id = {a["account_id"]: a for a in rep["accounts"]}
        self.assertIn("negative_margin", by_id["A1"]["risk_flags"])
        self.assertIn("high_deviation", by_id["A2"]["risk_flags"])
        # A2: actual 25 vs declared 20, band 5% = 1, excess = 4, penalty = 4 * 50 = 200.00
        self.assertEqual(by_id["A2"]["deviation_penalty_cny"], "200.00")
        # A4: 300+30=330 hit floor 350; 500+30=530 hit cap 480 -> 2 slots hit collar
        self.assertEqual(by_id["A4"]["collar_hit_slots"], 2)
        self.assertIn("collar_hit", by_id["A4"]["risk_flags"])

        xlsx_bytes = export_portfolio_xlsx(rep)
        wb = load_workbook(BytesIO(xlsx_bytes))
        self.assertEqual(wb.sheetnames, ["组合汇总", "客户明细", "异常预警"])
        wb.close()
        md = export_portfolio_markdown(rep)
        self.assertIn("零售组合结算与毛利风险报告", md)

    def test_http_api_and_cli(self):
        with tempfile.TemporaryDirectory() as home:
            home_path = Path(home)
            app = create_app(Settings(home=home_path))
            client = TestClient(app)

            r_rec = client.post(
                "/api/v1/settle/reconcile",
                json={
                    "expected_items": [{"item_code": "e1", "amount_cny": "100"}],
                    "statement_items": [{"item_code": "e1", "amount_cny": "100"}],
                },
            )
            self.assertEqual(r_rec.status_code, 200, r_rec.text)
            self.assertTrue(r_rec.json()["summary"]["passed"])

            r_pf = client.post(
                "/api/v1/settle/portfolio",
                json={
                    "wholesale_prices": ["300", "400"],
                    "accounts": [
                        {
                            "account_id": "C1",
                            "contract": {"type": "fixed_price", "price_cny_mwh": "380"},
                            "actual_mwh": ["10", "10"],
                        }
                    ],
                },
            )
            self.assertEqual(r_pf.status_code, 200, r_pf.text)
            self.assertEqual(r_pf.json()["summary"]["gross_margin_cny"], "600.00")

            # CLI exit code 3 on mismatch, 0 on match
            exp_f = home_path / "exp.json"
            stmt_f = home_path / "stmt.json"
            exp_f.write_text(json.dumps([{"item_code": "e1", "amount_cny": "100"}]))
            args = ["settle-reconcile", "--expected", str(exp_f), "--statement", str(stmt_f), "--json"]
            for amount, code in (("100", 0), ("999", 3)):
                stmt_f.write_text(json.dumps([{"item_code": "e1", "amount_cny": amount}]))
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(cli_main(args), code)
                self.assertEqual(json.loads(output.getvalue())["summary"]["passed"], code == 0)


if __name__ == "__main__":
    unittest.main()
