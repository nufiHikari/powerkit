"""用随包合成样本跑通本地表格、CLI、业务接口与可复核报告。"""

import base64
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, time
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from powerkit.cli import main
from powerkit.datasource.adapters.local_csv import normalize_spot_dataframe
from powerkit.datasource.store import MarketDataStore
from powerkit.ingest.uploads import EXAMPLES
from powerkit.models import PowerInputError
from powerkit.quant import analyze_storage_frame
from powerkit.quant.grid import normalize_grid
from powerkit.settings import Settings
from powerkit.web import create_app

SAMPLES = Path(__file__).resolve().parents[1] / "powerkit" / "samples" / "business"
STORAGE = "/api/v1/quant/storage/analyze"
BACKTEST = "/api/v1/quant/price/backtest"
CHECK = "/api/v1/settle/reconcile"
PORTFOLIO = "/api/v1/settle/portfolio"
PARSE = "/api/v1/analysis/parse"


def encoded(name, content, **params):
    return {"name": name, "data": base64.b64encode(content).decode(), **params}


class BusinessWorkflows(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, POWER_HOME=str(self.home)))
        self.client = self.enterContext(TestClient(create_app(Settings(self.home))))

    def post(self, url, data):
        response = self.client.post(url, json=data)
        self.assertEqual(response.status_code, 200, response.content[:200])
        return response.json()

    def sample(self, name):
        response = self.client.get(f"/api/v1/analysis/examples/{name}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, (SAMPLES / name).read_bytes())
        self.assertIn(name, response.headers["content-disposition"])
        return self.post(PARSE, encoded(name, response.content))["data"]

    def cli(self, *args, expected=0):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            result = main([*map(str, args), "--json"])
        self.assertEqual(result, expected, err.getvalue())
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        return json.loads(out.getvalue())

    def export(self, url, payload):
        response = self.client.post(url + "/export", json=payload)
        self.assertEqual(response.status_code, 200, response.content[:200])
        self.assertIn(".xlsx", response.headers["content-disposition"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        return load_workbook(BytesIO(response.content))

    def test_product_check_export_and_command_use_original_numbers(self):
        rows = [{"item_code": "sale", "quantity_mwh": 2, "price_cny_mwh": 300, "amount_cny": "600.006"}]
        payload = {"expected_items": rows, "statement_items": rows, "product_tol": "0.005"}
        report = self.post(CHECK, payload)
        path = self.home / "copy.json"
        path.write_text(json.dumps(rows), encoding="utf-8")
        out = self.cli(
            "settle-reconcile",
            "--expected",
            path,
            "--statement",
            path,
            "--product-tol",
            "0.005",
            expected=3,
        )
        self.assertEqual(out, report)
        book = self.export(CHECK, payload)
        self.assertEqual(book["逐项明细"]["Z2"].value, 0.006)
        self.assertEqual(book["逐项明细"]["AA2"].value, 0.006)
        self.assertIn("1 项超差", dict(book["对账汇总"].values)["量价验算"])
        book.close()

    def test_sparse_table_expansion_is_bounded_at_parse_time(self):
        with patch("powerkit.ingest.tabular.MAX_TABLE_CELLS", 6):
            valid = b"a,b,c\n1,2,3\n\n4\n"
            rows = self.post(PARSE, encoded("sparse.csv", valid))["data"]
            self.assertEqual(len(rows), 2)
            response = self.client.post(PARSE, json=encoded("sparse.csv", valid + b"5\n"))
            self.assertEqual(response.status_code, 413)
            self.assertEqual(response.json()["error"]["code"], "LIMIT_EXCEEDED")

    def test_assets_and_allowlisted_examples_are_packaged(self):
        page = self.client.get("/").text
        self.assertIn('id="startBusiness"', page)
        self.assertIn('id="business"', page)
        for asset in ("business.js", "business-results.js", "business.css"):
            resource = self.client.get("/" + asset)
            self.assertEqual(resource.status_code, 200)
            self.assertNotIn(".innerHTML", resource.text)
        for name in EXAMPLES:
            self.assertTrue(self.sample(name))
        self.assertEqual(self.client.get("/api/v1/analysis/examples/settings.py").status_code, 404)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_storage_cli_and_http_agree_with_numeric_and_labeled_audit_sheets(self):
        params = self.sample("storage.json")
        payload = {"records": self.sample("prices.csv"), **params, "include_periods": True}
        report = self.post(STORAGE, payload)
        dest = self.home / "nested" / "储能.xlsx"
        out = self.cli(
            "quant-storage-analyze",
            "--file",
            SAMPLES / "prices.csv",
            "--input",
            SAMPLES / "storage.json",
            "--include-periods",
            "--out",
            dest,
        )
        self.assertEqual(out.pop("out_path"), str(dest))
        self.assertEqual(out, report)
        self.assertEqual(report["strategies"]["ex_ante_plan"]["net_profit_cny"], "20610.55")
        for book in (self.export(STORAGE, payload), load_workbook(dest)):
            self.assertEqual(book["策略比较"]["B3"].value, 20610.55)
            detail = book["调度明细"]
            self.assertEqual(detail.max_row, 1 + 3 * 21 * 24)
            self.assertEqual([c.value for c in detail[2][1:5]], ["2026-11-01", 1, 104.44, 66.44])
            self.assertEqual(detail["F2"].data_type, "n")
            self.assertEqual(detail.freeze_panes, "D2")
            self.assertEqual(book["逐日套利"].max_row, 22)
            self.assertEqual(book["逐日套利"]["K22"].value, 20610.55)
            self.assertEqual(
                dict(book["储能测算"].values)["累计套利最大回撤（元）"],
                float(report["daily_risk"]["max_drawdown_cny"]),
            )

    def test_shifted_forecast_exposes_losses_without_changing_realized_prices(self):
        config = self.sample("storage.json")
        data = self.sample("prices.csv")
        by_hour = {(r["trade_date"], int(r["point_id"])): r["da_price"] for r in data}
        for row in data:
            day = row["trade_date"]
            shift = 3 if day in {"2026-11-16", "2026-11-17", "2026-11-20"} else 0
            self.assertEqual(
                row["forecast_price"], by_hour[day, (int(row["point_id"]) - shift - 1) % 24 + 1]
            )
        payload = {"records": data, "forecast_col": "forecast_price", **config}
        report = self.post(STORAGE, payload)
        expected = self.post(STORAGE, {**payload, "forecast_col": "da_price"})
        for key in ("fixed_window", "hindsight_upper_bound"):
            self.assertEqual(report["strategies"][key], expected["strategies"][key])
        self.assertEqual(report["strategies"]["ex_ante_plan"]["net_profit_cny"], "15176.86")
        risk = report["daily_risk"]
        self.assertEqual((risk["loss_days"], risk["longest_loss_streak"]), (3, 2))
        self.assertEqual((risk["drawdown_start"], risk["drawdown_end"]), ("2026-11-15", "2026-11-17"))
        self.assertEqual(risk["max_drawdown_cny"], "1793.11")
        book = self.export(STORAGE, payload)
        self.assertEqual(book["逐日套利"]["L18"].value, 1793.11)
        self.assertEqual(dict(book["储能测算"].values)["最大回撤起点"], "2026-11-15")
        book.close()
        for row in data:
            row["预测电价（元/kWh）"] = str(Decimal(row.pop("forecast_price")) / 1000)
        converted = self.post(STORAGE, payload)
        self.assertEqual(converted["daily_risk"], risk)
        self.assertEqual(converted["source"]["scaled_from_kwh"], ["预测电价（元/kWh）"])
        for column in ("point_id", "_source_row", "rt_price"):
            invalid = {**payload, "forecast_col": column, "price_col": "da_price"}
            self.assertEqual(self.client.post(STORAGE, json=invalid).status_code, 422)

    def test_forecast_reports_only_out_of_sample_and_preserves_chosen_model(self):
        payload = {
            "records": self.sample("prices.csv"),
            "storage_model": "lag_7d",
            "storage_params": self.sample("storage.json"),
            "include_predictions": True,
        }
        report = self.post(BACKTEST, payload)
        self.assertEqual(report["test_points"], 168)
        self.assertNotEqual(report["storage_model"], report["best_model"])
        out = self.cli(
            "quant-price-backtest",
            "--file",
            SAMPLES / "prices.csv",
            "--storage-input",
            SAMPLES / "storage.json",
            "--storage-model",
            "lag_7d",
            "--include-predictions",
        )
        self.assertEqual(out, report)
        book = self.export(BACKTEST, payload)
        self.assertEqual(book["预测明细"].max_row, 1 + 4 * 168)
        self.assertEqual(book["预测明细"]["B2"].value, "2026-11-15")
        self.assertIsNone(book["预测明细"]["F2"].value)
        self.assertEqual(book["逐日套利"].max_row, 8)
        self.assertEqual(book["模型比较"]["C2"].value, report["leaderboard"][0]["mae"])
        self.assertEqual(dict(book["电价回测"].values)["事前指定储能回放模型"], "上周同时段")
        book = self.export(BACKTEST, {"records": payload["records"]})
        self.assertEqual(book["末日预测样本"].max_row, 25)
        self.assertNotIn("储能测算", book.sheetnames)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_bills_and_portfolio_share_inputs_across_cli_and_http(self):
        check = self.post(
            CHECK,
            {
                "statement_items": self.sample("statement.csv"),
                "expected_items": self.sample("expected.csv"),
            },
        )
        direct = self.cli(
            "settle-reconcile",
            "--statement",
            SAMPLES / "statement.csv",
            "--expected",
            SAMPLES / "expected.csv",
            expected=3,
        )
        self.assertEqual(check, direct)
        self.assertEqual(check["summary"]["net_diff_raw"], "345.01")
        self.assertFalse(check["summary"]["passed"])
        portfolio = self.sample("portfolio.json")
        result = self.post(PORTFOLIO, portfolio)
        self.assertEqual(result, self.cli("settle-portfolio", "--input", SAMPLES / "portfolio.json"))
        self.assertEqual(result["summary"]["gross_margin_cny"], "-290.00")
        bills = self.post(CHECK, {"portfolio": portfolio, "statement_items": self.sample("bills.csv")})
        self.assertTrue(bills["summary"]["passed"])
        self.assertEqual(bills["summary"]["partial_checks"], 3)
        self.assertEqual(bills["summary"]["statement_total_cny"], "27185.00")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_account_threshold_catches_offsetting_subcent_items(self):
        expected = [
            {"account_id": customer, "item_code": code, "amount": "10.00"}
            for customer in ("A", "B")
            for code in ("p", "q")
        ]
        actual = [
            {**row, "amount": "10.006" if row["account_id"] == "A" else "9.994"} for row in expected
        ]
        payload = {"expected_items": expected, "statement_items": actual, "total_tol": 0}
        self.assertTrue(self.post(CHECK, payload)["summary"]["passed"])
        payload["account_tol"] = "0.01"
        report = self.post(CHECK, payload)
        self.assertFalse(report["summary"]["passed"])
        self.assertEqual(report["summary"]["within_tolerance"], 4)
        self.assertEqual(report["summary"]["net_diff_raw"], "0")
        self.assertEqual(report["summary"]["accounts_over_tolerance"], 2)
        self.assertEqual([r["net_diff_raw"] for r in report["by_account"]], ["0.012", "-0.012"])
        book = self.export(CHECK, payload)
        self.assertEqual(book["分户核对"]["E2"].value, 0.012)
        self.assertIn(
            "分户净差超限", self.client.post(CHECK + "/export", json={**payload, "format": "md"}).text
        )
        for name, rows in (("expected.json", expected), ("bill.json", actual)):
            (self.home / name).write_text(json.dumps(rows), encoding="utf-8")
        out = self.cli(
            "settle-reconcile",
            "--expected",
            self.home / "expected.json",
            "--statement",
            self.home / "bill.json",
            "--total-tol",
            "0",
            "--account-tol",
            "0.01",
            expected=3,
        )
        self.assertEqual(out, report)
        actual[0].pop("account_id")
        self.assertEqual(self.client.post(CHECK, json=payload).status_code, 422)

    def test_retail_period_detail_reconciles_to_unrounded_inputs_and_reports(self):
        payload = {**self.sample("portfolio.json"), "include_periods": True}
        report = self.post(PORTFOLIO, payload)
        self.assertEqual(
            report,
            self.cli("settle-portfolio", "--input", SAMPLES / "portfolio.json", "--include-periods"),
        )
        row = report["accounts"][0]["periods"][2]
        self.assertEqual(row["retail_energy_revenue_cny"], "3280")
        self.assertEqual(row["wholesale_energy_cost_cny"], "6000")
        self.assertEqual(row["line_loss_cost_cny"], "120")
        self.assertEqual(row["deviation_penalty_cny"], "26")
        self.assertEqual(row["gross_margin_cny"], "-2866")
        for account in report["accounts"]:
            for key in (
                "actual_mwh",
                "declared_mwh",
                "total_revenue_cny",
                "wholesale_energy_cost_cny",
                "line_loss_cost_cny",
                "passthrough_fee_cny",
                "excess_deviation_mwh",
                "deviation_penalty_cny",
                "gross_margin_cny",
            ):
                self.assertEqual(
                    sum(Decimal(r[key]) for r in account["periods"]), Decimal(account[key]), key
                )
        book = self.export(PORTFOLIO, payload)
        self.assertEqual(book["分时费用"].max_row, 13)
        self.assertEqual(book["分时费用"]["Q4"].value, -2866)
        md = self.client.post(PORTFOLIO + "/export", json={**payload, "format": "md"})
        self.assertIn("-2866", md.text)
        self.assertIn("分时费用", md.text)
        self.assertEqual(
            self.client.post(PORTFOLIO, json={**payload, "include_periods": 1}).status_code, 422
        )

    def test_period_fees_do_not_invent_missing_declarations_or_allocate_aggregate_penalties(self):
        payload = {**self.sample("portfolio.json"), "include_periods": True}
        payload["accounts"][0].pop("declared_mwh")
        row = self.post(PORTFOLIO, payload)["accounts"][0]["periods"][2]
        for field in (
            "declared_mwh",
            "deviation_mwh",
            "excess_deviation_mwh",
            "deviation_penalty_cny",
            "gross_margin_cny",
        ):
            self.assertIsNone(row[field], field)
        self.assertEqual(row["margin_before_penalty_cny"], "-2840")
        payload["rule_pack"]["deviation_basis"] = "aggregate"
        payload["accounts"][1]["declared_mwh"] = [1] * 4
        account = self.post(PORTFOLIO, payload)["accounts"][1]
        self.assertGreater(Decimal(account["deviation_penalty_cny"]), 0)
        self.assertTrue(
            all(
                row["gross_margin_cny"] is None and row["deviation_penalty_cny"] is None
                for row in account["periods"]
            )
        )

    def test_upload_json_preserves_large_ids_and_rejects_path_and_parsing_errors(self):
        raw = b'[{"account_id":9007199254740993,"item_code":"X","amount":0.123456789012345678}]'
        data = self.post(PARSE, encoded("large.json", raw))["data"][0]
        self.assertEqual(data["account_id"], "9007199254740993")
        self.assertEqual(data["amount"], "0.123456789012345678")
        for payload in (
            encoded("../file.csv", b"a\n1"),
            encoded("invalid.xls", b"x"),
            encoded("bad.xlsx", b"x"),
            encoded("bad.csv", b"a,a\n1,2"),
            encoded("bad.json", b'{"a":1,"a":2}'),
            encoded("bad.json", raw, header=2),
            encoded("bad.json", b"[NaN]"),
            encoded("bad.csv", b"a\n1", header=True),
            encoded("bad.csv", b"a\n1", encoding="unknown"),
            {"name": "bad.csv", "data": "!"},
        ):
            with self.subTest(name=payload["name"]):
                self.assertEqual(self.client.post(PARSE, json=payload).status_code, 422)
        for route in (
            PARSE,
            STORAGE,
            BACKTEST,
            CHECK,
            PORTFOLIO,
            STORAGE + "/export",
            BACKTEST + "/export",
        ):
            res = self.client.post(route, json={}, headers={"origin": "https://example.invalid"})
            self.assertEqual(res.status_code, 403)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_store_version_change_blocks_stale_excel_and_absent_store_stays_absent(self):
        path = self.home / "market_data.sqlite3"
        payload = {"province": "山东", "start_date": "2026-11-01", "end_date": "2026-11-21"}
        self.assertEqual(self.client.post(STORAGE, json=payload).status_code, 404)
        self.assertFalse(path.exists())
        store = MarketDataStore(path)
        frame = normalize_spot_dataframe(
            pd.read_csv(SAMPLES / "prices.csv"),
            default_province="SD",
            source_id="local",
            hourly_mode="keep_hourly",
        )
        store.upsert_spot_prices(frame)
        for route in (STORAGE, BACKTEST):
            report = self.post(route, payload)
            version = report["source"]["data_version"]
            request = {**payload, "data_version": version}
            self.export(route, request)
            frame.loc[0, "rt_price"] += 1
            store.upsert_spot_prices(frame)
            response = self.client.post(route + "/export", json=request)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"]["code"], "SOURCE_CHANGED")

    def test_ingest_and_query_keep_the_original_hourly_resolution(self):
        query = (
            "--province",
            "SD",
            "--start",
            "2026-11-01",
            "--end",
            "2026-11-21",
            "--source-id",
            "local",
        )
        imported = self.cli(
            "ds-ingest-csv",
            *query,
            "--hourly-mode",
            "keep_hourly",
            "--file",
            SAMPLES / "prices.csv",
            "--encoding",
            "utf-8-sig",
        )
        self.assertEqual(imported["status"], "SUCCESS")
        self.assertEqual(imported["record_count"], 21 * 24)
        stored = self.cli("quant-storage-analyze", *query, "--input", SAMPLES / "storage.json")
        direct = self.cli(
            "quant-storage-analyze",
            "--file",
            SAMPLES / "prices.csv",
            "--input",
            SAMPLES / "storage.json",
        )
        self.assertEqual(stored["source"]["slots_per_day"], 24)
        self.assertEqual(stored["strategies"], direct["strategies"])
        self.assertEqual(stored["daily_breakdown"], direct["daily_breakdown"])
        self.assertEqual(
            self.cli("quant-price-backtest", *query)["leaderboard"],
            self.cli("quant-price-backtest", "--file", SAMPLES / "prices.csv")["leaderboard"],
        )

    def test_excel_dates_clocks_and_text_decimal_precision(self):
        book = Workbook()
        sheet = book.create_sheet("行情")
        sheet.append(["标题"])
        sheet.append(["trade_date", "time", "rt_price", "da_price"])
        for i in reversed(range(24)):
            sheet.append([date(2026, 11, 1), time(i, 0), f"{i}.000000000000000001", str(i)])
        stream = BytesIO()
        book.save(stream)
        data = self.post(PARSE, encoded("行情.xlsx", stream.getvalue(), header=2, sheet="行情"))["data"]
        report = self.post(STORAGE, {"records": data, "include_periods": True})
        self.assertEqual(report["source"]["time_basis"], "time")
        first = report["strategies"]["ex_ante_plan"]["periods"][0]
        self.assertEqual(first["price"], "0.000000000000000001")
        self.assertEqual(first["forecast_price"], "0")
        file = self.home / "行情.xlsx"
        file.write_bytes(stream.getvalue())
        args = ("quant-storage-analyze", "--file", file, "--sheet", "行情", "--header", 2)
        self.assertEqual(self.cli(*args, "--include-periods"), report)
        self.cli(*args, "--out", file, "--overwrite", expected=2)
        self.assertEqual(file.read_bytes(), stream.getvalue())
        target = self.home / "existing.xlsx"
        target.write_bytes(b"keep")
        self.cli(*args, "--out", target, expected=2)
        self.assertEqual(target.read_bytes(), b"keep")
        self.cli(*args, "--out", target, "--overwrite")
        self.assertIn("策略比较", load_workbook(target).sheetnames)

    def test_bad_points_and_unrecognized_column_do_not_become_valid_market_data(self):
        rows = self.sample("prices.csv")[:24]
        for col, value in [
            ("point_id", 10**333),
            ("point_id", 2.5),
            ("rt_price", {}),
            ("province", "SD"),
        ]:
            data = [{**rows[0], col: value}, *rows[1:]]
            self.assertEqual(self.client.post(STORAGE, json={"records": data}).status_code, 422)
        wide = [{f"unique{i}": i} for i in range(257)]
        self.assertEqual(self.client.post(BACKTEST, json={"records": wide}).status_code, 413)
        frame = pd.DataFrame(rows)
        with self.assertRaises(PowerInputError):
            normalize_grid(frame, slot_col="typo")
        for clock in ("00:00", "01:15", "00:00:01", "24:00"):
            with self.subTest(clock=clock), self.assertRaises(PowerInputError):
                normalize_grid(frame.assign(time=clock))
        times = [f"2026-11-01T{i:02d}:00:00+08:00" for i in range(24)]
        self.assertEqual(normalize_grid(frame.assign(timestamp=times))[1], 24)
        times[-1] = "2026-11-01T23:00:00Z"
        with self.assertRaises(PowerInputError):
            normalize_grid(frame.assign(timestamp=times))
        report = analyze_storage_frame(frame.drop(columns="point_id"))
        self.assertEqual(report["source"]["time_basis"], "row_order")
        self.assertIn("行序", report["warnings"][-1])

    def test_chinese_headers_units_endpoints_and_alias_leakage(self):
        original = self.sample("prices.csv")
        rows = [
            {
                "日期": r["trade_date"],
                "时段": f"{int(r['point_id']):02}:00",
                "实时电价（元/kWh）": str(Decimal(r["rt_price"]) / 1000),
                "日前出清电价(元/MWh)": r["da_price"],
            }
            for r in original
        ]
        expected = self.post(STORAGE, {"records": original})
        report = self.post(STORAGE, {"records": rows[::-1]})
        self.assertEqual(report["source"]["time_label"], "end")
        self.assertEqual(report["source"]["scaled_from_kwh"], ["实时电价（元/kWh）"])
        self.assertEqual(report["strategies"], expected["strategies"])
        self.assertEqual(
            self.post(BACKTEST, {"records": rows})["leaderboard"],
            self.post(BACKTEST, {"records": original})["leaderboard"],
        )
        for url, payload in [
            (STORAGE, {"forecast_col": "实时电价（元/kWh）"}),
            (BACKTEST, {"exog_cols": ["实时电价（元/kWh）"]}),
            (BACKTEST, {"exog_cols": ["da_price", "日前出清电价(元/MWh)"]}),
            (BACKTEST, {"exog_cols": ["rt_price"], "target_col": "实时电价（元/kWh）"}),
        ]:
            self.assertEqual(self.client.post(url, json={"records": rows, **payload}).status_code, 422)
        for extra in ({"rt_price": 2}, {"基线负荷(kW)": 5}, {"时段": "00:00"}, {"时刻": "01:00"}):
            data = [{**rows[0], **extra}, *rows[1:24]]
            self.assertEqual(self.client.post(STORAGE, json={"records": data}).status_code, 422)
        incompatible = pd.DataFrame(rows[:24]).rename(columns={"实时电价（元/kWh）": "实时电价(分/kWh)"})
        with self.assertRaisesRegex(PowerInputError, "单位"):
            analyze_storage_frame(incompatible)

    def test_timestamp_only_or_next_midnight_and_single_day_96_point_file(self):
        sample = SAMPLES.parent / "datasource" / "sd_spot_96.csv"
        frame = pd.read_csv(sample)
        ref = analyze_storage_frame(frame)
        self.assertEqual(ref["assumptions"]["dt_hours"], "0.25")
        ts = pd.date_range("2026-12-20", periods=97, freq="15min")
        prices = frame[["rt_price", "da_price"]]
        starts = analyze_storage_frame(prices.assign(timestamp=ts[:-1]))
        ends = analyze_storage_frame(prices.assign(timestamp=ts[1:], trade_date="2026-12-20"))
        self.assertEqual(starts["source"]["time_label"], "start")
        self.assertEqual(ends["source"]["time_label"], "end")
        self.assertEqual(ref["strategies"], starts["strategies"])
        self.assertEqual(ref["strategies"], ends["strategies"])


if __name__ == "__main__":
    unittest.main()
