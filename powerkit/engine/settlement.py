"""购电成本结算教学模型与 GridCheck 单价金额检查。"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext

from powerkit.engine import rules
from powerkit.models import (
    DEMO_MODEL_ID,
    CheckResult,
    CheckRow,
    CheckSeriesResult,
    CheckSlotResult,
    ReviewResult,
    ReviewRow,
    ReviewSummary,
    SlotResult,
    decimal_text,
    money_text,
)

CHECK_NOTICE = "单价金额检查，合约信息不足"


def settle_slot(row: ReviewRow) -> SlotResult:
    with localcontext() as ctx:
        ctx.prec = 64
        contract_cost = row.q_contract * row.p_contract
        da_adjust_mwh = row.q_da - row.q_contract
        da_adjust_cost = da_adjust_mwh * row.p_da
        rt_deviation_mwh = row.q_actual - row.q_da
        rt_deviation_cost = rt_deviation_mwh * row.p_rt
        total_cost = contract_cost + da_adjust_cost + rt_deviation_cost
        ref_cost = row.q_contract * row.p_contract + (
            row.q_actual - row.q_contract
        ) * row.p_da
        spread_effect = total_cost - ref_cost
        if row.q_contract + da_adjust_mwh + rt_deviation_mwh != row.q_actual:
            raise AssertionError("三项电量之和必须等于实际用电量")
        if total_cost - ref_cost != spread_effect:
            raise AssertionError("总成本与参考成本之差必须等于价差效应")
        if spread_effect != (row.q_actual - row.q_da) * (row.p_rt - row.p_da):
            raise AssertionError("价差效应恒等式不成立")
    return SlotResult(
        slot=row.slot,
        q_contract=row.q_contract,
        p_contract=row.p_contract,
        q_da=row.q_da,
        p_da=row.p_da,
        q_actual=row.q_actual,
        p_rt=row.p_rt,
        contract_cost=contract_cost,
        da_adjust_mwh=da_adjust_mwh,
        da_adjust_cost=da_adjust_cost,
        rt_deviation_mwh=rt_deviation_mwh,
        rt_deviation_cost=rt_deviation_cost,
        total_cost=total_cost,
        ref_cost=ref_cost,
        spread_effect=spread_effect,
        source_rows=row.source_rows,
    )


def _ordered_unique(rows: Sequence[ReviewRow]) -> list[ReviewRow]:
    ordered = sorted(rows, key=lambda row: row.slot)
    seen: set[int] = set()
    for row in ordered:
        if row.slot in seen:
            raise ValueError("复盘输入存在重复时段")
        seen.add(row.slot)
    return ordered


def review_day(rows: Sequence[ReviewRow]) -> ReviewResult:
    ordered = _ordered_unique(rows)
    slot_results = tuple(settle_slot(row) for row in ordered)
    with localcontext() as ctx:
        ctx.prec = 64
        q_contract = sum((row.q_contract for row in ordered), Decimal(0))
        q_da = sum((row.q_da for row in ordered), Decimal(0))
        q_actual = sum((row.q_actual for row in ordered), Decimal(0))
        da_adjust_mwh = sum((slot.da_adjust_mwh for slot in slot_results), Decimal(0))
        rt_deviation_mwh = sum(
            (slot.rt_deviation_mwh for slot in slot_results), Decimal(0)
        )
        contract_cost = sum((slot.contract_cost for slot in slot_results), Decimal(0))
        da_adjust_cost = sum(
            (slot.da_adjust_cost for slot in slot_results), Decimal(0)
        )
        rt_deviation_cost = sum(
            (slot.rt_deviation_cost for slot in slot_results), Decimal(0)
        )
        total_cost = sum((slot.total_cost for slot in slot_results), Decimal(0))
        ref_cost = sum((slot.ref_cost for slot in slot_results), Decimal(0))
        spread_effect = sum((slot.spread_effect for slot in slot_results), Decimal(0))
        avg_cost = total_cost / q_actual if q_actual != 0 else None

    summary = ReviewSummary(
        slot_count=len(slot_results),
        q_contract=q_contract,
        q_da=q_da,
        q_actual=q_actual,
        da_adjust_mwh=da_adjust_mwh,
        rt_deviation_mwh=rt_deviation_mwh,
        contract_cost=contract_cost,
        da_adjust_cost=da_adjust_cost,
        rt_deviation_cost=rt_deviation_cost,
        total_cost=total_cost,
        ref_cost=ref_cost,
        spread_effect=spread_effect,
        avg_cost=avg_cost,
    )

    spread_rows = [slot for slot in slot_results if slot.spread_effect != 0]
    spread_rows.sort(key=lambda slot: (slot.spread_effect.copy_abs().copy_negate(), slot.slot))
    top_spread = tuple(
        {
            "slot": slot.slot,
            "spread_effect": decimal_text(slot.spread_effect),
            "abs_spread_effect": decimal_text(slot.spread_effect.copy_abs()),
            "display": {"spread_effect": money_text(slot.spread_effect)},
            "source_rows": list(slot.source_rows),
        }
        for slot in spread_rows[:3]
    )
    volume_rows = [slot for slot in slot_results if slot.rt_deviation_mwh != 0]
    volume_rows.sort(key=lambda slot: (-abs(slot.rt_deviation_mwh), slot.slot))
    top_volume = tuple(
        {
            "slot": slot.slot,
            "rt_deviation_mwh": decimal_text(slot.rt_deviation_mwh),
            "abs_rt_deviation_mwh": decimal_text(abs(slot.rt_deviation_mwh)),
            "source_rows": list(slot.source_rows),
        }
        for slot in volume_rows[:3]
    )
    spec = rules.get_model_spec(DEMO_MODEL_ID)
    assumptions = rules.assumptions_dict(spec)
    return ReviewResult(
        summary=summary,
        slots=slot_results,
        top_spread=top_spread,
        top_volume=top_volume,
        assumptions=assumptions,
    )


def check_series(
    series_id: str,
    node: str,
    rows: Sequence[CheckRow],
) -> CheckSeriesResult:
    ordered = sorted(rows, key=lambda row: row.slot)
    seen: set[int] = set()
    for row in ordered:
        if row.slot in seen:
            raise ValueError("检查输入存在重复时段")
        seen.add(row.slot)
    slot_results: list[CheckSlotResult] = []
    total_mwh = Decimal(0)
    total_amount = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 64
        for row in ordered:
            amount = row.energy_mwh * row.price
            total_mwh += row.energy_mwh
            total_amount += amount
            slot_results.append(
                CheckSlotResult(
                    slot=row.slot,
                    energy_mwh=row.energy_mwh,
                    avg_load_mw=row.avg_load_mw,
                    price=row.price,
                    amount=amount,
                    source_rows=row.source_rows,
                )
            )
    return CheckSeriesResult(
        series_id=series_id,
        node=node,
        total_mwh=total_mwh,
        total_amount=total_amount,
        slots=tuple(slot_results),
    )


def check_grid(
    series_nodes: Sequence[tuple[str, str, Sequence[CheckRow]]],
) -> CheckResult:
    results = tuple(
        check_series(series_id, node, rows)
        for series_id, node, rows in series_nodes
    )
    return CheckResult(series=results, notice=CHECK_NOTICE)
