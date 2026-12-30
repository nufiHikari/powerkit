"""用小规模穷举校验最优性，另查跨日能量、账期和数据源选择。"""

import itertools
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pandas as pd

from powerkit.datasource.features import export_pyomo_arbitrage_script
from powerkit.datasource.store import MarketDataStore
from powerkit.engine.storage_dispatch import simulate_storage
from powerkit.models import PowerInputError
from powerkit.quant import analyze_storage_economics, analyze_storage_from_store

D = Decimal


def study(**kw):
    return analyze_storage_economics(
        {
            "prices": [100, 300] * 24,
            "dt_hours": "1",
            "eta_c": 1,
            "eta_d": 1,
            "energy_step_mwh": "0.5",
            **kw,
        }
    )


def stored_frame():
    ts = pd.date_range("2026-10-01", periods=48, freq="h")
    return pd.DataFrame(
        {
            "timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "trade_date": ts.strftime("%Y-%m-%d"),
            "point_id": ts.hour * 4 + 1,
            "province": "SD",
            "source_id": "first",
            "rt_price": [50, 800] * 24,
            "da_price": [40, 900] * 24,
            "price_gap": [10, -100] * 24,
            "total_load": 1000,
            "net_load": 800,
            "is_negative": 0,
        }
    )


class StorageDispatchAuditTests(unittest.TestCase):
    def test_loss_days_and_drawdown_use_unrounded_closed_day_cash_flows(self):
        # 每天在 100 元买入 1 MWh，预测出售价为 200 元，实际售价不同。
        def replay(sales, **options):
            return study(
                prices=[price for sale in sales for price in [100] + [sale] * 23],
                forecast_prices=([100] + [200] * 23) * len(sales),
                energy_max_mwh=1,
                **options,
            )

        report = replay([120, 50, 70, 200, 60], start_date="2026-11-01")
        self.assertEqual(
            report["daily_risk"],
            {
                "loss_days": 3,
                "longest_loss_streak": 2,
                "worst_day": "2026-11-02",
                "worst_day_arbitrage_cny": "-50.00",
                "max_drawdown_cny": "80.00",
                "drawdown_start": "2026-11-01",
                "drawdown_end": "2026-11-03",
            },
        )
        rows = report["daily_breakdown"]
        self.assertEqual([r["drawdown_cny"] for r in rows], ["0.00", "50.00", "80.00", "0.00", "40.00"])
        self.assertEqual(rows[-1]["cumulative_arbitrage_cny"], "0.00")
        small = replay(["99.996"] * 3)
        self.assertTrue(
            all(r["loss_day"] and r["ex_ante_net_cny"] == "0.00" for r in small["daily_breakdown"])
        )
        self.assertEqual(small["daily_risk"]["max_drawdown_cny"], "0.01")
        self.assertEqual(small["daily_risk"]["drawdown_start"], "期初")
        self.assertEqual(small["daily_risk"]["drawdown_end"], "第 3 天")
        self.assertIsNone(replay([120, 150])["daily_risk"]["drawdown_start"])

    def test_daily_risk_not_inferred_from_hindsight_or_unequal_horizons(self):
        self.assertIsNone(study()["daily_risk"])
        for overrides in (
            {"mode": "horizon"},
            {"initial_mwh": 1, "terminal_mwh": 0},
            {"prices": [1] * 25},
        ):
            forecasts = [200] * len(overrides.get("prices", [0] * 48))
            report = study(forecast_prices=forecasts, **overrides)
            self.assertIsNone(report["daily_risk"])
            self.assertTrue(all("drawdown_cny" not in row for row in report["daily_breakdown"]))

    def test_decimal_prices_and_wear_resolve_small_spreads_and_ties(self):
        for prices, expected in (
            (["-1", "-0.999998"], "0.000001"),
            (["100", "100.000001"], "0"),
            (["0.000001", "0.000003"], "0.000001"),
            (["0", "0.000000"], "0"),
        ):
            with self.subTest(prices=prices):
                result = simulate_storage(
                    {
                        "prices": prices,
                        "forecast_prices": prices,
                        "energy_step_mwh": "0.01",
                        "wear_cost": "0.000001",
                    }
                )["strategies"]
                for name in ("ex_ante_plan", "hindsight_upper_bound"):
                    self.assertEqual(result[name]["net_revenue"], expected)
                    self.assertEqual(
                        result[name]["periods"][0]["charge_mw"], "1" if expected != "0" else "0"
                    )

    def test_equal_to_exhaustive_paths_including_negative_prices(self):
        for prices in itertools.product((-60, 0, 200), repeat=4):
            # 每步最多充 1 个内部单位、放 2 个，充/放电效率分别为 1/2 和 4/5。
            scores = []
            for mid in itertools.product(range(4), repeat=3):
                path = (1, *mid, 1)
                deltas = [b - a for a, b in zip(path, path[1:])]
                if all(-2 <= k <= 1 for k in deltas):
                    score = sum(
                        -2 * k * price if k > 0 else -D("0.8") * k * (price - 10)
                        for k, price in zip(deltas, prices)
                    )
                    scores.append((score, -sum(map(abs, deltas))))
            best = simulate_storage(
                {
                    "prices": list(prices),
                    "power_mw": 2,
                    "eta_c": "0.5",
                    "eta_d": "0.8",
                    "energy_step_mwh": 1,
                    "energy_max_mwh": 3,
                    "initial_mwh": 1,
                    "wear_cost": 10,
                }
            )["strategies"]["hindsight_upper_bound"]
            soc = [1] + [int(r["soc_mwh"]) for r in best["periods"]]
            throughput = sum(abs(b - a) for a, b in zip(soc, soc[1:]))
            self.assertEqual((D(best["net_revenue"]), -throughput), max(scores))

    def test_daily_terminal_and_incomplete_horizon(self):
        report = study(initial_mwh=1, terminal_mwh=0, include_periods=True)
        for strategy in report["strategies"].values():
            self.assertEqual(D(strategy["discharged_mwh"]) - D(strategy["charged_mwh"]), 1)
            self.assertEqual(strategy["periods"][23]["soc_mwh"], "1")
            self.assertEqual(strategy["periods"][-1]["soc_mwh"], "0")
            self.assertIsNone(strategy["annualized_net_cny"])
            self.assertIsNone(strategy["realized_rte"])
        self.assertIsNone(study(prices=[10, 100])["strategies"]["ex_ante_plan"]["simple_payback_years"])

    def test_demand_cost_charging_can_increase_peak(self):
        result = study(baseline_load_mw=[10, 5] * 24, demand_charge_cny_per_kw_month=30)
        plan = result["strategies"]["ex_ante_plan"]
        self.assertEqual(plan["demand_shaving_cny"], "-2000.00")
        self.assertEqual(plan["peak_reduction_mw"], "-1")
        self.assertEqual(plan["net_profit_cny"], "2800.00")

    def test_demand_is_monthly_and_counts_auxiliary_load(self):
        report = study(
            start_date="2026-01-31",
            baseline_load_mw=[10, 4] * 12 + [2, 8] * 12,
            demand_charge_cny_per_kw_month=31,
            auxiliary_loss_mw="0.1",
            aux_tariff_cny_per_mwh=0,
        )
        plan = report["strategies"]["ex_ante_plan"]
        self.assertEqual([m["period"] for m in plan["demand_periods"]], ["2026-01", "2026-02"])
        self.assertEqual(plan["demand_shaving_cny"], "-103.57")
        self.assertEqual(plan["aux_cost_cny"], "0.00")

    def test_recurring_wear_and_explicit_wear_with_om(self):
        report = study(capex_cny_per_kwh=999, cycle_life=7000)
        self.assertEqual(report["assumptions"]["effective_wear_cost_cny_per_mwh"], "85.62857143")
        report = study(wear_cost="190", om_var_cny_per_mwh=11)
        self.assertEqual(report["strategies"]["ex_ante_plan"]["discharged_mwh"], "0")
        self.assertIn("事后上限", report["warnings"][0])

    def test_bad_assumptions_have_domain_errors(self):
        for kw in (
            {"replacement_fraction": 2},
            {"vat_rate": -1},
            {"mode": []},
            {"dt_hours": "0.7"},
            {"demand_charge_cny_per_kw_month": 1},
            {"om_var_cny_per_mwh": -1},
            {"dt_hours": "1e999999"},
            {"include_periods": "false"},
            {"power_mw": 0},
            {"price": [1, 2]},
            {"energy_step_mwh": -1},
        ):
            with self.subTest(kw=kw), self.assertRaises(PowerInputError):
                study(**kw)

    def test_hourly_auto_detect_and_no_silent_fallback(self):
        with tempfile.TemporaryDirectory() as home:
            store = MarketDataStore(Path(home) / "data.sqlite3")
            df = stored_frame()
            store.upsert_spot_prices(df)
            args = store, "山东", "2026-10-01", "2026-10-02"
            result = analyze_storage_from_store(*args)
            self.assertEqual(result["assumptions"]["dt_hours"], "1")
            self.assertEqual(result["spread_stats"]["total_hours"], 48)
            with self.assertRaises(PowerInputError):
                analyze_storage_from_store(*args, dt_hours="0.25")
            with self.assertRaises(PowerInputError):
                analyze_storage_from_store(*args, forecast_col="absent")
            with self.assertRaises(PowerInputError):
                analyze_storage_from_store(*args, prices=[100])
            df.loc[0, "da_price"] = None
            df["source_id"] = "other"
            store.upsert_spot_prices(df)
            with self.assertRaisesRegex(PowerInputError, "source_id"):
                analyze_storage_from_store(*args)
            with self.assertRaisesRegex(PowerInputError, "da_price"):
                analyze_storage_from_store(*args, source_id="other")
            selected = analyze_storage_from_store(*args, source_id="other", forecast_col=None)
            self.assertEqual(selected["forecast_mode"], "perfect_proxy")
            self.assertEqual(selected["source"]["source_id"], "other")
            with self.assertRaisesRegex(PowerInputError, "仅覆盖"):
                analyze_storage_from_store(store, "SD", args[2], "2026-10-03", source_id="first")

    def test_pyomo_has_direction_constraint_and_rejects_invalid_params(self):
        frame = pd.DataFrame({"rt_price": [-100]})
        script = export_pyomo_arbitrage_script(frame)
        compile(script, "storage.py", "exec")
        self.assertIn("pyo.Binary", script)
        self.assertIn("1 - m.charging[t]", script)
        for kw in ({"eta_d": 0}, {"initial_mwh": 10}, {"wear_cost": float("nan")}):
            with self.assertRaises(ValueError):
                export_pyomo_arbitrage_script(frame, **kw)
