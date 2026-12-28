from __future__ import annotations

import copy
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from powerkit.engine.scenarios import compare_plans, validate_compare_params
from powerkit.engine.rules import (
    assert_operation_allowed,
    assumptions_dict,
    get_model_spec,
    select_applicable_rule,
    validate_provincial_rule,
)
from powerkit.ingest.validate import validate_import
from powerkit.models import (
    PlanRow,
    PowerBlockedError,
    PowerInputError,
    PowerRuleError,
)
from powerkit.service import PowerService
from powerkit.settings import Settings

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples"


def d(value: str) -> Decimal:
    return Decimal(value)


def plan_rows_from_sample() -> list[PlanRow]:
    base = SAMPLES / "plan24"
    meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
    data = (base / "data.csv").read_text(encoding="utf-8")
    result = validate_import(meta, data)
    rows = []
    for observation in result.observations:
        normalized = observation.normalized
        assert normalized is not None
        rows.append(
            PlanRow(
                slot=int(normalized["slot"]),
                q_contract=d(normalized["q_contract"]),
                p_contract=d(normalized["p_contract"]),
                q_forecast=d(normalized["q_forecast"]),
                q_da_a=d(normalized["q_da_a"]),
                q_da_b=d(normalized["q_da_b"]),
                p_da_est=d(normalized["p_da_est"]),
                p_rt_est=d(normalized["p_rt_est"]),
                source_rows=(observation.source_row,),
            )
        )
    return rows


def plan24_params() -> dict:
    return json.loads(
        (SAMPLES / "plan24" / "params.json").read_text(encoding="utf-8")
    )


class CompareParamsTests(unittest.TestCase):
    def test_plan24_params_valid_and_canonical(self) -> None:
        specs, canonical = validate_compare_params(plan24_params())
        self.assertEqual([spec.id for spec in specs], ["base", "low_rt"])
        self.assertEqual(specs[0].load_factor, d("1"))
        self.assertEqual(specs[0].da_shift, d("0"))
        self.assertEqual(specs[0].rt_shift, d("0"))
        self.assertEqual(specs[1].rt_shift, d("-400"))
        self.assertEqual(
            canonical["scenarios"][1],
            {"id": "low_rt", "load_factor": "1", "da_shift": "0", "rt_shift": "-400"},
        )

        normalized, _ = validate_compare_params(
            {
                "scenarios": [
                    {"id": "base", "load_factor": "1.0", "da_shift": "+0", "rt_shift": "0.0"},
                    {"id": "custom", "load_factor": 0, "da_shift": "-50", "rt_shift": 100},
                ]
            }
        )
        self.assertEqual(normalized[0].load_factor, d("1"))
        self.assertEqual(normalized[1].load_factor, d("0"))
        self.assertEqual(normalized[1].da_shift, d("-50"))
        self.assertEqual(normalized[1].rt_shift, d("100"))

    def test_invalid_params_are_rejected(self) -> None:
        base = {"id": "base", "load_factor": "1", "da_shift": "0", "rt_shift": "0"}

        def with_scenarios(items):
            return {"scenarios": items}

        cases = [
            ("not_object", [], "params"),
            ("missing_scenarios", {}, "scenarios"),
            ("empty_scenarios", with_scenarios([]), "scenarios"),
            (
                "too_many",
                with_scenarios(
                    [base]
                    + [
                        {
                            "id": f"s{index}",
                            "load_factor": "1",
                            "da_shift": "0",
                            "rt_shift": "0",
                        }
                        for index in range(20)
                    ]
                ),
                "scenarios",
            ),
            (
                "missing_base",
                with_scenarios(
                    [{"id": "x", "load_factor": "1", "da_shift": "0", "rt_shift": "0"}]
                ),
                "scenarios",
            ),
            (
                "base_modified",
                with_scenarios([{**base, "load_factor": "2"}]),
                "scenarios.base",
            ),
            (
                "duplicate_id",
                with_scenarios(
                    [
                        base,
                        {"id": "x", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                        {"id": "x", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                    ]
                ),
                "scenarios[2].id",
            ),
            ("extra_top_key", {"scenarios": [base], "foo": 1}, "params.foo"),
            ("missing_field", with_scenarios([{k: base[k] for k in ("id", "load_factor", "da_shift")}]), "scenarios[0].rt_shift"),
            ("extra_scenario_key", with_scenarios([{**base, "actual": "1"}]), "scenarios[0].actual"),
            ("negative_load_factor", with_scenarios([{**base, "load_factor": "-1"}]), "scenarios[0].load_factor"),
            ("scientific", with_scenarios([{**base, "rt_shift": "1e2"}]), "scenarios[0].rt_shift"),
            ("float", with_scenarios([{**base, "da_shift": 1.5}]), "scenarios[0].da_shift"),
            ("bool", with_scenarios([{**base, "load_factor": True}]), "scenarios[0].load_factor"),
            ("bad_id_space", with_scenarios([{**base, "id": "a b"}]), "scenarios[0].id"),
            ("empty_id", with_scenarios([{**base, "id": ""}]), "scenarios[0].id"),
            ("long_id", with_scenarios([{**base, "id": "a" * 33}]), "scenarios[0].id"),
        ]
        for name, params, expected_field in cases:
            with self.subTest(name=name):
                with self.assertRaises(PowerInputError) as ctx:
                    validate_compare_params(params)
                self.assertEqual(ctx.exception.code, "INVALID_PARAMS")
                self.assertEqual(ctx.exception.status_code, 422)
                fields = {item.get("field") for item in ctx.exception.details}
                self.assertIn(expected_field, fields)


class CompareEngineTests(unittest.TestCase):
    def test_plan24_expected_scenarios_worst_and_identities(self) -> None:
        rows = plan_rows_from_sample()
        specs, canonical = validate_compare_params(plan24_params())
        result = compare_plans(rows, specs)
        self.assertEqual([item.id for item in result.scenarios], ["base", "low_rt"])
        by_id = {item.id: item for item in result.scenarios}

        base = by_id["base"]
        self.assertEqual(base.load_factor, d("1"))
        self.assertEqual(base.da_shift, d("0"))
        self.assertEqual(base.rt_shift, d("0"))
        self.assertEqual(base.cost_a, d("85400"))
        self.assertEqual(base.cost_b, d("85200"))
        self.assertEqual(base.delta_b_minus_a, d("-200"))
        self.assertEqual(base.net_a, d("1"))
        self.assertEqual(base.net_b, d("0"))
        self.assertEqual(base.abs_a, d("1"))
        self.assertEqual(base.abs_b, d("0"))
        self.assertEqual(len(base.slots), 24)
        slot19 = base.slots[18]
        self.assertEqual(slot19.slot, 19)
        self.assertEqual(slot19.q_forecast, d("13"))
        self.assertEqual(slot19.q_actual, d("13"))
        self.assertEqual(slot19.q_da_a, d("12"))
        self.assertEqual(slot19.q_da_b, d("13"))
        self.assertEqual(slot19.p_da, d("400"))
        self.assertEqual(slot19.p_rt, d("600"))
        self.assertEqual(slot19.cost_a, d("4900"))
        self.assertEqual(slot19.cost_b, d("4700"))
        self.assertEqual(slot19.delta_b_minus_a, d("-200"))
        self.assertEqual(slot19.net_a, d("1"))
        self.assertEqual(slot19.net_b, d("0"))
        self.assertEqual(slot19.source_rows, (20,))
        self.assertEqual(slot19.to_dict()["display"]["cost_a"], "4900.00")
        self.assertEqual(slot19.to_dict()["display"]["cost_b"], "4700.00")
        self.assertEqual(slot19.to_dict()["display"]["delta_b_minus_a"], "-200.00")
        for slot in base.slots:
            if slot.slot != 19:
                self.assertEqual(slot.cost_a, d("3500"))
                self.assertEqual(slot.cost_b, d("3500"))
                self.assertEqual(slot.delta_b_minus_a, d("0"))
                self.assertEqual(slot.net_a, d("0"))
                self.assertEqual(slot.net_b, d("0"))

        low_rt = by_id["low_rt"]
        self.assertEqual(low_rt.rt_shift, d("-400"))
        self.assertEqual(low_rt.cost_a, d("85000"))
        self.assertEqual(low_rt.cost_b, d("85200"))
        self.assertEqual(low_rt.delta_b_minus_a, d("200"))
        self.assertEqual(low_rt.net_a, d("1"))
        self.assertEqual(low_rt.net_b, d("0"))
        self.assertEqual(low_rt.abs_a, d("1"))
        self.assertEqual(low_rt.abs_b, d("0"))
        low_slot = low_rt.slots[18]
        self.assertEqual(low_slot.p_da, d("400"))
        self.assertEqual(low_slot.p_rt, d("200"))
        self.assertEqual(low_slot.cost_a, d("4500"))
        self.assertEqual(low_slot.cost_b, d("4700"))
        self.assertEqual(low_slot.delta_b_minus_a, d("200"))

        for scenario in result.scenarios:
            for slot in scenario.slots:
                self.assertEqual(
                    slot.delta_b_minus_a,
                    (slot.q_da_b - slot.q_da_a) * (slot.p_da - slot.p_rt),
                )
            self.assertEqual(
                scenario.delta_b_minus_a, scenario.cost_b - scenario.cost_a
            )
            self.assertEqual(
                scenario.cost_a, sum((slot.cost_a for slot in scenario.slots), d("0"))
            )
            self.assertEqual(
                scenario.cost_b, sum((slot.cost_b for slot in scenario.slots), d("0"))
            )
            self.assertEqual(
                scenario.net_a, sum((slot.net_a for slot in scenario.slots), d("0"))
            )
            self.assertEqual(
                scenario.net_b, sum((slot.net_b for slot in scenario.slots), d("0"))
            )
            self.assertEqual(
                scenario.abs_a,
                sum((abs(slot.net_a) for slot in scenario.slots), d("0")),
            )
            self.assertEqual(
                scenario.abs_b,
                sum((abs(slot.net_b) for slot in scenario.slots), d("0")),
            )

        self.assertEqual(result.worst_by_plan["a"].cost, d("85400"))
        self.assertEqual(result.worst_by_plan["a"].scenario_id, "base")
        self.assertEqual(result.worst_by_plan["b"].cost, d("85200"))
        self.assertEqual(result.worst_by_plan["b"].scenario_id, "base")
        payload = result.to_dict()
        self.assertEqual(payload["worst_by_plan"]["a"]["display_cost"], "85400.00")
        self.assertEqual(payload["worst_by_plan"]["b"]["scenario_id"], "base")
        assumptions = result.assumptions
        self.assertIn("假设按计划成交", " ".join(assumptions["description"]))
        self.assertIn("不给情景分配概率", " ".join(assumptions["description"]))
        self.assertEqual(assumptions["notice"], "教学测算，未核验省级结算")
        self.assertIs(assumptions["is_simulation"], True)
        self.assertEqual(canonical["scenarios"][0]["id"], "base")

    def test_negative_price_and_zero_load_scenario(self) -> None:
        row = PlanRow(
            slot=1,
            q_contract=d("10"),
            p_contract=d("350"),
            q_forecast=d("10"),
            q_da_a=d("10"),
            q_da_b=d("12"),
            p_da_est=d("400"),
            p_rt_est=d("600"),
            source_rows=(2,),
        )
        specs, _ = validate_compare_params(
            {
                "scenarios": [
                    {"id": "base", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                    {
                        "id": "zero_load_negative_rt",
                        "load_factor": "0",
                        "da_shift": "0",
                        "rt_shift": "-1000",
                    },
                ]
            }
        )
        result = compare_plans([row], specs)
        base, negative = result.scenarios

        self.assertEqual(base.cost_a, d("3500"))
        self.assertEqual(base.cost_b, d("3100"))
        self.assertEqual(base.delta_b_minus_a, d("-400"))
        self.assertEqual(base.net_a, d("0"))
        self.assertEqual(base.net_b, d("-2"))
        self.assertEqual(base.abs_a, d("0"))
        self.assertEqual(base.abs_b, d("2"))

        self.assertEqual(negative.slots[0].q_actual, d("0"))
        self.assertEqual(negative.slots[0].p_rt, d("-400"))
        self.assertEqual(negative.cost_a, d("7500"))
        self.assertEqual(negative.cost_b, d("9100"))
        self.assertEqual(negative.delta_b_minus_a, d("1600"))
        self.assertEqual(negative.net_a, d("-10"))
        self.assertEqual(negative.net_b, d("-12"))
        self.assertEqual(negative.abs_a, d("10"))
        self.assertEqual(negative.abs_b, d("12"))
        self.assertEqual(
            negative.slots[0].delta_b_minus_a,
            (d("12") - d("10")) * (d("400") - d("-400")),
        )
        self.assertEqual(result.worst_by_plan["a"].scenario_id, "zero_load_negative_rt")
        self.assertEqual(result.worst_by_plan["b"].scenario_id, "zero_load_negative_rt")

    def test_worst_uses_first_scenario_on_tie(self) -> None:
        rows = [
            PlanRow(
                slot=slot,
                q_contract=d("10"),
                p_contract=d("350"),
                q_forecast=d("10"),
                q_da_a=d("10"),
                q_da_b=d("10"),
                p_da_est=d("400"),
                p_rt_est=d("400"),
                source_rows=(slot + 1,),
            )
            for slot in range(1, 25)
        ]
        specs, _ = validate_compare_params(
            {
                "scenarios": [
                    {"id": "base", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                    {"id": "tie", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                ]
            }
        )
        result = compare_plans(rows, specs)
        self.assertEqual(result.scenarios[0].cost_a, d("84000"))
        self.assertEqual(result.scenarios[1].cost_a, d("84000"))
        self.assertEqual(result.worst_by_plan["a"].scenario_id, "base")
        self.assertEqual(result.worst_by_plan["b"].scenario_id, "base")


class RuleRegistryTests(unittest.TestCase):
    def _rule(self, **overrides) -> dict:
        rule = {
            "market": "JS",
            "participant_role": "售电公司",
            "product": "电能量",
            "point_type": "统一结算点",
            "granularity": "60",
            "valid_from": "2026-01-01",
            "valid_to": "2027-01-01",
            "document_url": "https://example.org/rule",
            "clause": "第 1 条",
            "verified_at": "2026-01-02T00:00:00+08:00",
            "rule_version": "v1",
        }
        rule.update(overrides)
        return rule

    def _select(self, rules, **overrides):
        args = {
            "market": "JS",
            "participant_role": "售电公司",
            "product": "电能量",
            "point_type": "统一结算点",
            "granularity": "60",
            "delivery_date": "2026-12-31",
        }
        args.update(overrides)
        return select_applicable_rule(rules, **args)

    def test_unknown_model_and_mismatched_kind_are_blocked(self) -> None:
        with self.assertRaises(PowerRuleError) as ctx:
            get_model_spec("js_official_2026")
        self.assertEqual(ctx.exception.code, "RULE_UNVERIFIED")
        self.assertEqual(ctx.exception.status_code, 409)
        with self.assertRaises(PowerBlockedError) as ctx:
            assert_operation_allowed("energy_check_v1", "review_v1", "review")
        self.assertEqual(ctx.exception.code, "WRONG_KIND")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(
            assumptions_dict(get_model_spec("same_point_demo_v1"))["notice"],
            "教学测算，未核验省级结算",
        )

    def test_provincial_rule_requires_all_verification_fields(self) -> None:
        missing = self._rule()
        missing.pop("document_url")
        with self.assertRaises(PowerRuleError) as ctx:
            validate_provincial_rule(missing)
        self.assertEqual(ctx.exception.code, "RULE_UNVERIFIED")
        self.assertEqual(ctx.exception.details[0]["missing"], ["document_url"])

    def test_rule_selection_start_inclusive_end_exclusive(self) -> None:
        rule = validate_provincial_rule(self._rule())
        self.assertEqual(self._select([rule], delivery_date="2026-01-01"), rule)
        self.assertEqual(self._select([rule], delivery_date="2026-12-31"), rule)
        with self.assertRaises(PowerRuleError):
            self._select([rule], delivery_date="2027-01-01")
        with self.assertRaises(PowerRuleError):
            self._select([rule], delivery_date="2025-12-31")
        with self.assertRaises(PowerRuleError):
            self._select([rule], granularity="15")
        with self.assertRaises(PowerRuleError):
            self._select([rule], point_type="节点")
        with self.assertRaises(PowerRuleError):
            self._select([rule], market="ZJ")

    def test_overlapping_rules_stop_calculation(self) -> None:
        rule_one = validate_provincial_rule(self._rule(rule_version="v1"))
        rule_two = validate_provincial_rule(
            self._rule(valid_from="2026-06-01", rule_version="v2")
        )
        self.assertEqual(self._select([rule_one, rule_two], delivery_date="2026-03-01"), rule_one)
        with self.assertRaises(PowerRuleError) as ctx:
            self._select([rule_one, rule_two], delivery_date="2026-07-01")
        self.assertEqual(ctx.exception.code, "RULE_UNVERIFIED")


class PlanSnapshotServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-plan-")
        self.service = PowerService(Settings(home=Path(self.temp.name)))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_plan_run_and_mutations_do_not_change_frozen_snapshot(self) -> None:
        summary = self.service.import_sample("plan24")
        dataset_id = summary["dataset_id"]
        params = plan24_params()
        first = self.service.run(dataset_id, "compare", params)
        second = self.service.run(dataset_id, "compare", params)
        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["result"], second["result"])
        self.assertEqual(first["params"], {
            "scenarios": [
                {"id": "base", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                {"id": "low_rt", "load_factor": "1", "da_shift": "0", "rt_shift": "-400"},
            ]
        })
        self.assertEqual(first["model_id"], "same_point_demo_v1")
        self.assertEqual(first["engine_version"], "1.0.0")
        self.assertEqual(first["source_kind"], "synthetic")
        self.assertIs(first["is_simulation"], True)
        self.assertIn("假设按计划成交", " ".join(first["assumptions"]["description"]))
        stored_before = self.service.get_run(first["run_id"])
        self.assertEqual(stored_before, {k: v for k, v in first.items() if k != "reused"})

        review_meta = json.loads(
            (SAMPLES / "review24" / "meta.json").read_text(encoding="utf-8")
        )
        review_one = self.service.import_dataset(
            review_meta,
            (SAMPLES / "review24" / "data.csv").read_text(encoding="utf-8"),
        )
        conflicting_lines = (SAMPLES / "review24" / "data.csv").read_text(
            encoding="utf-8"
        ).splitlines()
        conflicting_lines[19] = "19,10,350,12,400,20,600"
        review_two = self.service.import_dataset(
            copy.deepcopy(review_meta), "\n".join(conflicting_lines) + "\n"
        )
        self.assertNotEqual(review_one["dataset_id"], review_two["dataset_id"])
        self.assertNotEqual(review_one["fingerprint"], review_two["fingerprint"])

        self.assertEqual(self.service.get_run(first["run_id"]), stored_before)
        third = self.service.run(dataset_id, "compare", params)
        self.assertTrue(third["reused"])
        self.assertEqual(third["run_id"], first["run_id"])
        self.assertEqual(third["result"], first["result"])

        # 修改参数必须生成新的运行记录，旧记录仍可读取
        changed_params = copy.deepcopy(params)
        changed_params["scenarios"][1]["rt_shift"] = "-100"
        changed = self.service.run(dataset_id, "compare", changed_params)
        self.assertFalse(changed["reused"])
        self.assertNotEqual(changed["run_id"], first["run_id"])
        self.assertEqual(changed["result"]["scenarios"][1]["cost_a"], "85300")
        self.assertEqual(self.service.get_run(first["run_id"]), stored_before)
        self.assertEqual(len(self.service.list_runs(dataset_id)["items"]), 2)

    def test_plan_lookahead_and_extra_actual_columns_rejected_by_service(self) -> None:
        meta = json.loads(
            (SAMPLES / "plan24" / "meta.json").read_text(encoding="utf-8")
        )
        data = (SAMPLES / "plan24" / "data.csv").read_text(encoding="utf-8")
        late = copy.deepcopy(meta)
        late["as_of"] = "2026-12-20T00:00:00+08:00"
        with self.assertRaises(PowerInputError) as ctx:
            self.service.import_dataset(late, data)
        self.assertEqual(ctx.exception.code, "LOOKAHEAD")
        self.assertEqual(ctx.exception.status_code, 422)

        header, *rows = data.splitlines()
        with_actual = "\n".join([header + ",q_actual,p_rt"] + [row + ",13,600" for row in rows]) + "\n"
        with self.assertRaises(PowerInputError) as ctx:
            self.service.import_dataset(meta, with_actual)
        self.assertEqual(ctx.exception.code, "INVALID_CSV")
        self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
