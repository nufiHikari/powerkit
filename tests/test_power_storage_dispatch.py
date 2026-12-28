import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal as D
from pathlib import Path

from fastapi.testclient import TestClient

from powerkit.cli import main
from powerkit.engine.storage_dispatch import simulate_storage
from powerkit.models import PowerInputError
from powerkit.settings import Settings
from powerkit.web import create_app


def optimal(prices, **options):
    return simulate_storage(dict(prices=prices, **options))["strategies"][
        "hindsight_upper_bound"
    ]


class DispatchTests(unittest.TestCase):
    def test_three_plans(self):
        r = simulate_storage({"prices": [100, 300], "forecast_prices": [300, 100]})
        self.assertEqual(r["energy_step_mwh"], "0.1")
        plans = r["strategies"]
        self.assertEqual(plans["fixed_window"]["net_revenue"], "200")
        self.assertEqual(plans["ex_ante_plan"]["net_revenue"], "0")
        self.assertEqual(plans["hindsight_upper_bound"]["net_revenue"], "200")

    def test_negative_and_wear(self):
        r = optimal([-50, 0], wear_cost=10)
        self.assertEqual(r["net_revenue"], "40")
        self.assertEqual(r["periods"][0]["cash_flow"], "50")

    def test_efficiency_and_balance(self):
        r = optimal([100, 300], eta_c="0.9", eta_d="0.9")
        self.assertEqual(r["net_revenue"], "143")
        self.assertEqual(r["loss_mwh"], "0.19")
        soc = D(0)
        for x in r["periods"]:
            c, d = D(x["charge_mw"]), D(x["discharge_mw"])
            self.assertEqual(c * d, 0)
            soc += c * D(".9") - d / D(".9")
            self.assertEqual(soc, D(x["soc_mwh"]))
        self.assertEqual(soc, 0)

    def test_terminal(self):
        for end in ("0.6", "0.05", "2"):
            with self.assertRaises(PowerInputError) as exc:
                optimal([0], dt_hours="0.5", terminal_mwh=end)
            self.assertEqual(exc.exception.code, "INFEASIBLE_STORAGE")

    def test_no_round_up(self):
        self.assertEqual(
            optimal([0, 300], eta_c="0.99", energy_step_mwh=1)["net_revenue"], "0"
        )
        r = optimal([0, 300], dt_hours="0.25", energy_step_mwh="0.05")
        self.assertEqual(r["net_revenue"], "75")

    def test_gridlearn(self):
        # 无储能时按风、火、气顺序求各小时边际报价。
        load = [60, 60, 100, 160, 160, 80]
        wind = [100, 100, 20, 0, 0, 40]
        net = [a - b for a, b in zip(load, wind)]
        prices = [0 if q < 0 else 300 if q < 100 else 700 for q in net]
        r = optimal(prices, energy_max_mwh=80, power_mw=40, energy_step_mwh=1)
        self.assertEqual(
            [x["soc_mwh"] for x in r["periods"]], ["40", "80", "80", "40", "0", "0"]
        )
        self.assertEqual(r["net_revenue"], "56000")

    def test_validation(self):
        for p in (
            {"eta_d": 0},
            {"eta_c": 2},
            {"power_mw": -1},
            {"prices": []},
            {"forecast_prices": [1]},
            {"initial_mwh": "0.01"},
            {"energy_step_mwh": "0.000001"},
        ):
            with self.assertRaises(PowerInputError):
                simulate_storage({"prices": [0, 1], **p})

    def test_api_and_cli(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            TestClient(create_app(Settings(home=Path(tmp)))) as c,
        ):
            url = "/api/v1/lab/storage"
            path = Path(tmp) / "sim.json"
            path.write_text('{"prices":[100,300],"eta_c":0.9}')
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(
                    main(["storage-sim", "--input", str(path), "--json"]), 0
                )
            self.assertEqual(
                c.post(url, content=path.read_bytes()).json(),
                json.loads(out.getvalue()),
            )
            r = c.post(url, json={"prices": [0], "terminal_mwh": 2})
            self.assertEqual(r.status_code, 422)
            self.assertEqual(r.json()["error"]["code"], "INFEASIBLE_STORAGE")
