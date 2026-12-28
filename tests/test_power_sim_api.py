from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from powerkit.models import PowerInputError, PowerStorageBusyError
from powerkit.settings import Settings
from powerkit.sim_scenarios import PERIODS, SIM_NOTICE, get_scenario
from powerkit.sim_service import SimulationService
from powerkit.storage import PowerStorage
from powerkit.web import create_app

REPO = Path(__file__).resolve().parents[1]
SIM = "/api/v1/sim"

POWER_DEMO_UNITS: dict[str, Any] = {
    "units": [
        {
            "asset_id": "coal_1",
            "segments": [
                {"start_mw": "0", "end_mw": "150", "price_yuan_mwh": "240"},
                {"start_mw": "150", "end_mw": "300", "price_yuan_mwh": "300"},
            ],
        },
        {
            "asset_id": "wind_1",
            "segments": [
                {"start_mw": "0", "end_mw": "100", "price_yuan_mwh": "0"},
            ],
        },
    ]
}


def _seller_da_payload(node_count: int = 2) -> dict[str, Any]:
    sc = get_scenario("monthly_2026_01", node_count=node_count)
    return {
        "customers": [
            {
                "asset_id": c["asset_id"],
                "load_96_mw": list(c["typical_load_96_mw"]),
            }
            for c in sc["roles"]["seller"]["assets"]
        ]
    }


class SimApiTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="power-sim-api-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "power-home"
        self.app = create_app(Settings(home=self.home))
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def check(
        self,
        response,
        status: int,
        code: str | None = None,
    ) -> dict[str, Any]:
        self.assertEqual(response.status_code, status, response.text[:500])
        data = response.json()
        if status >= 400:
            self.assertIn("error", data)
            self.assertIn("details", data["error"])
            if code is not None:
                self.assertEqual(data["error"]["code"], code)
        return data

    def create_session(
        self,
        role: str = "power",
        scenario_id: str = "monthly_2026_01",
        node_count: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"scenario_id": scenario_id, "role": role}
        if node_count is not None:
            body["node_count"] = node_count
        return self.check(
            self.client.post(f"{SIM}/sessions", json=body),
            201,
        )

    def test_routes_scenarios_lazy_db_and_node_count_validation(self) -> None:
        route_paths = {route.path for route in self.app.routes}
        expected_routes = {
            "/api/v1/sim/scenarios",
            "/api/v1/sim/sessions",
            "/api/v1/sim/sessions/{session_id}",
            "/api/v1/sim/sessions/{session_id}/assets",
            "/api/v1/sim/sessions/{session_id}/market",
            "/api/v1/sim/sessions/{session_id}/central",
            "/api/v1/sim/sessions/{session_id}/central/bids",
            "/api/v1/sim/sessions/{session_id}/central/bids/{bid_id}/cancel",
            "/api/v1/sim/sessions/{session_id}/central/clear",
            "/api/v1/sim/sessions/{session_id}/rolling",
            "/api/v1/sim/sessions/{session_id}/rolling/orders",
            "/api/v1/sim/sessions/{session_id}/rolling/orders/{order_id}/cancel",
            "/api/v1/sim/sessions/{session_id}/rolling/tick",
            "/api/v1/sim/sessions/{session_id}/rolling/close",
            "/api/v1/sim/sessions/{session_id}/day-ahead",
            "/api/v1/sim/sessions/{session_id}/day-ahead/submit",
            "/api/v1/sim/sessions/{session_id}/day-ahead/clear",
            "/api/v1/sim/sessions/{session_id}/settlement",
            "/api/v1/sim/sessions/{session_id}/settlement/calculate",
        }
        self.assertTrue(expected_routes.issubset(route_paths))

        # DB must not exist before or after GET /api/v1/sim/scenarios
        self.assertFalse((self.home / "power.sqlite3").exists())
        scenarios = self.check(self.client.get(f"{SIM}/scenarios"), 200)
        self.assertEqual(scenarios["total"], 1)
        sc = scenarios["items"][0]
        self.assertEqual(sc["scenario_id"], "monthly_2026_01")
        self.assertEqual(sc["version"], "2.0")
        self.assertEqual((sc["min_nodes"], sc["max_nodes"], sc["default_nodes"]), (1, 5, 2))
        self.assertEqual([r["role"] for r in sc["roles"]], ["power", "seller"])
        self.assertFalse((self.home / "power.sqlite3").exists())

        # Create sessions with default node_count=2, node_count=1, and node_count=5
        s1 = self.create_session("power")
        self.assertTrue(s1["session_id"].startswith("sim_"))
        self.assertEqual(s1["attempt_no"], 1)
        self.assertEqual(s1["node_count"], 2)
        self.assertEqual(s1["node_ids"], ["A", "B"])
        self.assertEqual(s1["role"], "power")
        self.assertEqual(s1["status"], "in_progress")
        self.assertIs(s1["readonly"], False)
        self.assertEqual(s1["current_stage"], "central")
        self.assertFalse(s1["settlement_ready"])
        self.assertEqual(s1["notice"], SIM_NOTICE)

        s2 = self.create_session("power", node_count=1)
        self.assertEqual(s2["attempt_no"], 2)
        self.assertEqual(s2["node_count"], 1)
        self.assertEqual(s2["node_ids"], ["A"])

        s3 = self.create_session("seller", node_count=5)
        self.assertEqual(s3["attempt_no"], 3)
        self.assertEqual(s3["node_count"], 5)
        self.assertEqual(s3["node_ids"], ["A", "B", "C", "D", "E"])

        # Verify _load reconstructs scenario with persisted node_count
        m5 = self.check(self.client.get(f"{SIM}/sessions/{s3['session_id']}/market"), 200)
        self.assertEqual(m5["node_count"], 5)
        self.assertEqual(len(m5["line_limits"]), 4)
        self.assertEqual(m5["intervals"], 96)

        listed = self.check(self.client.get(f"{SIM}/sessions"), 200)
        self.assertEqual(listed["total"], 3)
        self.assertEqual([item["attempt_no"] for item in listed["items"]], [3, 2, 1])
        self.assertEqual([item["node_count"] for item in listed["items"]], [5, 1, 2])

        # Invalid node_count types and out-of-range values
        for bad_nc in (0, 6, -1, True, False, "2", 2.5, None):
            self.check(
                self.client.post(
                    f"{SIM}/sessions",
                    json={
                        "scenario_id": "monthly_2026_01",
                        "role": "power",
                        "node_count": bad_nc,
                    },
                ),
                422,
                "INVALID_PARAMS",
            )

        # Validation & security checks
        self.check(
            self.client.post(
                f"{SIM}/sessions",
                json={"scenario_id": "monthly_2026_01", "role": "grid"},
            ),
            422,
            "INVALID_PARAMS",
        )
        self.check(
            self.client.post(
                f"{SIM}/sessions",
                json={"scenario_id": 123, "role": "power"},
            ),
            422,
            "INVALID_PARAMS",
        )
        self.check(
            self.client.post(
                f"{SIM}/sessions",
                json={"scenario_id": "unknown_scenario", "role": "power"},
            ),
            404,
            "NOT_FOUND",
        )
        self.check(self.client.get(f"{SIM}/sessions/sim_unknown"), 404, "NOT_FOUND")
        self.check(
            self.client.post(
                f"{SIM}/sessions",
                json={
                    "scenario_id": "monthly_2026_01",
                    "role": "power",
                    "extra": True,
                },
            ),
            422,
            "INVALID_PARAMS",
        )
        for headers in (
            {"Origin": "http://evil.example"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.check(
                self.client.post(
                    f"{SIM}/sessions",
                    headers=headers,
                    json={"scenario_id": "monthly_2026_01", "role": "power"},
                ),
                403,
                "FORBIDDEN_ORIGIN",
            )
            self.check(
                self.client.get(f"{SIM}/scenarios", headers=headers),
                403,
                "FORBIDDEN_ORIGIN",
            )
            self.check(
                self.client.post(
                    f"{SIM}/sessions/{s1['session_id']}/rolling/tick",
                    headers=headers,
                    json={},
                ),
                403,
                "FORBIDDEN_ORIGIN",
            )
            self.check(
                self.client.post(
                    f"{SIM}/sessions/{s1['session_id']}/settlement/calculate",
                    headers=headers,
                    json={},
                ),
                403,
                "FORBIDDEN_ORIGIN",
            )

    def test_power_full_http_flow_v2(self) -> None:
        sess = self.create_session("power", node_count=2)
        sid = sess["session_id"]
        base = f"{SIM}/sessions/{sid}"

        assets = self.check(self.client.get(f"{base}/assets"), 200)
        self.assertEqual(assets["session_id"], sid)
        self.assertEqual(assets["node_count"], 2)
        self.assertEqual(assets["monthly_quota_mwh"], "95000")
        self.assertEqual(assets["total_capacity_mw"], "400")
        self.assertEqual(assets["notice"], SIM_NOTICE)

        market = self.check(self.client.get(f"{base}/market"), 200)
        self.assertEqual(market["session_id"], sid)
        self.assertEqual(market["intervals"], 96)
        self.assertEqual(len(market["price_forecast_96"]), 96)
        self.assertNotIn("rt_price_96", market)

        central0 = self.check(self.client.get(f"{base}/central"), 200)
        self.assertEqual(central0["quota"]["available_mwh"], "95000")
        self.assertEqual(central0["max_segments_per_asset_period"], 3)

        # Place & cancel a bid, then place multi-period 3-segment power demo bids
        temp_bid = self.check(
            self.client.post(
                f"{base}/central/bids",
                json={
                    "asset_id": "coal_1",
                    "period": "peak",
                    "segment": 1,
                    "quantity_mwh": 1000,
                    "price_yuan_mwh": 310,
                },
            ),
            200,
        )
        bid_to_cancel = temp_bid["records"]["declarations"][0]["bid_id"]
        cancelled = self.check(
            self.client.post(f"{base}/central/bids/{bid_to_cancel}/cancel"),
            200,
        )
        self.assertEqual(cancelled["quota"]["available_mwh"], "95000")
        self.assertEqual(len(cancelled["records"]["cancellations"]), 1)

        shifts = {"peak": 60, "flat": 0, "valley": -70}
        for aid, base_q in (("coal_1", 2000), ("wind_1", 400)):
            for p in PERIODS:
                for seg, pr in enumerate((250, 290, 330), start=1):
                    self.check(
                        self.client.post(
                            f"{base}/central/bids",
                            json={
                                "asset_id": aid,
                                "period": p,
                                "segment": seg,
                                "quantity_mwh": base_q,
                                "price_yuan_mwh": str(pr + shifts[p]),
                            },
                        ),
                        200,
                    )

        cleared_c = self.check(self.client.post(f"{base}/central/clear"), 200)
        self.assertEqual(cleared_c["result"]["own"]["filled_mwh"], "14400")
        for p in PERIODS:
            self.assertGreater(
                Decimal(cleared_c["result"]["periods"][p]["own"]["filled_mwh"]),
                Decimal(0),
            )

        after_c = self.check(self.client.get(base), 200)
        self.assertEqual(after_c["current_stage"], "rolling")

        # Rolling stage: multi-period orders + 3 ticks + close
        self.check(
            self.client.post(
                f"{base}/rolling/orders",
                json={
                    "asset_id": "coal_1",
                    "period": "peak",
                    "direction": "sell",
                    "quantity_mwh": "1500",
                    "price_yuan_mwh": "375",
                },
            ),
            200,
        )
        self.check(
            self.client.post(
                f"{base}/rolling/orders",
                json={
                    "asset_id": "coal_1",
                    "period": "flat",
                    "direction": "sell",
                    "quantity_mwh": "1500",
                    "price_yuan_mwh": "315",
                },
            ),
            200,
        )
        self.check(
            self.client.post(
                f"{base}/rolling/orders",
                json={
                    "asset_id": "wind_1",
                    "period": "valley",
                    "direction": "sell",
                    "quantity_mwh": "800",
                    "price_yuan_mwh": "245",
                },
            ),
            200,
        )
        for expected_step in (1, 2, 3):
            ticked = self.check(self.client.post(f"{base}/rolling/tick", json={}), 200)
            self.assertEqual(ticked["step"], expected_step)

        roll_close = self.check(self.client.post(f"{base}/rolling/close"), 200)
        self.assertTrue(roll_close["result"]["closed"])
        self.assertEqual(roll_close["result"]["final_step"], 3)
        self.assertEqual(roll_close["result"]["own"]["filled_mwh"], "3800")
        self.assertEqual(roll_close["result"]["contract"]["quantity_mwh"], "18200")
        self.assertEqual(roll_close["result"]["contract"]["amount_yuan"], "5522000")

        # Day-ahead stage
        da0 = self.check(self.client.get(f"{base}/day-ahead"), 200)
        self.assertEqual(da0["status"], "open")
        self.assertEqual(da0["requirements"]["intervals"], 96)
        self.assertEqual(len(da0["requirements"]["units"]), 2)

        da_sub = self.check(
            self.client.post(f"{base}/day-ahead/submit", json=POWER_DEMO_UNITS),
            200,
        )
        self.assertIsNotNone(da_sub["submission"])

        da_clear = self.check(self.client.post(f"{base}/day-ahead/clear"), 200)
        da_res = da_clear["result"]
        self.assertEqual(da_res["intervals"], 96)
        self.assertEqual(len(da_res["rows"]), 96)
        self.assertEqual(da_res["summary"]["player"]["total_award_mwh"], "2638")
        self.assertEqual(da_res["summary"]["shortage_mwh"], "0")
        self.assertEqual(
            da_res["summary"]["avg_prices_yuan_mwh"], {"A": "240", "B": "140"}
        )

        # Settlement GET and POST /settlement/calculate
        settle_get = self.check(self.client.get(f"{base}/settlement"), 200)
        settle_calc = self.check(
            self.client.post(f"{base}/settlement/calculate", json={}),
            200,
        )
        self.assertEqual(settle_get, settle_calc)
        self.assertEqual(settle_calc["profit_yuan"], "9522295.06")
        self.assertEqual(settle_calc["revenue_yuan"], "18613834.97")
        self.assertEqual(settle_calc["cost_yuan"], "9091539.91")
        self.assertEqual(settle_calc["unit_profit_yuan_mwh"], "114.92")
        self.assertEqual(settle_calc["total_actual_mwh"], "82863")
        self.assertEqual(settle_calc["components"]["no_load_cost_yuan"], "1785600.00")
        self.assertEqual(len(settle_calc["reports"]["hourly"]), 96)

        final_sess = self.check(self.client.get(base), 200)
        self.assertEqual(final_sess["status"], "completed")
        self.assertIs(final_sess["readonly"], True)
        self.assertIs(final_sess["settlement_ready"], True)
        self.assertIsNone(final_sess["current_stage"])

        # Completed session rejects stage mutations with 409 STAGE_LOCKED
        self.check(
            self.client.post(f"{base}/rolling/tick", json={}),
            409,
            "STAGE_LOCKED",
        )
        self.check(
            self.client.post(f"{base}/day-ahead/submit", json=POWER_DEMO_UNITS),
            409,
            "STAGE_LOCKED",
        )

    def test_seller_full_http_and_service_demo_flow_multi_node(self) -> None:
        sess = self.create_session("seller", node_count=3)
        sid = sess["session_id"]
        base = f"{SIM}/sessions/{sid}"

        shifts = {"peak": 60, "flat": 0, "valley": -70}
        for aid, base_q in (("user_a", 200), ("user_b", 120), ("user_c", 80)):
            for p in PERIODS:
                for seg, pr in enumerate((360, 335, 310), start=1):
                    self.check(
                        self.client.post(
                            f"{base}/central/bids",
                            json={
                                "asset_id": aid,
                                "period": p,
                                "segment": seg,
                                "quantity_mwh": str(base_q),
                                "price_yuan_mwh": pr + shifts[p],
                            },
                        ),
                        200,
                    )
        self.check(self.client.post(f"{base}/central/clear"), 200)

        # Place resting rolling buy order, cancel it, then place demo orders + 3 ticks + close
        resting = self.check(
            self.client.post(
                f"{base}/rolling/orders",
                json={
                    "asset_id": "user_a",
                    "period": "flat",
                    "direction": "buy",
                    "quantity_mwh": "200",
                    "price_yuan_mwh": "280",
                },
            ),
            200,
        )
        resting_oid = resting["records"]["declarations"][0]["order_id"]
        after_cancel = self.check(
            self.client.post(f"{base}/rolling/orders/{resting_oid}/cancel"),
            200,
        )
        self.assertEqual(after_cancel["records"]["declarations"][0]["status"], "cancelled")

        for aid, p, q, pr in (
            ("user_a", "peak", 300, 395),
            ("user_b", "flat", 200, 335),
            ("user_c", "valley", 150, 265),
        ):
            self.check(
                self.client.post(
                    f"{base}/rolling/orders",
                    json={
                        "asset_id": aid,
                        "period": p,
                        "direction": "buy",
                        "quantity_mwh": q,
                        "price_yuan_mwh": pr,
                    },
                ),
                200,
            )
        for _ in range(3):
            self.check(self.client.post(f"{base}/rolling/tick"), 200)
        closed = self.check(self.client.post(f"{base}/rolling/close"), 200)
        self.assertEqual(closed["result"]["contract"]["quantity_mwh"], "3050")
        self.assertEqual(closed["result"]["contract"]["amount_yuan"], "994000")

        self.check(
            self.client.post(
                f"{base}/day-ahead/submit",
                json=_seller_da_payload(node_count=3),
            ),
            200,
        )
        self.check(self.client.post(f"{base}/day-ahead/clear"), 200)

        settle = self.check(self.client.get(f"{base}/settlement"), 200)
        self.assertEqual(settle["node_count"], 3)
        self.assertEqual(settle["total_actual_mwh"], "9300")
        self.assertEqual(settle["components"]["retail_income_yuan"], "3906000.00")
        self.assertEqual(settle["components"]["delivery_income_yuan"], "465000.00")
        self.assertEqual(settle["components"]["delivery_cost_yuan"], "465000.00")
        self.assertEqual(settle["revenue_yuan"], "4371000.00")
        self.assertEqual(settle["profit_yuan"], "1018562.50")

        # Verify SimulationService.run_demo across roles and node_count
        svc = SimulationService(settings=Settings(home=self.home))
        demo_seller_2 = svc.run_demo("seller", node_count=2)
        self.assertEqual(demo_seller_2["role"], "seller")
        self.assertEqual(demo_seller_2["node_count"], 2)
        self.assertEqual(demo_seller_2["settlement"]["profit_yuan"], "949708.33")
        self.assertEqual(demo_seller_2["session"]["attempt_no"], 2)

        demo_power_5 = svc.run_demo("power", node_count=5)
        self.assertEqual(demo_power_5["node_count"], 5)
        self.assertEqual(demo_power_5["settlement"]["profit_yuan"], "7365870.71")

        for bad_role in ("invalid", "", None):
            with self.assertRaises(PowerInputError):
                svc.run_demo(bad_role)  # type: ignore[arg-type]
        for bad_nc in (0, 6, True, "2"):
            with self.assertRaises(PowerInputError):
                svc.run_demo("power", node_count=bad_nc)  # type: ignore[arg-type]

    def test_error_paths_float_rejections_and_unknown_sessions(self) -> None:
        sess = self.create_session("power")
        sid = sess["session_id"]
        base = f"{SIM}/sessions/{sid}"

        # Reject floats, bools, bad segment types, and legacy/extra keys on central/bids
        for bad_bid in (
            {"quantity_mwh": "1000", "price_yuan_mwh": "240"},
            {"asset_id": "coal_1", "period": "peak", "segment": "1", "quantity_mwh": "100", "price_yuan_mwh": "240"},
            {"asset_id": "coal_1", "period": "peak", "segment": 1.5, "quantity_mwh": "100", "price_yuan_mwh": "240"},
            {"asset_id": "coal_1", "period": "peak", "segment": True, "quantity_mwh": "100", "price_yuan_mwh": "240"},
            {"asset_id": "coal_1", "period": "peak", "segment": 1, "quantity_mwh": 100.5, "price_yuan_mwh": "240"},
            {"asset_id": "coal_1", "period": "peak", "segment": 1, "quantity_mwh": "100", "price_yuan_mwh": 240.5},
            {"asset_id": "coal_1", "period": "peak", "segment": 1, "quantity_mwh": True, "price_yuan_mwh": "240"},
            {"asset_id": "coal_1", "period": "peak", "segment": 1, "quantity_mwh": "100", "price_yuan_mwh": "240", "extra": 1},
        ):
            self.check(
                self.client.post(f"{base}/central/bids", json=bad_bid),
                422,
                "INVALID_PARAMS",
            )

        # Rolling, tick & settlement locked before central cleared
        self.check(
            self.client.post(
                f"{base}/rolling/orders",
                json={
                    "asset_id": "coal_1",
                    "period": "peak",
                    "direction": "sell",
                    "quantity_mwh": "1000",
                    "price_yuan_mwh": "280",
                },
            ),
            409,
            "STAGE_LOCKED",
        )
        self.check(
            self.client.post(f"{base}/rolling/tick", json={}),
            409,
            "STAGE_LOCKED",
        )
        self.check(
            self.client.get(f"{base}/settlement"),
            409,
            "SETTLEMENT_NOT_READY",
        )
        self.check(
            self.client.post(f"{base}/settlement/calculate", json={}),
            409,
            "SETTLEMENT_NOT_READY",
        )

        # Extra body fields rejected on body-less POST routes
        self.check(
            self.client.post(f"{base}/rolling/tick", json={"extra": 1}),
            422,
            "INVALID_PARAMS",
        )
        self.check(
            self.client.post(f"{base}/settlement/calculate", json={"extra": 1}),
            422,
            "INVALID_PARAMS",
        )

        # Central clear without active player bids -> 422 NO_BIDS
        self.check(self.client.post(f"{base}/central/clear"), 422, "NO_BIDS")

        # Cancel nonexistent or NPC bid -> 404 NOT_FOUND
        self.check(
            self.client.post(f"{base}/central/bids/bid-000001/cancel"),
            404,
            "NOT_FOUND",
        )

        # Clear central, then duplicate clear -> 409 STAGE_LOCKED
        self.check(
            self.client.post(
                f"{base}/central/bids",
                json={
                    "asset_id": "coal_1",
                    "period": "peak",
                    "segment": 1,
                    "quantity_mwh": "5000",
                    "price_yuan_mwh": "310",
                },
            ),
            200,
        )
        self.check(self.client.post(f"{base}/central/clear"), 200)
        self.check(self.client.post(f"{base}/central/clear"), 409, "STAGE_LOCKED")

        # Reject floats and legacy fields on rolling/orders
        for bad_roll, exp_code in (
            ({"direction": "sell", "quantity_mwh": "100", "price_yuan_mwh": "300"}, "INVALID_PARAMS"),
            (
                {
                    "asset_id": "coal_1",
                    "period": "peak",
                    "direction": "sell",
                    "quantity_mwh": 100.5,
                    "price_yuan_mwh": "300",
                },
                "INVALID_PARAMS",
            ),
            (
                {
                    "asset_id": "coal_1",
                    "period": "peak",
                    "direction": "hold",
                    "quantity_mwh": "100",
                    "price_yuan_mwh": "300",
                },
                "INVALID_DIRECTION",
            ),
        ):
            self.check(
                self.client.post(f"{base}/rolling/orders", json=bad_roll),
                422,
                exp_code,
            )

        # Cancel nonexistent / NPC rolling order -> 404 NOT_FOUND
        self.check(
            self.client.post(f"{base}/rolling/orders/order-000050/cancel"),
            404,
            "NOT_FOUND",
        )

        # Advance rolling to day-ahead
        self.check(
            self.client.post(
                f"{base}/rolling/orders",
                json={
                    "asset_id": "coal_1",
                    "period": "peak",
                    "direction": "sell",
                    "quantity_mwh": "1000",
                    "price_yuan_mwh": "375",
                },
            ),
            200,
        )
        self.check(self.client.post(f"{base}/rolling/close"), 200)

        # Day-ahead clear without submission -> 422 NO_SUBMISSION
        self.check(self.client.post(f"{base}/day-ahead/clear"), 422, "NO_SUBMISSION")

        # Legacy load_24h_mw key or float segment values rejected; state remains unmutated
        self.check(
            self.client.post(f"{base}/day-ahead/submit", json={"load_24h_mw": ["10"] * 24}),
            422,
            "INVALID_PARAMS",
        )
        bad_float_units = json.loads(json.dumps(POWER_DEMO_UNITS))
        bad_float_units["units"][0]["segments"][0]["price_yuan_mwh"] = 240.5
        self.check(
            self.client.post(f"{base}/day-ahead/submit", json=bad_float_units),
            422,
            "INVALID_SEGMENTS",
        )
        da_after_bad = self.check(self.client.get(f"{base}/day-ahead"), 200)
        self.assertIsNone(da_after_bad["submission"])

        # GET with unknown query parameters -> 422 INVALID_PARAMS
        for get_url in (
            f"{SIM}/scenarios?x=1",
            f"{SIM}/sessions?x=1",
            f"{base}?x=1",
            f"{base}/assets?x=1",
            f"{base}/market?x=1",
            f"{base}/central?x=1",
            f"{base}/rolling?x=1",
            f"{base}/day-ahead?x=1",
            f"{base}/settlement?x=1",
        ):
            self.check(self.client.get(get_url), 422, "INVALID_PARAMS")

        # Unknown session across all GET and POST sub-paths -> 404 NOT_FOUND
        missing = f"{SIM}/sessions/sim_missing"
        for get_url in (
            missing,
            f"{missing}/assets",
            f"{missing}/market",
            f"{missing}/central",
            f"{missing}/rolling",
            f"{missing}/day-ahead",
            f"{missing}/settlement",
        ):
            self.check(self.client.get(get_url), 404, "NOT_FOUND")

        for post_url, payload in (
            (
                f"{missing}/central/bids",
                {
                    "asset_id": "coal_1",
                    "period": "peak",
                    "segment": 1,
                    "quantity_mwh": "100",
                    "price_yuan_mwh": "200",
                },
            ),
            (f"{missing}/central/bids/bid-000099/cancel", {}),
            (f"{missing}/central/clear", {}),
            (
                f"{missing}/rolling/orders",
                {
                    "asset_id": "coal_1",
                    "period": "peak",
                    "direction": "sell",
                    "quantity_mwh": "100",
                    "price_yuan_mwh": "200",
                },
            ),
            (f"{missing}/rolling/orders/order-000099/cancel", {}),
            (f"{missing}/rolling/tick", {}),
            (f"{missing}/rolling/close", {}),
            (f"{missing}/day-ahead/submit", POWER_DEMO_UNITS),
            (f"{missing}/day-ahead/clear", {}),
            (f"{missing}/settlement/calculate", {}),
        ):
            self.check(self.client.post(post_url, json=payload), 404, "NOT_FOUND")

    def test_persistence_across_restart_and_schema_v3(self) -> None:
        svc = SimulationService(settings=Settings(home=self.home))
        demo = svc.run_demo("power", node_count=4)
        sid = demo["session_id"]

        self.client.close()
        with TestClient(create_app(Settings(home=self.home))) as restarted:
            sess = self.check(restarted.get(f"{SIM}/sessions/{sid}"), 200)
            self.assertEqual(sess["status"], "completed")
            self.assertIs(sess["readonly"], True)
            self.assertEqual(sess["node_count"], 4)
            self.assertEqual(sess["node_ids"], ["A", "B", "C", "D"])
            self.assertEqual(sess["attempt_no"], 1)
            self.assertIs(sess["settlement_ready"], True)
            self.assertEqual(sess["contract"]["quantity_mwh"], "18200")

            settle = self.check(restarted.get(f"{SIM}/sessions/{sid}/settlement"), 200)
            self.assertEqual(settle["node_count"], 4)
            self.assertEqual(settle["profit_yuan"], "8112957.35")

            next_sess = self.check(
                restarted.post(
                    f"{SIM}/sessions",
                    json={
                        "scenario_id": "monthly_2026_01",
                        "role": "seller",
                        "node_count": 3,
                    },
                ),
                201,
            )
            self.assertEqual(next_sess["attempt_no"], 2)
            self.assertEqual(next_sess["node_count"], 3)

        db_path = self.home / "power.sqlite3"
        self.assertTrue(db_path.exists())
        with closing(sqlite3.connect(db_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
            objects = {
                (row[0], row[1])
                for row in conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                )
            }
            self.assertIn(("table", "sim_sessions"), objects)
            self.assertIn(("index", "idx_sim_sessions_scenario"), objects)
            self.assertIn(("index", "idx_sim_sessions_created"), objects)


class SimCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="power-sim-cli-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.user_home = self.root / "user-home"
        self.user_home.mkdir()
        self.power_home = self.root / "power-home"
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.user_home),
            "POWER_HOME": str(self.power_home),
            "PYTHONPATH": str(REPO),
            "PYTHONNOUSERSITE": "1",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "powerkit.cli", *args],
            cwd=REPO,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
        )

    def _run_json(self, *args: str, expected_code: int = 0) -> dict[str, Any]:
        proc = self._run_cli(*args, "--json")
        self.assertEqual(
            proc.returncode,
            expected_code,
            f"args={args}\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )
        lines = proc.stdout.splitlines()
        self.assertEqual(
            len(lines),
            1,
            f"--json 下 stdout 必须为单行 JSON: {proc.stdout!r}",
        )
        return json.loads(lines[0])

    def test_cli_demos_views_full_flow_and_errors(self) -> None:
        # sim-scenarios --json does not create database and exposes node range
        scenarios = self._run_json("sim-scenarios")
        self.assertEqual(scenarios["total"], 1)
        self.assertEqual(scenarios["items"][0]["min_nodes"], 1)
        self.assertEqual(scenarios["items"][0]["max_nodes"], 5)
        self.assertFalse((self.power_home / "power.sqlite3").exists())

        # sim-demo --role power [--nodes N] --json
        demo1 = self._run_json("sim-demo", "--role", "power")
        self.assertTrue(demo1["session"]["session_id"].startswith("sim_"))
        self.assertEqual(demo1["session"]["attempt_no"], 1)
        self.assertEqual(demo1["node_count"], 2)
        self.assertEqual(demo1["settlement"]["profit_yuan"], "9522295.06")

        demo2 = self._run_json("sim-demo", "--role", "power", "--nodes", "5")
        self.assertEqual(demo2["session"]["attempt_no"], 2)
        self.assertEqual(demo2["node_count"], 5)
        self.assertEqual(demo2["settlement"]["profit_yuan"], "7365870.71")

        sessions = self._run_json("sim-sessions")
        self.assertEqual(sessions["total"], 2)
        self.assertEqual([s["node_count"] for s in sessions["items"]], [5, 2])

        # Interactive CLI flow for seller with --nodes 3
        started = self._run_json(
            "sim-start",
            "--scenario",
            "monthly_2026_01",
            "--role",
            "seller",
            "--nodes",
            "3",
        )
        sid = started["session_id"]
        self.assertEqual(started["attempt_no"], 3)
        self.assertEqual(started["node_count"], 3)

        shown = self._run_json("sim-show", sid)
        self.assertEqual(shown["current_stage"], "central")
        self.assertEqual(shown["node_count"], 3)

        c_view = self._run_json("sim-view", sid, "--view", "central")
        self.assertEqual(c_view["quota"]["available_mwh"], "9300")
        self.assertEqual(
            self._run_json("sim-view", sid, "--view", "assets")["node_count"], 3
        )
        self.assertEqual(
            self._run_json("sim-view", sid, "--view", "market")["intervals"], 96
        )

        # Central bid -> cancel -> bid -> clear
        c_tmp = self._run_json(
            "sim-central-bid",
            sid,
            "--asset",
            "user_a",
            "--period",
            "peak",
            "--segment",
            "1",
            "--quantity",
            "500",
            "--price",
            "400",
        )
        tmp_bid_id = c_tmp["records"]["declarations"][0]["bid_id"]
        c_after_cancel = self._run_json(
            "sim-central-cancel", sid, "--bid", tmp_bid_id
        )
        self.assertEqual(c_after_cancel["quota"]["available_mwh"], "9300")

        self._run_json(
            "sim-central-bid",
            sid,
            "--asset",
            "user_a",
            "--period",
            "peak",
            "--segment",
            "1",
            "--quantity",
            "600",
            "--price",
            "420",
        )
        c_cleared = self._run_json("sim-central-clear", sid)
        self.assertEqual(c_cleared["result"]["own"]["filled_mwh"], "600")

        # Rolling order -> cancel -> order -> tick -> close
        r_tmp = self._run_json(
            "sim-rolling-order",
            sid,
            "--asset",
            "user_b",
            "--period",
            "flat",
            "--direction",
            "buy",
            "--quantity",
            "200",
            "--price",
            "280",
        )
        tmp_ord_id = r_tmp["records"]["declarations"][0]["order_id"]
        self._run_json("sim-rolling-cancel", sid, "--order", tmp_ord_id)

        self._run_json(
            "sim-rolling-order",
            sid,
            "--asset",
            "user_b",
            "--period",
            "flat",
            "--direction",
            "buy",
            "--quantity",
            "300",
            "--price",
            "335",
        )
        r_ticked = self._run_json("sim-rolling-tick", sid)
        self.assertEqual(r_ticked["step"], 1)

        r_closed = self._run_json("sim-rolling-close", sid)
        self.assertEqual(r_closed["result"]["contract"]["quantity_mwh"], "900")

        # Day-ahead submit from 96-slot customer JSON file -> clear -> settlement-calc -> settlement
        da_file = self.root / "seller-da-96.json"
        da_file.write_text(
            json.dumps(_seller_da_payload(node_count=3), ensure_ascii=False),
            encoding="utf-8",
        )
        self._run_json("sim-day-ahead-submit", sid, "--input", str(da_file))
        self._run_json("sim-day-ahead-clear", sid)

        settle_calc = self._run_json("sim-settlement-calc", sid)
        settle_get = self._run_json("sim-settlement", sid)
        self.assertEqual(settle_calc, settle_get)
        self.assertEqual(settle_get["node_count"], 3)
        self.assertEqual(settle_get["total_actual_mwh"], "9300")
        self.assertEqual(
            self._run_json("sim-view", sid, "--view", "settlement")["profit_yuan"],
            settle_get["profit_yuan"],
        )

        # CLI validation errors return single-line JSON with exit code 2
        for bad_cli_args in (
            ("sim-start", "--scenario", "monthly_2026_01", "--role", "power", "--nodes", "9"),
            ("sim-start", "--scenario", "monthly_2026_01", "--role", "power", "--nodes", "abc"),
            ("sim-demo", "--nodes", "0"),
        ):
            err_nodes = self._run_json(*bad_cli_args, expected_code=2)
            self.assertEqual(err_nodes["error"]["code"], "INVALID_PARAMS")

        err_missing = self._run_json("sim-show", "sim_missing", expected_code=2)
        self.assertEqual(err_missing["error"]["code"], "NOT_FOUND")

        err_locked = self._run_json("sim-central-clear", sid, expected_code=3)
        self.assertEqual(err_locked["error"]["code"], "STAGE_LOCKED")

        # Non-JSON human output & default role (power, default 2 nodes)
        human = self._run_cli("sim-demo", "--role", "seller")
        self.assertEqual(human.returncode, 0, human.stderr)
        parsed_human = json.loads(human.stdout)
        self.assertEqual(parsed_human["settlement"]["profit_yuan"], "949708.33")

        default_demo = self._run_json("sim-demo")
        self.assertEqual(default_demo["role"], "power")
        self.assertEqual(default_demo["node_count"], 2)
        self.assertEqual(default_demo["settlement"]["profit_yuan"], "9522295.06")

        # Non-object JSON file or float in JSON file for sim-day-ahead-submit -> exit 2
        list_file = self.root / "bad-da.json"
        list_file.write_text("[1, 2, 3]", encoding="utf-8")
        new_s = self._run_json(
            "sim-start", "--scenario", "monthly_2026_01", "--role", "power"
        )
        bad_da = self._run_json(
            "sim-day-ahead-submit",
            new_s["session_id"],
            "--input",
            str(list_file),
            expected_code=2,
        )
        self.assertEqual(bad_da["error"]["code"], "INVALID_PARAMS")

        # Invalid POWER_PORT config -> exit 2 INVALID_CONFIG
        bad_env = dict(self.env, POWER_PORT="not-a-port")
        bad_cfg = subprocess.run(
            [sys.executable, "-m", "powerkit.cli", "sim-scenarios", "--json"],
            cwd=REPO,
            env=bad_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(bad_cfg.returncode, 2)
        self.assertEqual(json.loads(bad_cfg.stdout)["error"]["code"], "INVALID_CONFIG")


class SimStorageDirectTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="power-sim-storage-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.storage = PowerStorage(self.home)

    def test_storage_crud_concurrency_and_busy_error(self) -> None:
        self.assertFalse(self.storage.db_path.exists())
        self.assertIsNone(self.storage.get_sim_session("sim_none"))
        self.assertFalse(
            self.storage.update_sim_session(
                "sim_none", "in_progress", {"k": "v"}, "2026-01-01T00:00:00+00:00"
            )
        )

        svc = SimulationService(self.storage)
        with ThreadPoolExecutor(max_workers=4) as pool:
            created = list(
                pool.map(
                    lambda idx: svc.create_session(
                        "monthly_2026_01",
                        "power" if idx % 2 == 0 else "seller",
                        node_count=(idx % 5) + 1,
                    ),
                    range(6),
                )
            )
        self.assertEqual(
            sorted(item["attempt_no"] for item in created), [1, 2, 3, 4, 5, 6]
        )
        self.assertEqual(len(self.storage.list_sim_sessions()), 6)

        busy_conn = unittest.mock.MagicMock()
        busy_conn.execute.side_effect = sqlite3.OperationalError("database is locked")
        with patch.object(self.storage, "connect", return_value=busy_conn):
            with self.assertRaises(PowerStorageBusyError):
                self.storage.create_sim_session(
                    "sim_busy",
                    "monthly_2026_01",
                    "power",
                    "in_progress",
                    {},
                    "2026-01-01T00:00:00+00:00",
                    "2026-01-01T00:00:00+00:00",
                )
            with self.assertRaises(PowerStorageBusyError):
                self.storage.get_sim_session("sim_busy")
            with self.assertRaises(PowerStorageBusyError):
                self.storage.list_sim_sessions()
            with self.assertRaises(PowerStorageBusyError):
                self.storage.update_sim_session(
                    "sim_busy",
                    "in_progress",
                    {},
                    "2026-01-01T00:00:00+00:00",
                )


if __name__ == "__main__":
    unittest.main()
