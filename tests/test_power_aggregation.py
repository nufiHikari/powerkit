import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import localcontext
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from powerkit.cli import main
from powerkit.models import PowerInputError
from powerkit.service import PowerService, load_sample_files
from powerkit.settings import Settings
from powerkit.web import create_app

URL = "/api/v1/aggregations/review"
QUERY = dict(market="JS", portfolio_id="DEMO_01", price_point="DEMO_POINT",
             start="2026-12-01", end="2026-12-04")


class AggregationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        settings = Settings(home=self.home)
        self.service = PowerService(settings)
        self.client = TestClient(create_app(settings))
        self.addCleanup(self.client.close)

    def review(self, day, quantity, price, market="JS"):
        meta, csv, _ = load_sample_files("review24")
        meta.update(delivery_date=f"2026-12-{day:02}", market=market)
        rows = [f"{i},0,0,0,0,{quantity},{price}" for i in range(1, 25)]
        dataset = self.service.import_dataset(meta, "\n".join([csv.splitlines()[0], *rows]))
        return self.service.run(dataset["dataset_id"], "review")["run_id"]

    def period(self):
        return [self.review(1, 1, 100), self.review(2, 2, -50), self.review(4, 3, 200)]

    def test_weighted_totals_and_gaps(self):
        ids = self.period()
        with localcontext() as ctx:
            ctx.prec = 2
            result = self.service.aggregate_review(**QUERY, run_ids=ids[::-1])
        self.assertEqual([d["run_id"] for d in result["daily"]], ids)
        self.assertEqual(result["missing_dates"], ["2026-12-03"])
        self.assertEqual((result["days_covered"], result["days_expected"]), (3, 4))
        self.assertEqual(result["coverage_ratio"], "0.75")
        self.assertEqual(result["q_actual"], "144")
        self.assertEqual(result["rt_deviation_mwh"], "144")
        self.assertEqual(result["total_cost"], "14400")
        self.assertEqual(result["rt_deviation_cost"], "14400")
        self.assertEqual(result["weighted_avg_cost"], "100")
        self.assertEqual(result["daily"][1]["total_cost"], "-2400")
        self.assertEqual(result["top_cost_days"][0]["run_id"], ids[2])
        self.assertEqual([s["slot"] for s in result["top_anomaly_slots"]], list(range(1, 11)))

    def test_latest_and_explicit(self):
        old = self.review(1, 1, 100)
        new = self.review(1, 2, 200)
        self.review(2, 1, 100)
        self.review(1, 1, 999, "ZJ")
        latest = self.service.aggregate_review(**QUERY)
        self.assertEqual(latest["daily"][0]["run_id"], new)
        selected = self.service.aggregate_review(**QUERY, run_ids=[old])
        self.assertEqual(selected["total_cost"], "2400")
        self.assertEqual(selected["days_covered"], 1)
        with self.assertRaises(PowerInputError):
            self.service.aggregate_review(**QUERY, run_ids=[old, new])

    def test_mixed_scope(self):
        first = self.review(1, 1, 100)
        for second in (self.review(2, 2, 10, "ZJ"), self.service.demo_sample("plan24")["run_id"],
                       self.service.demo_sample("review96")["run_id"]):
            response = self.client.post(URL, json={**QUERY, "end": "2026-12-20",
                                                   "run_ids": [first, second]})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"]["code"], "MIXED_SCOPE")

    def test_empty_and_zero(self):
        result = self.service.aggregate_review(**QUERY)
        self.assertEqual(len(result["missing_dates"]), 4)
        self.assertEqual(result["daily"], [])
        self.review(1, 0, 1)
        result = self.service.aggregate_review(**QUERY)
        self.assertEqual(result["days_covered"], 1)
        self.assertIsNone(result["weighted_avg_cost"])
        self.assertEqual(result["top_anomaly_slots"], [])

    def test_ranking_and_precision(self):
        for day in range(1, 7):
            self.review(day, 1, day if day < 6 else -10)
        result = self.service.aggregate_review(**{**QUERY, "end": "2026-12-09"})
        self.assertEqual(result["coverage_ratio"], "0." + "6" * 63 + "7")
        self.assertEqual(len(result["top_cost_days"]), 5)
        self.assertEqual(len(result["top_spread_days"]), 5)
        self.assertEqual(result["top_spread_days"][0]["spread_effect"], "-240")
        self.assertEqual(result["top_anomaly_slots"][0]["spread_effect"], "-10")

    def test_invalid_params(self):
        for change in ({"start": "2026-12-05"}, {"end": "20261201"}, {"run_ids": []},
                       {"run_ids": "a"}, {"selection_policy": "oldest"}, {"market": None},
                       {"run_ids": [self.review(5, 1, 1)]}):
            with self.subTest(change=change):
                self.assertEqual(self.client.post(URL, json={**QUERY, **change}).status_code, 422)
        self.assertEqual(self.client.post(URL, json={**QUERY, "run_ids": ["missing"]}).status_code, 404)

    def test_api_and_monthly_export(self):
        self.period()
        result = self.client.post(URL, json=QUERY).json()
        self.assertEqual(result["weighted_avg_cost"], "100")
        response = self.client.post(URL, json={**QUERY, "format": "xlsx"})
        self.assertIn("summary.xlsx", response.headers["content-disposition"])
        book = load_workbook(BytesIO(response.content))
        overview = dict(book["月度汇总"].values)
        self.assertEqual(overview["加权均价 (元/MWh)"], 100)
        self.assertEqual(overview["总成本 (元)"], 14400)
        self.assertEqual(book["缺失日期"]["A2"].value, "2026-12-03")
        self.assertEqual(book["每日复盘"].max_row, 4)
        self.assertEqual(book["异常时段"].max_row, 11)

    def test_cli(self):
        ids = self.period()
        out = self.home / "summary.xlsx"
        args = ["aggregate", "--json", "--out", str(out), "--run-ids", *ids]
        for key, value in QUERY.items():
            args.extend(["--" + key.replace("_", "-"), value])
        with patch.dict(os.environ, POWER_HOME=str(self.home)), redirect_stdout(StringIO()) as buf:
            self.assertEqual(main(args), 0, buf.getvalue())
        self.assertEqual(json.loads(buf.getvalue())["total_cost"], "14400")
        self.assertTrue(out.is_file())

    def test_all_components_from_two_snapshots(self):
        meta, csv, _ = load_sample_files("review24")
        for day in ("2026-11-30", "2026-12-01"):
            dataset = self.service.import_dataset({**meta, "delivery_date": day}, csv)
            self.service.run(dataset["dataset_id"], "review")
        result = self.service.aggregate_review(**{**QUERY, "start": "2026-11-30", "end": "2026-12-01"})
        for field, expected in {
            "q_contract": "480", "q_da": "484", "q_actual": "486", "da_adjust_mwh": "4",
            "rt_deviation_mwh": "2", "contract_cost": "168000", "da_adjust_cost": "1600",
            "rt_deviation_cost": "1200", "total_cost": "170800", "ref_cost": "170400",
            "spread_effect": "400",
        }.items():
            self.assertEqual(result[field], expected, field)
