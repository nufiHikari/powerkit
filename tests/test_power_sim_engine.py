from __future__ import annotations

from decimal import Decimal, localcontext
import json
from typing import Any
import unittest

from powerkit.engine import simulation as sim
from powerkit.models import (
    PowerBlockedError,
    PowerInputError,
    PowerNotFoundError,
    money_text,
)
from powerkit.sim_scenarios import (
    ALL_NODES,
    PERIOD_HOURS,
    PERIOD_LABELS,
    PERIODS,
    SIM_NOTICE,
    SLOT_COUNT,
    SLOT_LABELS_96,
    SLOT_MINUTES,
    TOTAL_TYPICAL_DAY,
    TOTAL_TYPICAL_DAY_96,
    get_scenario,
    list_scenarios,
    slot_period,
)


def _assert_no_floats(test: unittest.TestCase, obj: Any, path: str = "$") -> None:
    test.assertNotIsInstance(obj, float, f"发现浮点数: {path}={obj!r}")
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_floats(test, v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_floats(test, item, f"{path}[{idx}]")


def _power_demo_da_payload() -> dict[str, Any]:
    return {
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


def _seller_demo_da_payload(scenario: dict[str, Any]) -> dict[str, Any]:
    return {
        "customers": [
            {
                "asset_id": cust["asset_id"],
                "load_96_mw": list(cust["typical_load_96_mw"]),
            }
            for cust in scenario["roles"]["seller"]["assets"]
        ]
    }


def _seed_power_central_and_rolling(
    scenario: dict[str, Any],
    state: dict[str, Any],
) -> None:
    for aid, base_q in (("coal_1", 2000), ("wind_1", 400)):
        for period, shift in (("peak", 60), ("flat", 0), ("valley", -70)):
            for seg, pr in enumerate((250, 290, 330), start=1):
                sim.add_central_bid(
                    scenario, state, aid, period, seg, str(base_q), str(pr + shift)
                )
    sim.clear_central(scenario, state)
    sim.add_rolling_order(scenario, state, "coal_1", "peak", "sell", "1500", "375")
    sim.add_rolling_order(scenario, state, "coal_1", "flat", "sell", "1500", "315")
    sim.add_rolling_order(scenario, state, "wind_1", "valley", "sell", "800", "245")
    for _ in range(3):
        sim.tick_rolling(scenario, state)
    sim.close_rolling(scenario, state)


def _seed_seller_central_and_rolling(
    scenario: dict[str, Any],
    state: dict[str, Any],
) -> None:
    for aid, base_q in (("user_a", 200), ("user_b", 120), ("user_c", 80)):
        for period, shift in (("peak", 60), ("flat", 0), ("valley", -70)):
            for seg, pr in enumerate((360, 335, 310), start=1):
                sim.add_central_bid(
                    scenario, state, aid, period, seg, str(base_q), str(pr + shift)
                )
    sim.clear_central(scenario, state)
    sim.add_rolling_order(scenario, state, "user_a", "peak", "buy", "300", "395")
    sim.add_rolling_order(scenario, state, "user_b", "flat", "buy", "200", "335")
    sim.add_rolling_order(scenario, state, "user_c", "valley", "buy", "150", "265")
    for _ in range(3):
        sim.tick_rolling(scenario, state)
    sim.close_rolling(scenario, state)


class SimScenarioV2Tests(unittest.TestCase):
    def test_list_and_get_scenario_defensive_copies_and_node_range(self) -> None:
        listed = list_scenarios()
        self.assertEqual(len(listed), 1)
        meta = listed[0]
        self.assertEqual(meta["scenario_id"], "monthly_2026_01")
        self.assertEqual(meta["version"], "2.0")
        self.assertEqual(meta["month"], "2026-01")
        self.assertEqual(meta["days"], 31)
        self.assertEqual(meta["min_nodes"], 1)
        self.assertEqual(meta["max_nodes"], 5)
        self.assertEqual(meta["default_nodes"], 2)
        self.assertEqual(meta["notice"], SIM_NOTICE)
        self.assertEqual([r["role"] for r in meta["roles"]], ["power", "seller"])

        meta["title"] = "mutated"
        meta["roles"][0]["label"] = "mutated"
        self.assertNotEqual(list_scenarios()[0]["title"], "mutated")
        self.assertEqual(list_scenarios()[0]["roles"][0]["label"], "发电企业")

        sc = get_scenario("monthly_2026_01")
        self.assertEqual(sc["node_count"], 2)
        self.assertEqual(sc["version"], "2.0")
        sc["price_max"] = "9999"
        sc["roles"]["power"]["assets"][0]["capacity_mw"] = "1"
        fresh = get_scenario("monthly_2026_01")
        self.assertEqual(fresh["price_max"], "1500")
        self.assertEqual(fresh["roles"]["power"]["assets"][0]["capacity_mw"], "300")
        _assert_no_floats(self, fresh)

    def test_scenario_and_node_count_validation(self) -> None:
        for bad_id in ("unknown_scenario", "", None, 123):
            with self.assertRaises(PowerNotFoundError) as ctx:
                get_scenario(bad_id)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "NOT_FOUND")

        for bad_n in (0, 6, -1, True, False, "2", 2.0, None):
            with self.assertRaises(PowerInputError) as n_ctx:
                get_scenario("monthly_2026_01", node_count=bad_n)  # type: ignore[arg-type]
            self.assertEqual(n_ctx.exception.code, "INVALID_PARAMS")

    def test_96_slots_periods_and_exact_weights(self) -> None:
        self.assertEqual(SLOT_COUNT, 96)
        self.assertEqual(SLOT_MINUTES, 15)
        self.assertEqual(len(SLOT_LABELS_96), 96)
        self.assertEqual(SLOT_LABELS_96[0], "00:00")
        self.assertEqual(SLOT_LABELS_96[1], "00:15")
        self.assertEqual(SLOT_LABELS_96[4], "01:00")
        self.assertEqual(SLOT_LABELS_96[-1], "23:45")
        self.assertEqual(PERIODS, ("peak", "flat", "valley"))
        self.assertEqual(
            PERIOD_LABELS,
            {"peak": "峰段", "flat": "平段", "valley": "谷段"},
        )

        counts = {p: 0 for p in PERIODS}
        for slot in range(1, 97):
            p = slot_period(slot)
            hour = (slot - 1) // 4
            self.assertIn(hour, PERIOD_HOURS[p])
            counts[p] += 1
        self.assertEqual(counts, {"peak": 32, "flat": 32, "valley": 32})

        for bad_slot in (0, 97, True, "1"):
            with self.assertRaises(PowerInputError):
                slot_period(bad_slot)  # type: ignore[arg-type]

        sc = get_scenario("monthly_2026_01")
        weights = [Decimal(w) for w in sc["contract_weights_96"]]
        self.assertEqual(len(weights), 96)
        self.assertTrue(all(w > 0 for w in weights))
        self.assertEqual(sum(weights, Decimal(0)), Decimal("1"))

        p_weights = {p: Decimal(v) for p, v in sc["period_weights"].items()}
        for p in PERIODS:
            slot_sum = sum(
                (weights[idx] for idx in range(96) if slot_period(idx + 1) == p),
                Decimal(0),
            )
            self.assertEqual(p_weights[p], slot_sum)
        self.assertEqual(sum(p_weights.values(), Decimal(0)), Decimal("1"))

    def test_node_configurations_1_to_5(self) -> None:
        expected_fuels = {"A": "800", "B": "850", "C": "820", "D": "870", "E": "810"}
        sc_ref = get_scenario("monthly_2026_01", node_count=2)
        ref_total_load = [Decimal(x) for x in sc_ref["total_load_forecast_96"]]
        self.assertEqual(len(ref_total_load), 96)

        for n in range(1, 6):
            sc = get_scenario("monthly_2026_01", node_count=n)
            expected_nodes = list(ALL_NODES[:n])
            self.assertEqual(sc["node_ids"], expected_nodes)
            self.assertEqual(
                sc["fuel_prices_yuan_per_ton"],
                {nid: expected_fuels[nid] for nid in expected_nodes},
            )
            self.assertEqual(len(sc["line_limits"]), n - 1)
            for idx, line in enumerate(sc["line_limits"]):
                u, v = expected_nodes[idx], expected_nodes[idx + 1]
                self.assertEqual(line["line_id"], f"{u}-{v}")
                self.assertEqual(line["from_node"], u)
                self.assertEqual(line["to_node"], v)
                if n == 2:
                    self.assertEqual((line["min_mw"], line["max_mw"]), ("-25", "25"))

            # Every node load > 0 and sums identically to ref_total_load
            for slot_idx in range(96):
                slot_sum = Decimal(0)
                for nid in expected_nodes:
                    val = Decimal(sc["node_load_forecast_96"][nid][slot_idx])
                    self.assertGreater(val, Decimal(0))
                    slot_sum += val
                self.assertEqual(slot_sum, ref_total_load[slot_idx])

            # Power assets: coal_1 on A, wind_1 on A (n=1) or B (n>=2)
            p_assets = {a["asset_id"]: a for a in sc["roles"]["power"]["assets"]}
            self.assertEqual(p_assets["coal_1"]["node"], "A")
            self.assertEqual(p_assets["coal_1"]["fuel_a"], "0.06")
            self.assertEqual(p_assets["coal_1"]["fuel_b"], "0.20")
            self.assertEqual(p_assets["coal_1"]["fuel_c"], "0.04")
            self.assertEqual(p_assets["coal_1"]["co2_yuan_per_mwh"], "30")
            self.assertEqual(p_assets["coal_1"]["pollution_yuan_per_mwh"], "20")
            self.assertEqual(p_assets["coal_1"]["no_load_cost_yuan_per_hour"], "2400")
            self.assertEqual(p_assets["wind_1"]["node"], "A" if n == 1 else "B")
            self.assertEqual(len(p_assets["wind_1"]["forecast_mw_96"]), 96)
            self.assertEqual(len(p_assets["wind_1"]["actual_mw_96"]), 96)

            # Seller customers: 4650/2790/1860, 0.5/0.3/0.2 of TOTAL_TYPICAL_DAY_96, delivery=50
            users = sc["roles"]["seller"]["assets"]
            self.assertEqual(
                [u["monthly_demand_mwh"] for u in users],
                ["4650", "2790", "1860"],
            )
            for u in users:
                self.assertIn(u["node"], expected_nodes)
                self.assertEqual(u["delivery_price_yuan_mwh"], "50")
                self.assertEqual(u["actual_load_96_mw"], u["typical_load_96_mw"])
            for idx in range(96):
                u_sum = sum((Decimal(u["typical_load_96_mw"][idx]) for u in users), Decimal(0))
                self.assertEqual(u_sum, Decimal(TOTAL_TYPICAL_DAY_96[idx]))
            self.assertEqual(
                sum((Decimal(x) * Decimal("0.25") for x in TOTAL_TYPICAL_DAY_96), Decimal(0)),
                Decimal("300"),
            )
            self.assertEqual(sum((Decimal(x) for x in TOTAL_TYPICAL_DAY), Decimal(0)), Decimal("300"))

            # NPC DA generators cover every active node with >= ~2x peak load thermal capacity
            thermal_by_node: dict[str, Decimal] = {nid: Decimal(0) for nid in expected_nodes}
            for gen in sc["npc_day_ahead_generators"]:
                self.assertIn(gen["node"], expected_nodes)
                if gen.get("availability") == "capacity":
                    thermal_by_node[gen["node"]] += Decimal(gen["capacity_mw"])
            for nid in expected_nodes:
                peak = max(Decimal(x) for x in sc["node_load_forecast_96"][nid])
                self.assertGreaterEqual(thermal_by_node[nid], peak * Decimal("1.9"))

            _assert_no_floats(self, sc)

    def test_npc_central_and_rolling_book_invariants_and_public_views(self) -> None:
        sc = get_scenario("monthly_2026_01", node_count=3)

        # NPC central: >= 3 sellers and >= 3 buyers per period, each with 2-3 segments
        for p in PERIODS:
            p_bids = [b for b in sc["npc_central_bids"] if b["period"] == p]
            s_by_part: dict[str, list[dict[str, Any]]] = {}
            b_by_part: dict[str, list[dict[str, Any]]] = {}
            for item in p_bids:
                target = s_by_part if item["side"] == "sell" else b_by_part
                target.setdefault(item["participant_id"], []).append(item)
            self.assertGreaterEqual(len(s_by_part), 3)
            self.assertGreaterEqual(len(b_by_part), 3)
            for segs in (*s_by_part.values(), *b_by_part.values()):
                self.assertGreaterEqual(len(segs), 2)
                self.assertLessEqual(len(segs), 3)
            min_sell = min(Decimal(x["price_yuan_mwh"]) for x in p_bids if x["side"] == "sell")
            max_buy = max(Decimal(x["price_yuan_mwh"]) for x in p_bids if x["side"] == "buy")
            self.assertLess(min_sell, max_buy)

        # Public views hide private actuals & rt_price_96
        p_assets = sim.assets_view(sc, "power")
        self.assertEqual(p_assets["node_count"], 3)
        self.assertEqual(p_assets["monthly_quota_mwh"], "95000")
        self.assertEqual(p_assets["total_capacity_mw"], "400")
        wind_pub = next(a for a in p_assets["assets"] if a["asset_id"] == "wind_1")
        self.assertIn("forecast_mw_96", wind_pub)
        self.assertNotIn("actual_mw_96", wind_pub)

        s_assets = sim.assets_view(sc, "seller")
        self.assertEqual(s_assets["node_count"], 3)
        self.assertEqual(s_assets["typical_day_mwh"], "300")
        self.assertEqual(len(s_assets["typical_day_mw_96"]), 96)
        self.assertEqual(s_assets["retail_price_yuan_mwh"], "420")
        for cust in s_assets["assets"]:
            self.assertIn("typical_load_96_mw", cust)
            self.assertIn("delivery_price_yuan_mwh", cust)
            self.assertNotIn("actual_load_96_mw", cust)

        mv = sim.market_view(sc)
        self.assertEqual(mv["node_count"], 3)
        self.assertEqual(mv["intervals"], 96)
        self.assertEqual(mv["slot_minutes"], 15)
        self.assertEqual(len(mv["labels"]), 96)
        self.assertEqual(len(mv["price_forecast_96"]), 96)
        self.assertEqual(len(mv["contract_weights_96"]), 96)
        self.assertEqual(len(mv["period_definitions"]), 3)
        self.assertNotIn("rt_price_96", mv)
        _assert_no_floats(self, p_assets)
        _assert_no_floats(self, s_assets)
        _assert_no_floats(self, mv)

        with self.assertRaises(PowerInputError):
            sim.assets_view(sc, "invalid_role")


class SimCentralV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.sc = get_scenario("monthly_2026_01", node_count=2)

    def test_new_state_and_initial_contract_totals(self) -> None:
        state = sim.new_state(self.sc, "power", "sess-001", "2026-01-01T00:00:00+08:00")
        self.assertEqual(state["node_count"], 2)
        self.assertEqual(state["scenario_version"], "2.0")
        self.assertEqual(state["status"], "in_progress")
        self.assertEqual(
            state["stages"],
            {"central": "open", "rolling": "locked", "day_ahead": "locked"},
        )
        self.assertEqual(state["rolling"]["step"], 0)
        self.assertEqual(sim.current_stage(state), "central")
        self.assertEqual(
            [s["status"] for s in sim.stage_summary(self.sc, state)],
            ["open", "locked", "locked"],
        )
        totals = sim.contract_totals(self.sc, state)
        self.assertEqual(totals["quantity_mwh"], "0")
        self.assertEqual(totals["amount_yuan"], "0")
        self.assertEqual(set(totals["by_asset"].keys()), {"coal_1", "wind_1"})

        for bad_role in ("grid", "", None):
            with self.assertRaises(PowerInputError):
                sim.new_state(self.sc, bad_role, "sess-x", "2026-01-01T00:00:00+08:00")  # type: ignore[arg-type]
        for bad_sid in ("", "   ", None):
            with self.assertRaises(PowerInputError):
                sim.new_state(self.sc, "power", bad_sid, "2026-01-01T00:00:00+08:00")  # type: ignore[arg-type]
        for bad_ts in ("", "   ", None):
            with self.assertRaises(PowerInputError):
                sim.new_state(self.sc, "power", "sess-x", bad_ts)  # type: ignore[arg-type]

    def test_central_3_segments_3_periods_power_and_seller(self) -> None:
        # Power role
        sp = sim.new_state(self.sc, "power", "sess-cp", "2026-01-01T00:00:00+08:00")
        v0 = sim.central_view(self.sc, sp)
        self.assertEqual(v0["max_segments_per_asset_period"], 3)
        self.assertEqual(v0["quota"]["available_mwh"], "95000")
        self.assertEqual(v0["position"]["declared_mwh"], "0")
        self.assertEqual(v0["position"]["filled_mwh"], "0")

        for aid, base_q in (("coal_1", 2000), ("wind_1", 400)):
            for p, shift in (("peak", 60), ("flat", 0), ("valley", -70)):
                for seg, pr in enumerate((250, 290, 330), start=1):
                    sim.add_central_bid(
                        self.sc, sp, aid, p, seg, str(base_q), str(pr + shift)
                    )

        pre = sim.central_view(self.sc, sp)
        # 2 assets * 3 periods * 3 segments = 18 declarations; declared = (6000+1200)*3 = 21600
        self.assertEqual(len(pre["records"]["declarations"]), 18)
        self.assertEqual(pre["position"]["declared_mwh"], "21600")
        self.assertEqual(pre["position"]["filled_mwh"], "0")
        self.assertTrue(all(r["amount_yuan"] == "0" for r in pre["records"]["declarations"]))

        cleared = sim.clear_central(self.sc, sp)
        res = cleared["result"]
        self.assertIsNotNone(res)
        for p in PERIODS:
            p_res = res["periods"][p]
            self.assertIsNotNone(p_res["clearing_price_yuan_mwh"])
            self.assertGreater(Decimal(p_res["own"]["filled_mwh"]), Decimal(0))
            cp = Decimal(p_res["clearing_price_yuan_mwh"])
            for tr in p_res["trades"]:
                self.assertEqual(Decimal(tr["price_yuan_mwh"]), cp)
            self.assertEqual(
                sum((Decimal(t["quantity_mwh"]) for t in p_res["trades"]), Decimal(0)),
                Decimal(p_res["matched_mwh"]),
            )

        self.assertEqual(cleared["position"]["filled_mwh"], res["own"]["filled_mwh"])
        self.assertEqual(
            cleared["position"]["filled_amount_yuan"], res["own"]["amount_yuan"]
        )
        self.assertGreater(len(cleared["records"]["completed"]), 0)
        self.assertEqual(sp["stages"]["central"], "done")
        self.assertEqual(sp["stages"]["rolling"], "open")

        # Seller role
        ss = sim.new_state(self.sc, "seller", "sess-cs", "2026-01-01T00:00:00+08:00")
        for aid, base_q in (("user_a", 200), ("user_b", 120), ("user_c", 80)):
            for p, shift in (("peak", 60), ("flat", 0), ("valley", -70)):
                for seg, pr in enumerate((360, 335, 310), start=1):
                    sim.add_central_bid(
                        self.sc, ss, aid, p, seg, str(base_q), str(pr + shift)
                    )
        cleared_s = sim.clear_central(self.sc, ss)
        for p in PERIODS:
            self.assertGreater(
                Decimal(cleared_s["result"]["periods"][p]["own"]["filled_mwh"]),
                Decimal(0),
            )
        _assert_no_floats(self, cleared)
        _assert_no_floats(self, cleared_s)

    def test_central_cancel_uniqueness_quota_and_validations(self) -> None:
        state = sim.new_state(self.sc, "power", "sess-cv", "2026-01-01T00:00:00+08:00")

        with self.assertRaises(PowerInputError) as nb_ctx:
            sim.clear_central(self.sc, state)
        self.assertEqual(nb_ctx.exception.code, "NO_BIDS")

        v1 = sim.add_central_bid(self.sc, state, "wind_1", "peak", 1, "5000", "350")
        bid_id = v1["records"]["declarations"][0]["bid_id"]
        self.assertEqual(v1["quota"]["by_asset"]["wind_1"]["available_mwh"], "10000")

        # Duplicate (asset_id, period, segment) rejected with BID_LIMIT
        with self.assertRaises(PowerInputError) as dup_ctx:
            sim.add_central_bid(self.sc, state, "wind_1", "peak", 1, "1000", "360")
        self.assertEqual(dup_ctx.exception.code, "BID_LIMIT")

        # Asset quota exceeded (wind_1 monthly quota is 15000; 5000 used -> 10001 fails)
        with self.assertRaises(PowerInputError) as q_ctx:
            sim.add_central_bid(self.sc, state, "wind_1", "peak", 2, "10001", "360")
        self.assertEqual(q_ctx.exception.code, "QUOTA_EXCEEDED")

        # Cancel restores quota and allows re-declaring (wind_1, peak, 1)
        vc = sim.cancel_central_bid(self.sc, state, bid_id)
        self.assertEqual(vc["quota"]["by_asset"]["wind_1"]["available_mwh"], "15000")
        self.assertEqual(len(vc["records"]["cancellations"]), 1)
        self.assertEqual(vc["position"]["declared_mwh"], "0")

        with self.assertRaises(PowerInputError) as nc_ctx:
            sim.cancel_central_bid(self.sc, state, bid_id)
        self.assertEqual(nc_ctx.exception.code, "NOT_CANCELLABLE")
        with self.assertRaises(PowerNotFoundError):
            sim.cancel_central_bid(self.sc, state, "bid-000001")

        # Only cancelled player bid -> still NO_BIDS
        with self.assertRaises(PowerInputError) as nb2_ctx:
            sim.clear_central(self.sc, state)
        self.assertEqual(nb2_ctx.exception.code, "NO_BIDS")

        # Invalid asset / period / segment / numeric types
        for bad_args in (
            ("user_a", "peak", 1, "100", "300"),
            ("unknown", "peak", 1, "100", "300"),
            ("wind_1", "shoulder", 1, "100", "300"),
            ("wind_1", "peak", 0, "100", "300"),
            ("wind_1", "peak", 4, "100", "300"),
            ("wind_1", "peak", True, "100", "300"),
            ("wind_1", "peak", "1", "100", "300"),
            ("wind_1", "peak", 1.0, "100", "300"),
            ("wind_1", "peak", 1, "0", "300"),
            ("wind_1", "peak", 1, "-5", "300"),
            ("wind_1", "peak", 1, "100", "-1"),
            ("wind_1", "peak", 1, "100", "1501"),
            ("wind_1", "peak", 1, 100.0, "300"),
            ("wind_1", "peak", 1, True, "300"),
            ("wind_1", "peak", 1, "1e2", "300"),
        ):
            with self.assertRaises(PowerInputError):
                sim.add_central_bid(self.sc, state, *bad_args)  # type: ignore[arg-type]

        # Re-declare (wind_1, peak, 1) after cancellation succeeds
        sim.add_central_bid(self.sc, state, "wind_1", "peak", 1, "2000", "340")
        sim.clear_central(self.sc, state)

        with self.assertRaises(PowerBlockedError) as lk_ctx:
            sim.add_central_bid(self.sc, state, "wind_1", "peak", 2, "100", "340")
        self.assertEqual(lk_ctx.exception.code, "STAGE_LOCKED")

    def test_central_partial_fill_and_no_trade_period(self) -> None:
        sc_custom = get_scenario("monthly_2026_01")
        for b in sc_custom["npc_central_bids"]:
            if b["period"] == "valley" and b["side"] == "sell":
                b["price_yuan_mwh"] = "900"
        state = sim.new_state(sc_custom, "power", "sess-nt", "2026-01-01T00:00:00+08:00")
        # In flat, NPC demand at >=330 is 17500 MWh while NPC supply <=325 is 16000 MWh -> 1500 MWh partial room at 328
        sim.add_central_bid(sc_custom, state, "coal_1", "flat", 1, "4000", "328")
        # In valley, all sells >=900 > buys -> no_trade
        sim.add_central_bid(sc_custom, state, "coal_1", "valley", 1, "1000", "950")

        cleared = sim.clear_central(sc_custom, state)
        flat_res = cleared["result"]["periods"]["flat"]
        self.assertEqual(flat_res["clearing_price_yuan_mwh"], "328")
        self.assertEqual(flat_res["own"]["filled_mwh"], "1500")
        flat_rec = next(
            r for r in cleared["records"]["declarations"] if r["period"] == "flat"
        )
        self.assertEqual(flat_rec["status"], "partial")
        self.assertEqual(flat_rec["filled_mwh"], "1500")
        self.assertEqual(flat_rec["remaining_mwh"], "2500")

        valley_res = cleared["result"]["periods"]["valley"]
        self.assertIsNone(valley_res["clearing_price_yuan_mwh"])
        self.assertTrue(valley_res["no_trade"])
        self.assertEqual(valley_res["matched_mwh"], "0")

    def test_central_curve_merge_and_seq_tiebreak(self) -> None:
        state = sim.new_state(self.sc, "power", "sess-tie", "2026-01-01T00:00:00+08:00")
        # Same price 325 as npc_seller_2 seg 2 in flat (NPC has earlier seq, 3000 MWh @ 325).
        # NPC supply <= 300 is 13000; NPC demand >= 330 is 17500 -> at price 325 total demand available is 4500 MWh.
        # NPC takes 3000 MWh first, leaving 1500 MWh of player's 2500 MWh bid!
        sim.add_central_bid(self.sc, state, "coal_1", "flat", 1, "2500", "325")
        cleared = sim.clear_central(self.sc, state)
        flat_res = cleared["result"]["periods"]["flat"]
        self.assertEqual(flat_res["clearing_price_yuan_mwh"], "325")
        curve_by_p = {
            row["price_yuan_mwh"]: row["quantity_mwh"]
            for row in flat_res["supply_curve"]
        }
        self.assertEqual(curve_by_p["325"], "5500")
        rec = cleared["records"]["declarations"][0]
        self.assertEqual(rec["status"], "partial")
        self.assertEqual(rec["filled_mwh"], "1500")
        self.assertEqual(rec["remaining_mwh"], "1000")
        self.assertEqual(rec["amount_yuan"], "487500")


class SimRollingV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.sc = get_scenario("monthly_2026_01", node_count=2)

    def _open_rolling(self, role: str = "power") -> dict[str, Any]:
        state = sim.new_state(self.sc, role, f"sess-r-{role}", "2026-01-01T00:00:00+08:00")
        if role == "power":
            sim.add_central_bid(self.sc, state, "coal_1", "peak", 1, "5000", "310")
        else:
            sim.add_central_bid(self.sc, state, "user_a", "peak", 1, "500", "420")
        sim.clear_central(self.sc, state)
        return state

    def test_initial_books_decomposition_and_period_side_quotas(self) -> None:
        locked = sim.new_state(self.sc, "power", "sess-rlk", "2026-01-01T00:00:00+08:00")
        with self.assertRaises(PowerBlockedError) as ctx:
            sim.add_rolling_order(self.sc, locked, "coal_1", "peak", "sell", "100", "350")
        self.assertEqual(ctx.exception.code, "STAGE_LOCKED")
        with self.assertRaises(PowerBlockedError):
            sim.tick_rolling(self.sc, locked)

        state = self._open_rolling("power")
        rv0 = sim.rolling_view(self.sc, state)
        self.assertEqual(rv0["step"], 0)
        self.assertEqual(rv0["market_chart"]["labels"], ["初始"])
        self.assertEqual(rv0["market_chart"]["avg_price_yuan_mwh"], [None])
        self.assertEqual(rv0["market_chart"]["volume_mwh"], ["0"])

        # Every period has >= 2 bid levels, >= 2 ask levels, best_bid < best_ask, and order_count >= 2
        for p in PERIODS:
            bids = rv0["books"][p]["bids"]
            asks = rv0["books"][p]["asks"]
            self.assertGreaterEqual(len(bids), 2)
            self.assertGreaterEqual(len(asks), 2)
            self.assertLess(Decimal(bids[0]["price_yuan_mwh"]), Decimal(asks[0]["price_yuan_mwh"]))
            self.assertTrue(any(level["order_count"] >= 2 for level in bids))
            self.assertTrue(any(level["order_count"] >= 2 for level in asks))

        # Decomposition curve sums exactly to monthly quotas
        decomp = rv0["decomposition_curve"]
        self.assertEqual(len(decomp["labels"]), 96)
        self.assertEqual(
            sum((Decimal(x) for x in decomp["total_mwh_by_slot"]), Decimal(0)),
            Decimal("95000"),
        )
        self.assertEqual(
            sum(
                (Decimal(x) for x in decomp["by_asset"]["coal_1"]["mwh_by_slot"]),
                Decimal(0),
            ),
            Decimal("80000"),
        )

        # Check independent buy vs sell period quota on coal_1 peak (central sold 5000 MWh)
        coal_peak_q = rv0["quota"]["by_asset"]["coal_1"]["periods"]["peak"]
        p_lim = Decimal(coal_peak_q["period_limit_mwh"])
        self.assertEqual(Decimal(coal_peak_q["sell"]["used_mwh"]), Decimal("5000"))
        self.assertEqual(
            Decimal(coal_peak_q["sell"]["available_mwh"]), p_lim - Decimal("5000")
        )
        self.assertEqual(Decimal(coal_peak_q["buy"]["used_mwh"]), Decimal("0"))
        self.assertEqual(Decimal(coal_peak_q["buy"]["available_mwh"]), p_lim)

        # Exceeding period sell quota raises QUOTA_EXCEEDED
        with self.assertRaises(PowerInputError) as q_ctx:
            sim.add_rolling_order(
                self.sc,
                state,
                "coal_1",
                "peak",
                "sell",
                str(p_lim - Decimal("4999")),
                "400",
            )
        self.assertEqual(q_ctx.exception.code, "QUOTA_EXCEEDED")

        # Invalid direction raises INVALID_DIRECTION
        with self.assertRaises(PowerInputError) as d_ctx:
            sim.add_rolling_order(self.sc, state, "coal_1", "peak", "hold", "100", "380")
        self.assertEqual(d_ctx.exception.code, "INVALID_DIRECTION")

    def test_matching_self_trade_prevention_cancel_and_bidirectional_net_contract(self) -> None:
        state = self._open_rolling("power")

        # Close before any player rolling order -> NO_ORDERS
        with self.assertRaises(PowerInputError) as no_ctx:
            sim.close_rolling(self.sc, state)
        self.assertEqual(no_ctx.exception.code, "NO_ORDERS")

        # In flat, initial bids are 3500 @ 320 (2 orders: 2000 + 1500) and 3000 @ 305; asks are 3500 @ 330, 3000 @ 345
        # Place player resting sell @ 326 (between 320 and 330 -> rests on book)
        rv1 = sim.add_rolling_order(self.sc, state, "coal_1", "flat", "sell", "1000", "326")
        ord_sell = rv1["records"]["declarations"][0]
        self.assertEqual(ord_sell["status"], "active")

        # Place player buy @ 328 (crosses player sell @ 326, below NPC ask @ 330 -> must NOT self-trade!)
        rv2 = sim.add_rolling_order(self.sc, state, "coal_1", "flat", "buy", "600", "328")
        self.assertEqual(len(rv2["trades"]), 0)
        self.assertEqual(rv2["records"]["declarations"][0]["status"], "active")
        self.assertEqual(rv2["records"]["declarations"][1]["status"], "active")

        # Cancel the resting buy order
        buy_oid = rv2["records"]["declarations"][1]["order_id"]
        rv3 = sim.cancel_rolling_order(self.sc, state, buy_oid)
        self.assertEqual(len(rv3["records"]["cancellations"]), 1)

        # Execute aggressive sell 2500 @ 315 in flat -> matches 2000 @ 320 + 500 @ 320 (passive price 320)
        rv4 = sim.add_rolling_order(self.sc, state, "coal_1", "flat", "sell", "2500", "315")
        self.assertEqual(len(rv4["records"]["completed"]), 2)
        self.assertTrue(
            all(t["price_yuan_mwh"] == "320" for t in rv4["records"]["completed"])
        )

        # Execute reverse-direction buy 500 @ 335 in flat on coal_1 -> matches NPC ask @ 330
        rv5 = sim.add_rolling_order(self.sc, state, "coal_1", "flat", "buy", "500", "335")
        self.assertEqual(len(rv5["records"]["completed"]), 3)
        totals = sim.contract_totals(self.sc, state)
        # Central: 5000 @ 385 = 1,925,000; Rolling net for power: +2500*320 - 500*330 = 800,000 - 165,000 = 635,000 (net qty +2000)
        self.assertEqual(totals["rolling_quantity_mwh"], "2000")
        self.assertEqual(totals["rolling_amount_yuan"], "635000")
        self.assertEqual(totals["quantity_mwh"], "7000")

        closed = sim.close_rolling(self.sc, state)
        self.assertTrue(closed["result"]["closed"])
        # All resting orders (player & NPC) cancelled on close -> books empty
        for p in PERIODS:
            self.assertEqual(closed["books"][p]["bids"], [])
            self.assertEqual(closed["books"][p]["asks"], [])
        self.assertEqual(closed["result"]["own"]["filled_mwh"], "3000")
        self.assertEqual(state["stages"]["rolling"], "done")
        self.assertEqual(state["stages"]["day_ahead"], "open")

    def test_tick_rolling_sha256_determinism_and_player_order_safety(self) -> None:
        s1 = self._open_rolling("seller")
        s2 = self._open_rolling("seller")

        # Place identical resting player orders in both sessions
        sim.add_rolling_order(self.sc, s1, "user_a", "flat", "buy", "400", "324")
        sim.add_rolling_order(self.sc, s2, "user_a", "flat", "buy", "400", "324")

        for step_expected in range(1, 7):
            v1 = sim.tick_rolling(self.sc, s1)
            v2 = sim.tick_rolling(self.sc, s2)
            self.assertEqual(v1["step"], step_expected)
            self.assertEqual(v1["books"], v2["books"])
            self.assertEqual(v1["trades"], v2["trades"])
            self.assertEqual(v1["stats"], v2["stats"])
            self.assertEqual(v1["market_chart"], v2["market_chart"])

            # Player order must never be cancelled by tick_rolling
            p_ord = v1["records"]["declarations"][0]
            self.assertNotEqual(p_ord["status"], "cancelled")

            # No crossing NPC bids/asks remain after tick_rolling
            for p in PERIODS:
                bids = v1["books"][p]["bids"]
                asks = v1["books"][p]["asks"]
                if bids and asks:
                    self.assertLess(
                        Decimal(bids[0]["price_yuan_mwh"]),
                        Decimal(asks[0]["price_yuan_mwh"]),
                    )

        self.assertEqual(
            v1["market_chart"]["labels"],
            ["初始", "第1轮", "第2轮", "第3轮", "第4轮", "第5轮", "第6轮"],
        )
        # Verify at least one NPC order was cancelled over 6 ticks and at least one trade occurred
        npc_cancelled = [
            o
            for o in s1["rolling"]["orders"]
            if o["owner"] == "npc" and o["status"] == "cancelled"
        ]
        self.assertGreater(len(npc_cancelled), 0)
        self.assertGreater(len(v1["trades"]), 0)
        _assert_no_floats(self, v1)

    def test_rolling_partial_cancel_stats_and_zero_fill_close(self) -> None:
        state = self._open_rolling("seller")
        # In flat, initial asks at 330 have 2000 + 1500 = 3500 MWh across 2 sellers + 1 seller at 345 (3 distinct sellers)
        rv0 = sim.rolling_view(self.sc, state)
        self.assertEqual(rv0["stats"]["by_period"]["flat"]["seller_count"], 3)
        self.assertEqual(rv0["stats"]["by_period"]["flat"]["buyer_count"], 3)

        # Partial fill: buy 4000 @ 332 in flat -> matches 3500 @ 330, remaining 500 rests @ 332
        # user_a flat limit = 4650 * period_weights['flat'] (~1550 MWh), so use 1200 @ 330 vs smaller ask or test within limit:
        # Let's buy 1000 @ 310 (zero fill resting), check buyer_count increases to 4, then cancel and close with zero fill
        rv1 = sim.add_rolling_order(self.sc, state, "user_a", "flat", "buy", "1000", "310")
        self.assertEqual(rv1["stats"]["by_period"]["flat"]["buyer_count"], 4)
        oid = rv1["records"]["declarations"][0]["order_id"]

        # Cancel resting order -> buyer_count back to 3; cannot cancel again
        rv2 = sim.cancel_rolling_order(self.sc, state, oid)
        self.assertEqual(rv2["stats"]["by_period"]["flat"]["buyer_count"], 3)
        with self.assertRaises(PowerInputError) as nc_ctx:
            sim.cancel_rolling_order(self.sc, state, oid)
        self.assertEqual(nc_ctx.exception.code, "NOT_CANCELLABLE")
        with self.assertRaises(PowerNotFoundError):
            sim.cancel_rolling_order(self.sc, state, "order-000049")

        # Zero-fill close still allowed because player submitted >= 1 order
        closed = sim.close_rolling(self.sc, state)
        self.assertEqual(closed["result"]["own"]["filled_mwh"], "0")
        self.assertEqual(closed["result"]["own"]["amount_yuan"], "0")
        self.assertIsNone(closed["result"]["own"]["avg_price_yuan_mwh"])
        self.assertEqual(closed["result"]["own"]["trade_count"], 0)


class SimDayAheadAndSettlementV2Tests(unittest.TestCase):
    def _prepare_da_state(
        self,
        node_count: int,
        role: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        sc = get_scenario("monthly_2026_01", node_count=node_count)
        state = sim.new_state(
            sc, role, f"sess-da-{role}-{node_count}", "2026-01-01T00:00:00+08:00"
        )
        if role == "power":
            _seed_power_central_and_rolling(sc, state)
        else:
            _seed_seller_central_and_rolling(sc, state)
        return sc, state

    def _assert_nodal_flow_conservation(
        self,
        scenario: dict[str, Any],
        da_result: dict[str, Any],
    ) -> None:
        node_ids = scenario["node_ids"]
        lines = scenario["line_limits"]
        self.assertEqual(da_result["intervals"], 96)
        self.assertEqual(len(da_result["rows"]), 96)

        for row in da_result["rows"]:
            gen_by_node = {nid: Decimal(0) for nid in node_ids}
            for aw in row["awards"]:
                gen_by_node[aw["node"]] += Decimal(aw["award_mw"])

            net_inflow = {nid: Decimal(0) for nid in node_ids}
            for line in lines:
                lid = line["line_id"]
                flow = Decimal(row["flows_mw"][lid])
                self.assertGreaterEqual(flow, Decimal(line["min_mw"]))
                self.assertLessEqual(flow, Decimal(line["max_mw"]))
                net_inflow[line["from_node"]] -= flow
                net_inflow[line["to_node"]] += flow

            for nid in node_ids:
                supply_plus_inflow = (
                    gen_by_node[nid]
                    + Decimal(row["shortage_mw"][nid])
                    + net_inflow[nid]
                )
                self.assertEqual(supply_plus_inflow, Decimal(row["loads_mw"][nid]))

    def _assert_settlement_reconciliation(
        self,
        scenario: dict[str, Any],
        state: dict[str, Any],
        settle: dict[str, Any],
    ) -> None:
        required_comp_keys = {
            "contract_volume_mwh",
            "contract_amount_yuan",
            "difference_yuan",
            "spot_amount_yuan",
            "fuel_cost_yuan",
            "environment_cost_yuan",
            "no_load_cost_yuan",
            "retail_income_yuan",
            "delivery_income_yuan",
            "delivery_cost_yuan",
            "rt_deviation_yuan",
            "total_income_yuan",
            "total_cost_yuan",
            "profit_yuan",
            "total_actual_mwh",
            "unit_profit_yuan_mwh",
        }
        self.assertTrue(required_comp_keys.issubset(settle["components"].keys()))

        m_total = settle["reports"]["monthly"]["total"]
        d_total = settle["reports"]["daily"]["total"]
        h_rows = settle["reports"]["hourly"]
        self.assertEqual(len(h_rows), 96)

        # components == reports.monthly.total & top-level summary fields match
        for k in required_comp_keys:
            self.assertEqual(settle["components"][k], m_total[k])
        self.assertEqual(settle["revenue_yuan"], m_total["total_income_yuan"])
        self.assertEqual(settle["cost_yuan"], m_total["total_cost_yuan"])
        self.assertEqual(settle["profit_yuan"], m_total["profit_yuan"])

        days = Decimal(int(scenario["days"]))
        # Daily * days reconciles with Monthly (within display rounding tolerance of 0.01 * days = 0.31 yuan)
        for field in (
            "contract_amount_yuan",
            "spot_amount_yuan",
            "difference_yuan",
            "rt_deviation_yuan",
            "fuel_cost_yuan",
            "environment_cost_yuan",
            "no_load_cost_yuan",
            "retail_income_yuan",
            "delivery_income_yuan",
            "delivery_cost_yuan",
            "total_income_yuan",
            "total_cost_yuan",
            "profit_yuan",
        ):
            diff_dm = abs(Decimal(d_total[field]) * days - Decimal(m_total[field]))
            self.assertLessEqual(diff_dm, Decimal("0.31"), field)

            sum_hourly = sum(
                (Decimal(slot["total"][field]) for slot in h_rows), Decimal(0)
            )
            # 96 independently rounded 2-decimal slot items reconcile within <= 0.48 yuan of daily total
            self.assertLessEqual(
                abs(sum_hourly - Decimal(d_total[field])), Decimal("0.50"), field
            )

        # Exact CFD equivalence check in high-precision Decimal
        totals = sim.contract_totals(scenario, state)
        c_contract = Decimal(totals["amount_yuan"])
        weights = [Decimal(w) for w in scenario["contract_weights_96"]]
        p_rt = [Decimal(p) for p in scenario["rt_price_96"]]
        da_rows = state["day_ahead"]["result"]["rows"]
        role = state["role"]
        with localcontext() as ctx:
            ctx.prec = 64
            alt_market_sum = c_contract
            for asset in scenario["roles"][role]["assets"]:
                aid = asset["asset_id"]
                anode = asset["node"]
                q_c_a = Decimal(totals["by_asset"][aid]["quantity_mwh"])
                for idx in range(96):
                    p_da_i = Decimal(da_rows[idx]["prices_yuan_mwh"][anode])
                    if role == "power":
                        u_map = {
                            u["asset_id"]: Decimal(u["award_mw"])
                            for u in da_rows[idx]["player"]["units"]
                        }
                        da_mw = u_map[aid]
                        act_mw = (
                            Decimal(asset["actual_mw_96"][idx])
                            if "actual_mw_96" in asset
                            else da_mw
                        )
                    else:
                        c_map = {
                            c["asset_id"]: Decimal(c["load_mw"])
                            for c in da_rows[idx]["player"]["customers"]
                        }
                        da_mw = c_map[aid]
                        act_mw = Decimal(asset["actual_load_96_mw"][idx])
                    q_da_m = da_mw * Decimal("0.25") * days
                    q_act_m = act_mw * Decimal("0.25") * days
                    q_c_m = q_c_a * weights[idx]
                    alt_market_sum += (q_da_m - q_c_m) * p_da_i + (
                        q_act_m - q_da_m
                    ) * p_rt[idx]

        if role == "power":
            self.assertEqual(money_text(alt_market_sum, 2), settle["revenue_yuan"])
        else:
            deliv_cost = Decimal(settle["components"]["delivery_cost_yuan"])
            self.assertEqual(
                money_text(alt_market_sum + deliv_cost, 2), settle["cost_yuan"]
            )

    def test_power_and_seller_full_flow_across_nodes_1_2_5(self) -> None:
        for n in (1, 2, 5):
            for role in ("power", "seller"):
                with self.subTest(node_count=n, role=role):
                    sc, state = self._prepare_da_state(n, role)

                    with self.assertRaises(PowerBlockedError) as sr_ctx:
                        sim.settlement_view(sc, state)
                    self.assertEqual(sr_ctx.exception.code, "SETTLEMENT_NOT_READY")

                    with self.assertRaises(PowerInputError) as ns_ctx:
                        sim.clear_day_ahead(sc, state)
                    self.assertEqual(ns_ctx.exception.code, "NO_SUBMISSION")

                    payload = (
                        _power_demo_da_payload()
                        if role == "power"
                        else _seller_demo_da_payload(sc)
                    )
                    sim.submit_day_ahead(sc, state, payload)
                    da_view = sim.clear_day_ahead(sc, state)
                    res = da_view["result"]

                    self.assertEqual(res["summary"]["shortage_mwh"], "0")
                    self._assert_nodal_flow_conservation(sc, res)
                    if n == 1:
                        self.assertEqual(res["summary"]["total_flow_abs_mwh"], "0")
                    else:
                        self.assertGreater(
                            Decimal(res["summary"]["total_flow_abs_mwh"]), Decimal(0)
                        )
                    self.assertEqual(state["status"], "completed")
                    self.assertIsNone(sim.current_stage(state))

                    settle = sim.settlement_view(sc, state)
                    calc_settle = sim.calculate_settlement(sc, state)
                    self.assertEqual(settle, calc_settle)
                    self.assertIn("settlement", state)
                    self.assertGreater(Decimal(settle["profit_yuan"]), Decimal(0))
                    self._assert_settlement_reconciliation(sc, state, settle)

                    if role == "power":
                        # coal_1 no_load = 2400 * 24 * 31 = 1,785,600.00; daily = 57,600.00; slot = 600.00
                        self.assertEqual(
                            settle["components"]["no_load_cost_yuan"], "1785600.00"
                        )
                        self.assertEqual(
                            settle["reports"]["daily"]["total"]["no_load_cost_yuan"],
                            "57600.00",
                        )
                        self.assertEqual(
                            settle["reports"]["hourly"][0]["total"]["no_load_cost_yuan"],
                            "600.00",
                        )
                        self.assertGreater(
                            Decimal(settle["components"]["fuel_cost_yuan"]), Decimal(0)
                        )
                        self.assertGreater(
                            Decimal(settle["components"]["environment_cost_yuan"]),
                            Decimal(0),
                        )
                        self.assertEqual(
                            settle["components"]["retail_income_yuan"], "0.00"
                        )
                    else:
                        # Typical load == actual load -> total_actual_mwh = 9300, retail = 9300*420 = 3906000.00, delivery = 9300*50 = 465000.00
                        self.assertEqual(settle["total_actual_mwh"], "9300")
                        self.assertEqual(
                            settle["components"]["retail_income_yuan"], "3906000.00"
                        )
                        self.assertEqual(
                            settle["components"]["delivery_income_yuan"], "465000.00"
                        )
                        self.assertEqual(
                            settle["components"]["delivery_cost_yuan"], "465000.00"
                        )
                        self.assertEqual(
                            settle["components"]["rt_deviation_yuan"], "0.00"
                        )
                        self.assertEqual(
                            settle["components"]["fuel_cost_yuan"], "0.00"
                        )

                    _assert_no_floats(self, state)
                    _assert_no_floats(self, da_view)
                    _assert_no_floats(self, settle)
                    json.dumps(state, ensure_ascii=False, allow_nan=False)
                    json.dumps(settle, ensure_ascii=False, allow_nan=False)

    def test_quadratic_fuel_formula_and_seller_deviation_delivery_spread(self) -> None:
        # 1) Verify exact quadratic fuel formula on power coal_1 at known award
        sc, p_state = self._prepare_da_state(1, "power")
        sim.submit_day_ahead(sc, p_state, _power_demo_da_payload())
        da_p = sim.clear_day_ahead(sc, p_state)
        st_p = sim.settlement_view(sc, p_state)

        coal_row_day = next(
            r for r in st_p["reports"]["daily"]["rows"] if r["asset_id"] == "coal_1"
        )
        expected_coal_fuel_day = Decimal(0)
        expected_coal_env_day = Decimal(0)
        for row in da_p["result"]["rows"]:
            coal_mw = next(
                Decimal(u["award_mw"])
                for u in row["player"]["units"]
                if u["asset_id"] == "coal_1"
            )
            q_slot = coal_mw * Decimal("0.25")
            r = coal_mw / Decimal("300")
            rate = Decimal("0.06") * r * r + Decimal("0.20") * r + Decimal("0.04")
            expected_coal_fuel_day += q_slot * rate * Decimal("800")
            expected_coal_env_day += q_slot * Decimal("50")
        self.assertEqual(
            coal_row_day["fuel_cost_yuan"], money_text(expected_coal_fuel_day, 2)
        )
        self.assertEqual(
            coal_row_day["environment_cost_yuan"], money_text(expected_coal_env_day, 2)
        )

        # 2) Seller under-declares DA load (80% of actual) -> delivery_cost < delivery_income and rt_deviation > 0
        sc_s, s_state = self._prepare_da_state(3, "seller")
        under_payload = {
            "customers": [
                {
                    "asset_id": c["asset_id"],
                    "load_96_mw": [
                        str(Decimal(v) * Decimal("0.8"))
                        for v in c["typical_load_96_mw"]
                    ],
                }
                for c in sc_s["roles"]["seller"]["assets"]
            ]
        }
        sim.submit_day_ahead(sc_s, s_state, under_payload)
        sim.clear_day_ahead(sc_s, s_state)
        st_s = sim.settlement_view(sc_s, s_state)
        self.assertEqual(st_s["components"]["delivery_income_yuan"], "465000.00")
        self.assertEqual(st_s["components"]["delivery_cost_yuan"], "372000.00")
        self.assertGreater(Decimal(st_s["components"]["rt_deviation_yuan"]), Decimal(0))
        self._assert_settlement_reconciliation(sc_s, s_state, st_s)

    def test_day_ahead_validation_errors_and_shortage_pricing(self) -> None:
        sc = get_scenario("monthly_2026_01", node_count=2)
        locked = sim.new_state(sc, "power", "sess-lk", "2026-01-01T00:00:00+08:00")
        with self.assertRaises(PowerBlockedError) as lk_ctx:
            sim.submit_day_ahead(sc, locked, _power_demo_da_payload())
        self.assertEqual(lk_ctx.exception.code, "STAGE_LOCKED")

        _, p_state = self._prepare_da_state(2, "power")
        wind_ok = {
            "asset_id": "wind_1",
            "segments": [{"start_mw": "0", "end_mw": "100", "price_yuan_mwh": "0"}],
        }
        for bad_power in (
            {"units": [{"asset_id": "coal_1", "segments": [{"start_mw": "0", "end_mw": "300", "price_yuan_mwh": "240"}]}]},
            {"units": [{"asset_id": "coal_1", "segments": [{"start_mw": "10", "end_mw": "300", "price_yuan_mwh": "240"}]}, wind_ok]},
            {"units": [{"asset_id": "coal_1", "segments": [{"start_mw": "0", "end_mw": "100", "price_yuan_mwh": "240"}, {"start_mw": "120", "end_mw": "300", "price_yuan_mwh": "280"}]}, wind_ok]},
            {"units": [{"asset_id": "coal_1", "segments": [{"start_mw": "0", "end_mw": "250", "price_yuan_mwh": "240"}]}, wind_ok]},
            {"units": [{"asset_id": "coal_1", "segments": [{"start_mw": "0", "end_mw": "150", "price_yuan_mwh": "240"}, {"start_mw": "150", "end_mw": "300", "price_yuan_mwh": "240"}]}, wind_ok]},
            {
                "units": [
                    {
                        "asset_id": "coal_1",
                        "segments": [
                            {
                                "start_mw": str(i * 25),
                                "end_mw": str((i + 1) * 25 if i < 10 else 300),
                                "price_yuan_mwh": str(100 + i * 10),
                            }
                            for i in range(11)
                        ],
                    },
                    wind_ok,
                ]
            },
        ):
            with self.assertRaises(PowerInputError) as p_ctx:
                sim.submit_day_ahead(sc, p_state, bad_power)
            self.assertEqual(p_ctx.exception.code, "INVALID_SEGMENTS")

        _, s_state = self._prepare_da_state(2, "seller")
        valid_seller = _seller_demo_da_payload(sc)
        for bad_seller in (
            {"load_24h_mw": ["10"] * 24},
            {"customers": valid_seller["customers"][:2]},
            {
                "customers": [
                    valid_seller["customers"][0],
                    valid_seller["customers"][0],
                    valid_seller["customers"][2],
                ]
            },
            {
                "customers": [
                    {"asset_id": "user_a", "load_96_mw": ["10"] * 95},
                    valid_seller["customers"][1],
                    valid_seller["customers"][2],
                ]
            },
            {
                "customers": [
                    {"asset_id": "user_a", "load_96_mw": ["-1"] + ["10"] * 95},
                    valid_seller["customers"][1],
                    valid_seller["customers"][2],
                ]
            },
            {
                "customers": [
                    {"asset_id": "user_a", "load_96_mw": ["5001"] + ["10"] * 95},
                    valid_seller["customers"][1],
                    valid_seller["customers"][2],
                ]
            },
            {
                "customers": [
                    {"asset_id": "user_a", "load_96_mw": ["0"] * 96},
                    valid_seller["customers"][1],
                    valid_seller["customers"][2],
                ]
            },
            {
                "customers": [
                    {"asset_id": "user_a", "load_96_mw": [10.5] + ["10"] * 95},
                    valid_seller["customers"][1],
                    valid_seller["customers"][2],
                ]
            },
        ):
            with self.assertRaises(PowerInputError) as s_ctx:
                sim.submit_day_ahead(sc, s_state, bad_seller)  # type: ignore[arg-type]
            self.assertEqual(s_ctx.exception.code, "INVALID_LOAD")

        # High load on user_a (Node A) triggers shortage penalty price 1500 yuan/MWh
        high_payload = _seller_demo_da_payload(sc)
        high_payload["customers"][0]["load_96_mw"] = ["800"] + ["10"] * 95
        sim.submit_day_ahead(sc, s_state, high_payload)
        cleared = sim.clear_day_ahead(sc, s_state)
        row0 = cleared["result"]["rows"][0]
        self.assertEqual(row0["prices_yuan_mwh"]["A"], "1500")
        self.assertGreater(Decimal(row0["shortage_mw"]["A"]), Decimal(0))
        self.assertGreater(
            Decimal(cleared["result"]["summary"]["shortage_mwh"]), Decimal(0)
        )

    def test_day_ahead_congestion_price_separation_resubmit_and_zero_actual_unit_profit(self) -> None:
        # 1) Resubmit & unit ordering normalization + congestion nodal price separation on 2-node network
        sc, p_state = self._prepare_da_state(2, "power")
        rev_payload = {"units": list(reversed(_power_demo_da_payload()["units"]))}
        sub1 = sim.submit_day_ahead(sc, p_state, rev_payload)
        self.assertEqual(
            [u["asset_id"] for u in sub1["submission"]["units"]],
            ["coal_1", "wind_1"],
        )

        # Overwrite with coal_1 @ 200/290 and wind_1 @ 10
        custom_da = {
            "units": [
                {
                    "asset_id": "coal_1",
                    "segments": [
                        {"start_mw": "0", "end_mw": "150", "price_yuan_mwh": "200"},
                        {"start_mw": "150", "end_mw": "300", "price_yuan_mwh": "290"},
                    ],
                },
                {
                    "asset_id": "wind_1",
                    "segments": [
                        {"start_mw": "0", "end_mw": "100", "price_yuan_mwh": "10"},
                    ],
                },
            ]
        }
        sim.submit_day_ahead(sc, p_state, custom_da)
        cleared = sim.clear_day_ahead(sc, p_state)
        rows = cleared["result"]["rows"]

        # Slot 13 (hour 3, valley): Node B has 46(wind_1) + 38(npc_wind_b) = 84 MW wind vs 35 MW load -> B->A saturated at -25 MW!
        r_valley = rows[12]
        self.assertEqual(r_valley["flows_mw"]["A-B"], "-25")
        self.assertEqual(r_valley["prices_yuan_mwh"]["B"], "10")
        self.assertEqual(r_valley["prices_yuan_mwh"]["A"], "200")

        # Slot 49 (hour 12, flat): Node B has 36(wind_1) + 12(npc_wind_b) = 48 MW wind vs 58 MW load -> A->B uncongested (+10 MW), prices equal!
        r_mid = rows[48]
        self.assertEqual(r_mid["flows_mw"]["A-B"], "10")
        self.assertEqual(
            r_mid["prices_yuan_mwh"]["A"], r_mid["prices_yuan_mwh"]["B"]
        )
        self.assertEqual(r_mid["prices_yuan_mwh"]["A"], "200")

        with self.assertRaises(PowerBlockedError):
            sim.clear_day_ahead(sc, p_state)

        # 2) Zero actual MWh edge case -> unit_profit_yuan_mwh == "0.00"
        sc_zero = get_scenario("monthly_2026_01", node_count=1)
        sc_zero["roles"]["power"]["assets"][1]["actual_mw_96"] = ["0"] * 96
        _, z_state = self._prepare_da_state(1, "power")
        high_bid = {
            "units": [
                {
                    "asset_id": "coal_1",
                    "segments": [
                        {"start_mw": "0", "end_mw": "300", "price_yuan_mwh": "1400"}
                    ],
                },
                {
                    "asset_id": "wind_1",
                    "segments": [
                        {"start_mw": "0", "end_mw": "100", "price_yuan_mwh": "1400"}
                    ],
                },
            ]
        }
        sim.submit_day_ahead(sc_zero, z_state, high_bid)
        sim.clear_day_ahead(sc_zero, z_state)
        st_zero = sim.settlement_view(sc_zero, z_state)
        self.assertEqual(st_zero["total_actual_mwh"], "0")
        self.assertEqual(st_zero["unit_profit_yuan_mwh"], "0.00")


if __name__ == "__main__":
    unittest.main()
