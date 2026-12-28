import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from powerkit.cli import main
from powerkit.service import PowerService, load_sample_files
from powerkit.settings import Settings
from powerkit.web import create_app

SCOPE = dict(market="JS", portfolio_id="DEMO_01", price_point="DEMO_POINT", interval_min=60)
CUTOFF = "2026-12-07T10:00:00Z"
QUERY = dict(**SCOPE, delivery_date="2026-12-08", cutoff=CUTOFF)
BACKTEST = dict(**SCOPE, start="2026-12-08", end="2026-12-09", cutoff=CUTOFF,
                evaluation_at="2026-12-10T18:00:00+08:00")


class ForecastTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = Settings(home=Path(temp.name))
        self.service = PowerService(settings)
        self.client = TestClient(create_app(settings))
        self.addCleanup(self.client.close)

    def add(self, day, quantity, published=None, reverse=False, **extra):
        meta, csv, _ = load_sample_files("review24")
        date = f"2026-12-{day:02}"
        meta.update(delivery_date=date, available_at=published or date + "T17:00:00+08:00", **extra)
        slots = 1440 // meta["interval_min"]
        rows = [f"{i},0,0,3,100,{quantity(i) if callable(quantity) else quantity},150"
                for i in range(1, slots + 1)]
        if reverse:
            rows.reverse()
        payload = self.service.import_dataset(meta, "\n".join([csv.splitlines()[0], *rows]))
        self.assertEqual(payload["status"], "valid")
        return payload["dataset_id"]

    def week(self):
        for i in range(1, 8):
            self.add(i, i)

    def test_cutoff_inclusive_and_future_imports_byte_stable(self):
        self.week()
        key = self.add(2, 9, CUTOFF)
        response = self.client.post("/api/v1/forecast", json=QUERY)
        data = response.json()
        self.assertEqual(data["sources"][-2]["dataset_id"], key)
        self.assertEqual(data["slots"][0]["q_forecast"], "5")
        self.add(2, 900, "2026-12-07T18:00:00.000001+08:00")
        self.add(8, 999, CUTOFF)
        self.add(9, 999, CUTOFF)
        self.assertEqual(response.content, self.client.post("/api/v1/forecast", json=QUERY).content)

    def test_scope_and_incomplete_history(self):
        for day in range(1, 7):
            self.add(day, 1)
        for change in [dict(market="GD"), dict(portfolio_id="OTHER"),
                       dict(price_point="OTHER"), dict(interval_min=15)]:
            self.add(7, 9, **change)
        result = self.service.forecast(**QUERY)
        self.assertEqual((result["status"], result["slots"]), ("insufficient_history", []))
        self.assertEqual(len(result["sources"]), 6)
        report = self.service.backtest(**BACKTEST)
        for key in ("wape", "mae_mwh", "cost_impact_cny"):
            self.assertIsNone(report[key])

    def test_median_and_96_slot_alignment(self):
        for i in range(1, 8):
            self.add(i, lambda slot: slot + (105 if i == 7 else i), reverse=i % 2, interval_min=15)
        query = dict(QUERY, interval_min=15)
        result = self.service.forecast(**query, method="median")
        self.assertEqual(result["slots"][-1], {"slot": 96, "q_forecast": "100"})
        self.assertEqual(self.service.forecast(**query)["slots"][0]["q_forecast"], "19")

    def test_workdays_use_seven_valid_days(self):
        for i in range(1, 10):
            self.add(i, 100 if i in (5, 6) else 1)
        result = self.service.forecast(**SCOPE, delivery_date="2026-12-10",
                                       cutoff="2026-12-09T18:00+08:00", same_day_type=True)
        self.assertEqual(result["slots"][0]["q_forecast"], "1")

    def test_rolling_metrics_and_cost(self):
        self.week()
        self.add(8, 8)
        self.add(9, 10)
        self.add(8, 500, "2026-12-11T00:00:00Z")
        report = self.client.post("/api/v1/backtest", json=BACKTEST).json()
        self.assertEqual([d["slots"][0]["q_forecast"] for d in report["daily"]], ["4", "5"])
        self.assertEqual(report["mae_mwh"], "4.5")
        self.assertEqual(report["wape"], "0.5")
        self.assertEqual(report["coverage_ratio"], "1")
        self.assertEqual(report["cost_impact_cny"], "-3600")

    def test_revision_visible_only_for_scoring(self):
        self.week()
        original = self.add(8, 8)
        revised = self.add(8, 15, "2026-12-08T19:00:00+08:00")
        self.add(9, 10)
        report = self.service.backtest(**BACKTEST)
        first, second = report["daily"]
        self.assertEqual(first["actual_source"]["dataset_id"], revised)
        self.assertEqual(second["sources"][0]["dataset_id"], original)
        self.assertEqual(second["slots"][0]["q_forecast"], "5")
        self.assertEqual(report["mae_mwh"], "8")

    def test_zero_actual_and_partial_coverage(self):
        self.week()
        self.add(8, 0)
        result = self.service.backtest(**BACKTEST)
        self.assertEqual(result["mae_mwh"], "4")
        self.assertIsNone(result["wape"])
        self.assertEqual(result["coverage_ratio"], "0.5")
        self.assertEqual(result["daily"][1]["status"], "missing_actual")

    def test_invalid_params(self):
        for change in [dict(cutoff="2026-12-08T00:00+08:00"), dict(cutoff="2026-12-01"),
                       dict(method="random"), dict(interval_min=True), dict(same_day_type=1)]:
            self.assertEqual(self.client.post("/api/v1/forecast", json=dict(QUERY, **change)).status_code, 422)
        bad = dict(BACKTEST, evaluation_at=CUTOFF)
        self.assertEqual(self.client.post("/api/v1/backtest", json=bad).status_code, 422)

    def test_cli_and_http_match(self):
        self.week()
        for name, query in [("forecast", QUERY), ("backtest", BACKTEST)]:
            args = [name, "--json"]
            for field, value in query.items():
                args.extend(["--" + field.replace("_", "-"), str(value)])
            with patch("powerkit.cli._service", return_value=self.service), redirect_stdout(StringIO()) as out:
                self.assertEqual(main(args), 0)
            self.assertEqual(json.loads(out.getvalue()), self.client.post("/api/v1/" + name, json=query).json())
