"""事前方案 A/B 比较与有限情景重算。"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext
import re
from typing import Any

from powerkit.engine import rules
from powerkit.engine.settlement import settle_slot
from powerkit.models import (
    DEMO_MODEL_ID,
    CompareResult,
    PlanRow,
    PowerInputError,
    ReviewRow,
    ScenarioResult,
    ScenarioSlotResult,
    ScenarioSpec,
    WorstPlan,
    decimal_text,
)
from powerkit.timegrid import parse_decimal_param

_SCENARIO_ID_RE = re.compile(r"^[\w\-]{1,32}$")
_SCENARIO_KEYS = ("id", "load_factor", "da_shift", "rt_shift")
_VALUE_FIELDS = ("load_factor", "da_shift", "rt_shift")
_MAX_SCENARIOS = 20


def _detail(field: str, problem: str, message: str) -> dict[str, str]:
    return {"field": field, "problem": problem, "message": message}


def validate_compare_params(
    raw_params: Any,
) -> tuple[tuple[ScenarioSpec, ...], dict[str, Any]]:
    details: list[dict[str, str]] = []
    if not isinstance(raw_params, dict):
        raise PowerInputError(
            "情景参数必须是 JSON 对象",
            code="INVALID_PARAMS",
            details=[_detail("params", "invalid", "params 必须为对象")],
        )

    for key in sorted(raw_params):
        if key != "scenarios":
            details.append(
                _detail(f"params.{key}", "extra", f"未声明的情景参数 {key}")
            )
    if "scenarios" not in raw_params:
        details.append(
            _detail("scenarios", "missing", "缺少必填字段 scenarios")
        )
    scenarios_raw = raw_params.get("scenarios")
    if "scenarios" in raw_params and not isinstance(scenarios_raw, list):
        details.append(
            _detail("scenarios", "invalid", "scenarios 必须是数组")
        )
        scenarios_raw = []
    if isinstance(scenarios_raw, list) and not 1 <= len(scenarios_raw) <= _MAX_SCENARIOS:
        details.append(
            _detail(
                "scenarios",
                "invalid",
                f"scenarios 数量必须在 1–{_MAX_SCENARIOS} 之间",
            )
        )

    specs: list[ScenarioSpec] = []
    canonical: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    if isinstance(scenarios_raw, list):
        for index, item in enumerate(scenarios_raw):
            prefix = f"scenarios[{index}]"
            if not isinstance(item, dict):
                details.append(
                    _detail(prefix, "invalid", "每个情景必须是 JSON 对象")
                )
                continue
            missing = [key for key in _SCENARIO_KEYS if key not in item]
            extra = sorted(key for key in item if key not in _SCENARIO_KEYS)
            for key in missing:
                details.append(
                    _detail(f"{prefix}.{key}", "missing", f"缺少字段 {key}")
                )
            for key in extra:
                details.append(
                    _detail(f"{prefix}.{key}", "extra", f"未声明字段 {key}")
                )
            if missing:
                continue

            scenario_id_raw = item["id"]
            scenario_id: str | None = None
            if not isinstance(scenario_id_raw, str):
                details.append(
                    _detail(f"{prefix}.id", "invalid", "情景 id 必须是字符串")
                )
            else:
                scenario_id = scenario_id_raw.strip()
                if not _SCENARIO_ID_RE.fullmatch(scenario_id):
                    details.append(
                        _detail(
                            f"{prefix}.id",
                            "invalid",
                            "情景 id 必须是 1–32 位字母、数字、下划线或连字符",
                        )
                    )
                    scenario_id = None
                elif scenario_id in seen_ids:
                    details.append(
                        _detail(
                            f"{prefix}.id",
                            "invalid",
                            f"情景 id 重复：{scenario_id}",
                        )
                    )
                    scenario_id = None
                else:
                    seen_ids.add(scenario_id)

            parsed: dict[str, Decimal | None] = {}
            for field in _VALUE_FIELDS:
                try:
                    parsed[field] = parse_decimal_param(
                        item[field], field_label=f"{prefix}.{field}"
                    )
                except ValueError as exc:
                    details.append(
                        _detail(f"{prefix}.{field}", "invalid", str(exc))
                    )
                    parsed[field] = None
            load_factor = parsed["load_factor"]
            if load_factor is not None and load_factor < 0:
                details.append(
                    _detail(
                        f"{prefix}.load_factor",
                        "invalid",
                        "load_factor 必须非负",
                    )
                )
            if (
                scenario_id is not None
                and load_factor is not None
                and parsed["da_shift"] is not None
                and parsed["rt_shift"] is not None
            ):
                da_shift = parsed["da_shift"]
                rt_shift = parsed["rt_shift"]
                specs.append(
                    ScenarioSpec(
                        id=scenario_id,
                        load_factor=load_factor,
                        da_shift=da_shift,
                        rt_shift=rt_shift,
                    )
                )
                canonical.append(
                    {
                        "id": scenario_id,
                        "load_factor": decimal_text(load_factor),
                        "da_shift": decimal_text(da_shift),
                        "rt_shift": decimal_text(rt_shift),
                    }
                )

    if not details:
        base = [spec for spec in specs if spec.id == "base"]
        if not base:
            details.append(
                _detail(
                    "scenarios",
                    "missing",
                    "必须包含 base 情景，且不可修改",
                )
            )
        elif (
            base[0].load_factor != Decimal(1)
            or base[0].da_shift != Decimal(0)
            or base[0].rt_shift != Decimal(0)
        ):
            details.append(
                _detail(
                    "scenarios.base",
                    "invalid",
                    "base 情景必须保持 load_factor=1、da_shift=0、rt_shift=0",
                )
            )
    if details:
        raise PowerInputError(
            "情景参数校验失败",
            code="INVALID_PARAMS",
            details=details,
            hint=(
                "参数结构为 {\"scenarios\":[{\"id\":\"base\",\"load_factor\":\"1\","
                "\"da_shift\":\"0\",\"rt_shift\":\"0\"}]}；数量 1–20，id 唯一，"
                "load_factor 非负，数值仅接受十进制字符串或整数。"
            ),
        )
    return tuple(specs), {"scenarios": canonical}


def compare_plans(
    rows: Sequence[PlanRow],
    scenarios: Sequence[ScenarioSpec],
) -> CompareResult:
    if not scenarios:
        raise ValueError("至少需要一个情景")
    ordered = sorted(rows, key=lambda row: row.slot)
    seen: set[int] = set()
    for row in ordered:
        if row.slot in seen:
            raise ValueError("计划输入存在重复时段")
        seen.add(row.slot)

    scenario_results: list[ScenarioResult] = []
    with localcontext() as ctx:
        ctx.prec = 64
        for scenario in scenarios:
            slot_results: list[ScenarioSlotResult] = []
            total_cost_a = Decimal(0)
            total_cost_b = Decimal(0)
            total_net_a = Decimal(0)
            total_net_b = Decimal(0)
            total_abs_a = Decimal(0)
            total_abs_b = Decimal(0)
            for row in ordered:
                q_actual = row.q_forecast * scenario.load_factor
                p_da = row.p_da_est + scenario.da_shift
                p_rt = row.p_rt_est + scenario.rt_shift
                slot_a = settle_slot(
                    ReviewRow(
                        slot=row.slot,
                        q_contract=row.q_contract,
                        p_contract=row.p_contract,
                        q_da=row.q_da_a,
                        p_da=p_da,
                        q_actual=q_actual,
                        p_rt=p_rt,
                        source_rows=row.source_rows,
                    )
                )
                slot_b = settle_slot(
                    ReviewRow(
                        slot=row.slot,
                        q_contract=row.q_contract,
                        p_contract=row.p_contract,
                        q_da=row.q_da_b,
                        p_da=p_da,
                        q_actual=q_actual,
                        p_rt=p_rt,
                        source_rows=row.source_rows,
                    )
                )
                delta = slot_b.total_cost - slot_a.total_cost
                if delta != (row.q_da_b - row.q_da_a) * (p_da - p_rt):
                    raise AssertionError("B−A 逐时恒等式不成立")
                net_a = q_actual - row.q_da_a
                net_b = q_actual - row.q_da_b
                total_cost_a += slot_a.total_cost
                total_cost_b += slot_b.total_cost
                total_net_a += net_a
                total_net_b += net_b
                total_abs_a += abs(net_a)
                total_abs_b += abs(net_b)
                slot_results.append(
                    ScenarioSlotResult(
                        slot=row.slot,
                        q_forecast=row.q_forecast,
                        q_actual=q_actual,
                        q_da_a=row.q_da_a,
                        q_da_b=row.q_da_b,
                        p_da=p_da,
                        p_rt=p_rt,
                        cost_a=slot_a.total_cost,
                        cost_b=slot_b.total_cost,
                        delta_b_minus_a=delta,
                        net_a=net_a,
                        net_b=net_b,
                        source_rows=row.source_rows,
                    )
                )
            total_delta = total_cost_b - total_cost_a
            if total_delta != sum(
                (slot.delta_b_minus_a for slot in slot_results), Decimal(0)
            ):
                raise AssertionError("日汇总 B−A 与逐时合计不一致")
            scenario_results.append(
                ScenarioResult(
                    id=scenario.id,
                    load_factor=scenario.load_factor,
                    da_shift=scenario.da_shift,
                    rt_shift=scenario.rt_shift,
                    cost_a=total_cost_a,
                    cost_b=total_cost_b,
                    delta_b_minus_a=total_delta,
                    net_a=total_net_a,
                    net_b=total_net_b,
                    abs_a=total_abs_a,
                    abs_b=total_abs_b,
                    slots=tuple(slot_results),
                )
            )

    worst_a = scenario_results[0]
    worst_b = scenario_results[0]
    for item in scenario_results[1:]:
        if item.cost_a > worst_a.cost_a:
            worst_a = item
        if item.cost_b > worst_b.cost_b:
            worst_b = item
    spec = rules.get_model_spec(DEMO_MODEL_ID)
    assumptions = rules.assumptions_dict(
        spec,
        extra=(
            "假设按计划成交：方案 A/B 的日前总量分别按 q_da_a 与 q_da_b 成交。",
            "情景参数仅影响情景负荷与价格假设：Qa=q_forecast×load_factor，Pd=p_da_est+da_shift，Pr=p_rt_est+rt_shift；合约不变。",
            "不给情景分配概率；最差成本仅覆盖所列情景，未模拟出清概率、申报上下限或资质要求。",
            "delta_b_minus_a < 0 表示方案 B 成本更低；两方案共享同一组输入和价格冲击。",
        ),
    )
    return CompareResult(
        scenarios=tuple(scenario_results),
        worst_by_plan={
            "a": WorstPlan(cost=worst_a.cost_a, scenario_id=worst_a.id),
            "b": WorstPlan(cost=worst_b.cost_b, scenario_id=worst_b.id),
        },
        assumptions=assumptions,
    )
