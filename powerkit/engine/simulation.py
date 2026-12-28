"""电力交易教学仿真 v2 核心引擎（峰平谷 3 段集中竞价、滚动撮合与行情推进、96 点多节点最小费用流日前出清、完整科目结算）。"""

from __future__ import annotations

import copy
from decimal import Decimal, ROUND_HALF_UP, localcontext
import hashlib
from typing import Any

from powerkit.models import (
    PowerBlockedError,
    PowerInputError,
    PowerNotFoundError,
    decimal_text,
    money_text,
)
from powerkit.sim_scenarios import (
    DEFAULT_NODES,
    PERIOD_HOURS,
    PERIOD_LABELS,
    PERIODS,
    SIM_NOTICE,
    SLOT_COUNT,
    SLOT_HOURS_DECIMAL,
    SLOT_LABELS_96,
    SLOT_MINUTES,
    slot_period,
)
from powerkit.timegrid import parse_decimal_text

CENTRAL = "central"
ROLLING = "rolling"
DAY_AHEAD = "day_ahead"
STAGES = (CENTRAL, ROLLING, DAY_AHEAD)
ROLES = ("power", "seller")

_STAGE_TITLES = {
    CENTRAL: "月度集中竞价",
    ROLLING: "月度滚动撮合",
    DAY_AHEAD: "日前交易",
}
_ROLE_SIDES = {
    "power": "sell",
    "seller": "buy",
}
_PLAYER_ID = "player"
_PLAYER_NAMES = {
    "power": "本发电企业",
    "seller": "本售电企业",
}
_EPS = Decimal("0.001")
_QUANT_3 = Decimal("0.001")
_QUANT_4 = Decimal("0.0001")
_MAX_CENTRAL_SEGMENTS = 3
_MAX_DA_SEGMENTS = 10
_MAX_SELLER_SLOT_LOAD = Decimal("5000")

_TICK_PERIOD_MIDS: dict[str, int] = {
    "peak": 385,
    "flat": 325,
    "valley": 255,
}
_TICK_NPC_BUYERS: tuple[tuple[str, str, str, str], ...] = (
    ("npc_roll_b1", "市场买方甲", "npc_rload_1", "市场买方负荷甲"),
    ("npc_roll_b2", "市场买方乙", "npc_rload_2", "市场买方负荷乙"),
    ("npc_roll_b3", "市场买方丙", "npc_rload_3", "市场买方负荷丙"),
    ("npc_roll_b4", "市场买方丁", "npc_rload_4", "市场买方负荷丁"),
)
_TICK_NPC_SELLERS: tuple[tuple[str, str, str, str], ...] = (
    ("npc_roll_s1", "市场卖方甲", "npc_rgen_1", "市场卖方机组甲"),
    ("npc_roll_s2", "市场卖方乙", "npc_rgen_2", "市场卖方机组乙"),
    ("npc_roll_s3", "市场卖方丙", "npc_rgen_3", "市场卖方机组丙"),
    ("npc_roll_s4", "市场卖方丁", "npc_rgen_4", "市场卖方机组丁"),
)


def _notice(scenario: dict[str, Any]) -> str:
    text = scenario.get("notice")
    return text if isinstance(text, str) and text else SIM_NOTICE


def _scenario_node_count(scenario: dict[str, Any], state: dict[str, Any] | None = None) -> int:
    if state is not None and isinstance(state.get("node_count"), int) and not isinstance(state.get("node_count"), bool):
        return int(state["node_count"])
    raw = scenario.get("node_count", DEFAULT_NODES)
    return int(raw)


def _scenario_node_ids(scenario: dict[str, Any]) -> list[str]:
    if "node_ids" in scenario and isinstance(scenario["node_ids"], list):
        return [str(x) for x in scenario["node_ids"]]
    return sorted(scenario.get("fuel_prices_yuan_per_ton", {}).keys())


def _scenario_labels_96(scenario: dict[str, Any]) -> list[str]:
    raw = scenario.get("labels_96")
    if isinstance(raw, list) and len(raw) == SLOT_COUNT:
        return [str(x) for x in raw]
    return list(SLOT_LABELS_96)


def _validate_role(scenario: dict[str, Any], role: object) -> str:
    if not isinstance(role, str) or role not in ROLES or role not in scenario.get("roles", {}):
        raise PowerInputError("角色无效，仅支持 power 或 seller", code="INVALID_PARAMS")
    return role


def _validate_period(period: object) -> str:
    if not isinstance(period, str) or period not in PERIODS:
        raise PowerInputError(
            "交易时段无效，仅支持 peak、flat 或 valley",
            code="INVALID_PARAMS",
        )
    return period


def _validate_segment_no(segment: object) -> int:
    if (
        isinstance(segment, bool)
        or not isinstance(segment, int)
        or not (1 <= segment <= _MAX_CENTRAL_SEGMENTS)
    ):
        raise PowerInputError(
            f"分段号 segment 必须是 1–{_MAX_CENTRAL_SEGMENTS} 的整数",
            code="INVALID_PARAMS",
        )
    return segment


def _parse_decimal(
    value: object,
    field_label: str,
    *,
    code: str = "INVALID_PARAMS",
) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise PowerInputError(
            f"{field_label}必须是十进制字符串或整数，不接受浮点数或布尔值",
            code=code,
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise PowerInputError(f"{field_label}必须是有限十进制数", code=code)
        text = format(value, "f")
    else:
        text = value if isinstance(value, str) else str(value)
    try:
        return parse_decimal_text(text, field_label=field_label)
    except ValueError as exc:
        raise PowerInputError(str(exc), code=code) from exc


def _quantize_text(value: Decimal, quant: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 64
        rounded = value.quantize(quant, rounding=ROUND_HALF_UP)
    return decimal_text(rounded)


def _avg_price_text(amount: Decimal, quantity: Decimal) -> str | None:
    if quantity <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 64
        avg = (amount / quantity).quantize(_QUANT_4, rounding=ROUND_HALF_UP)
    return decimal_text(avg)


def _asset_monthly_quota(role: str, asset: dict[str, Any]) -> Decimal:
    if role == "power":
        return Decimal(asset["monthly_quota_mwh"])
    return Decimal(asset["monthly_demand_mwh"])


def _role_assets_by_id(
    scenario: dict[str, Any],
    role: str,
) -> dict[str, dict[str, Any]]:
    return {
        asset["asset_id"]: asset
        for asset in scenario["roles"][role]["assets"]
    }


def _period_list_meta(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    p_weights = scenario["period_weights"]
    return [
        {
            "period": p,
            "key": p,
            "label": PERIOD_LABELS[p],
            "hours": list(PERIOD_HOURS[p]),
            "weight": decimal_text(Decimal(p_weights[p])),
        }
        for p in PERIODS
    ]


def _role_assets_summary_list(
    scenario: dict[str, Any],
    role: str,
) -> list[dict[str, Any]]:
    p_weights = scenario["period_weights"]
    out: list[dict[str, Any]] = []
    with localcontext() as ctx:
        ctx.prec = 64
        for asset in scenario["roles"][role]["assets"]:
            quota = _asset_monthly_quota(role, asset)
            p_limits = {
                p: decimal_text(quota * Decimal(p_weights[p]))
                for p in PERIODS
            }
            out.append(
                {
                    "asset_id": asset["asset_id"],
                    "name": asset["name"],
                    "type": asset.get("type", "customer"),
                    "type_label": asset.get("type_label", "工业用户"),
                    "node": asset["node"],
                    "monthly_quota_mwh": decimal_text(quota),
                    "period_limits": p_limits,
                }
            )
    return out


def _sync_status(state: dict[str, Any]) -> None:
    state["status"] = session_status(state)


def session_status(state: dict[str, Any]) -> str:
    stages = state.get("stages", {})
    if all(stages.get(stage) == "done" for stage in STAGES):
        return "completed"
    return "in_progress"


def stage_summary(scenario: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    _ = scenario
    stages = state["stages"]
    return [
        {
            "stage": stage,
            "title": _STAGE_TITLES[stage],
            "status": stages[stage],
        }
        for stage in STAGES
    ]


def current_stage(state: dict[str, Any]) -> str | None:
    stages = state.get("stages", {})
    for stage in STAGES:
        if stages.get(stage) == "open":
            return stage
    return None


def new_state(
    scenario: dict[str, Any],
    role: str,
    session_id: str,
    created_at: str,
) -> dict[str, Any]:
    checked_role = _validate_role(scenario, role)
    if not isinstance(session_id, str) or not session_id.strip():
        raise PowerInputError("session_id 不能为空", code="INVALID_PARAMS")
    if not isinstance(created_at, str) or not created_at.strip():
        raise PowerInputError("created_at 不能为空", code="INVALID_PARAMS")

    node_count = _scenario_node_count(scenario)
    seq = 1

    central_bids: list[dict[str, Any]] = []
    for item in scenario.get("npc_central_bids", ()):
        qty = decimal_text(Decimal(item["quantity_mwh"]))
        price = decimal_text(Decimal(item["price_yuan_mwh"]))
        central_bids.append(
            {
                "bid_id": f"bid-{seq:06d}",
                "seq": seq,
                "owner": "npc",
                "participant_id": item["participant_id"],
                "participant_name": item["participant_name"],
                "asset_id": item["asset_id"],
                "asset_name": item["asset_name"],
                "node": item.get("node", "A"),
                "period": item["period"],
                "segment": int(item["segment"]),
                "side": item["side"],
                "quantity_mwh": qty,
                "price_yuan_mwh": price,
                "filled_mwh": "0",
                "remaining_mwh": qty,
                "status": "active",
            }
        )
        seq += 1

    rolling_orders: list[dict[str, Any]] = []
    for item in scenario.get("npc_rolling_orders", ()):
        qty = decimal_text(Decimal(item["quantity_mwh"]))
        price = decimal_text(Decimal(item["price_yuan_mwh"]))
        rolling_orders.append(
            {
                "order_id": f"order-{seq:06d}",
                "seq": seq,
                "step": 0,
                "owner": "npc",
                "participant_id": item["participant_id"],
                "participant_name": item["participant_name"],
                "asset_id": item["asset_id"],
                "asset_name": item["asset_name"],
                "node": item.get("node", "A"),
                "period": item["period"],
                "side": item["side"],
                "quantity_mwh": qty,
                "price_yuan_mwh": price,
                "filled_mwh": "0",
                "remaining_mwh": qty,
                "status": "active",
            }
        )
        seq += 1

    return {
        "session_id": session_id,
        "scenario_id": scenario["scenario_id"],
        "scenario_version": scenario["version"],
        "node_count": node_count,
        "role": checked_role,
        "created_at": created_at,
        "updated_at": created_at,
        "status": "in_progress",
        "stages": {
            CENTRAL: "open",
            ROLLING: "locked",
            DAY_AHEAD: "locked",
        },
        "next_seq": seq,
        "central": {
            "bids": central_bids,
            "result": None,
        },
        "rolling": {
            "step": 0,
            "orders": rolling_orders,
            "trades": [],
            "result": None,
        },
        "day_ahead": {
            "submission": None,
            "result": None,
        },
    }


def assets_view(scenario: dict[str, Any], role: str) -> dict[str, Any]:
    checked_role = _validate_role(scenario, role)
    role_cfg = scenario["roles"][checked_role]
    node_count = _scenario_node_count(scenario)
    node_ids = _scenario_node_ids(scenario)
    nodes_info = copy.deepcopy(
        scenario.get(
            "nodes",
            [
                {
                    "node_id": nid,
                    "fuel_price_yuan_per_ton": scenario["fuel_prices_yuan_per_ton"][nid],
                }
                for nid in node_ids
            ],
        )
    )

    with localcontext() as ctx:
        ctx.prec = 64
        if checked_role == "power":
            public_assets: list[dict[str, Any]] = []
            total_cap = Decimal(0)
            for asset in role_cfg["assets"]:
                item = {
                    k: copy.deepcopy(v)
                    for k, v in asset.items()
                    if k != "actual_mw_96"
                }
                public_assets.append(item)
                total_cap += Decimal(asset["capacity_mw"])
            return {
                "role": checked_role,
                "label": role_cfg["label"],
                "tag": role_cfg["tag"],
                "description": role_cfg["description"],
                "summary": role_cfg.get("summary", ""),
                "node_count": node_count,
                "node_ids": node_ids,
                "nodes": nodes_info,
                "monthly_quota_mwh": decimal_text(Decimal(role_cfg["monthly_quota_mwh"])),
                "total_capacity_mw": decimal_text(total_cap),
                "fuel_prices_yuan_per_ton": copy.deepcopy(
                    scenario.get("fuel_prices_yuan_per_ton", {})
                ),
                "assets": public_assets,
                "notice": _notice(scenario),
            }

        public_users: list[dict[str, Any]] = []
        for user in role_cfg["assets"]:
            item = {
                k: copy.deepcopy(v)
                for k, v in user.items()
                if k != "actual_load_96_mw"
            }
            public_users.append(item)

        typical_day_96 = [
            decimal_text(
                sum(
                    (Decimal(u["typical_load_96_mw"][idx]) for u in public_users),
                    Decimal(0),
                )
            )
            for idx in range(SLOT_COUNT)
        ]
        typical_day_mwh = sum(
            (Decimal(mw) * SLOT_HOURS_DECIMAL for mw in typical_day_96),
            Decimal(0),
        )
        return {
            "role": checked_role,
            "label": role_cfg["label"],
            "tag": role_cfg["tag"],
            "description": role_cfg["description"],
            "summary": role_cfg.get("summary", ""),
            "node_count": node_count,
            "node_ids": node_ids,
            "nodes": nodes_info,
            "monthly_quota_mwh": decimal_text(Decimal(role_cfg["monthly_quota_mwh"])),
            "retail_price_yuan_mwh": decimal_text(
                Decimal(role_cfg["retail_price_yuan_mwh"])
            ),
            "typical_day_mw_96": typical_day_96,
            "typical_day_mwh": decimal_text(typical_day_mwh),
            "assets": public_users,
            "notice": _notice(scenario),
        }


def market_view(scenario: dict[str, Any]) -> dict[str, Any]:
    node_count = _scenario_node_count(scenario)
    node_ids = _scenario_node_ids(scenario)
    labels = _scenario_labels_96(scenario)
    nodes_info = copy.deepcopy(
        scenario.get(
            "nodes",
            [
                {
                    "node_id": nid,
                    "fuel_price_yuan_per_ton": scenario["fuel_prices_yuan_per_ton"][nid],
                }
                for nid in node_ids
            ],
        )
    )

    with localcontext() as ctx:
        ctx.prec = 64
        node_loads = scenario["node_load_forecast_96"]
        total_load_96 = [
            decimal_text(
                sum((Decimal(node_loads[nid][idx]) for nid in node_ids), Decimal(0))
            )
            for idx in range(SLOT_COUNT)
        ]

    return {
        "scenario_id": scenario["scenario_id"],
        "version": scenario["version"],
        "title": scenario["title"],
        "month": scenario["month"],
        "days": int(scenario["days"]),
        "node_count": node_count,
        "node_ids": node_ids,
        "nodes": nodes_info,
        "intervals": SLOT_COUNT,
        "slot_minutes": SLOT_MINUTES,
        "labels": labels,
        "price_min": decimal_text(Decimal(scenario["price_min"])),
        "price_max": decimal_text(Decimal(scenario["price_max"])),
        "shortage_price_yuan_mwh": decimal_text(
            Decimal(scenario["shortage_price_yuan_mwh"])
        ),
        "price_forecast_96": list(scenario["price_forecast_96"]),
        "contract_weights_96": list(scenario["contract_weights_96"]),
        "period_weights": copy.deepcopy(scenario["period_weights"]),
        "period_definitions": _period_list_meta(scenario),
        "node_load_forecast_96": copy.deepcopy(node_loads),
        "total_load_forecast_96": total_load_96,
        "node_renewable_forecast_96": copy.deepcopy(
            scenario["node_renewable_forecast_96"]
        ),
        "line_limits": copy.deepcopy(scenario["line_limits"]),
        "fuel_prices_yuan_per_ton": copy.deepcopy(scenario["fuel_prices_yuan_per_ton"]),
        "notice": _notice(scenario),
    }


def contract_totals(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    natural_side = _ROLE_SIDES[role]
    role_assets = scenario["roles"][role]["assets"]
    asset_ids = [a["asset_id"] for a in role_assets]

    central_by_asset: dict[str, list[Decimal]] = {
        aid: [Decimal(0), Decimal(0)] for aid in asset_ids
    }
    rolling_by_asset: dict[str, list[Decimal]] = {
        aid: [Decimal(0), Decimal(0)] for aid in asset_ids
    }

    with localcontext() as ctx:
        ctx.prec = 64
        central_res = state["central"].get("result")
        if central_res is not None:
            own_by_asset = central_res.get("own", {}).get("by_asset", {})
            for aid in asset_ids:
                info = own_by_asset.get(aid)
                if info is not None:
                    central_by_asset[aid][0] += Decimal(info["filled_mwh"])
                    central_by_asset[aid][1] += Decimal(info["amount_yuan"])

        for trade in state["rolling"]["trades"]:
            qty = Decimal(trade["quantity_mwh"])
            amt = Decimal(trade["amount_yuan"])
            if trade.get("buyer_participant_id") == _PLAYER_ID:
                b_aid = trade.get("buyer_asset_id")
                if isinstance(b_aid, str) and b_aid in rolling_by_asset:
                    sign = Decimal(1) if natural_side == "buy" else Decimal(-1)
                    rolling_by_asset[b_aid][0] += sign * qty
                    rolling_by_asset[b_aid][1] += sign * amt
            if trade.get("seller_participant_id") == _PLAYER_ID:
                s_aid = trade.get("seller_asset_id")
                if isinstance(s_aid, str) and s_aid in rolling_by_asset:
                    sign = Decimal(1) if natural_side == "sell" else Decimal(-1)
                    rolling_by_asset[s_aid][0] += sign * qty
                    rolling_by_asset[s_aid][1] += sign * amt

        central_qty = sum((central_by_asset[aid][0] for aid in asset_ids), Decimal(0))
        central_amt = sum((central_by_asset[aid][1] for aid in asset_ids), Decimal(0))
        rolling_qty = sum((rolling_by_asset[aid][0] for aid in asset_ids), Decimal(0))
        rolling_amt = sum((rolling_by_asset[aid][1] for aid in asset_ids), Decimal(0))
        total_qty = central_qty + rolling_qty
        total_amt = central_amt + rolling_amt

        by_asset_out = {
            aid: {
                "quantity_mwh": decimal_text(
                    central_by_asset[aid][0] + rolling_by_asset[aid][0]
                ),
                "amount_yuan": decimal_text(
                    central_by_asset[aid][1] + rolling_by_asset[aid][1]
                ),
                "central_quantity_mwh": decimal_text(central_by_asset[aid][0]),
                "central_amount_yuan": decimal_text(central_by_asset[aid][1]),
                "rolling_quantity_mwh": decimal_text(rolling_by_asset[aid][0]),
                "rolling_amount_yuan": decimal_text(rolling_by_asset[aid][1]),
            }
            for aid in asset_ids
        }

    return {
        "quantity_mwh": decimal_text(total_qty),
        "amount_yuan": decimal_text(total_amt),
        "central_quantity_mwh": decimal_text(central_qty),
        "central_amount_yuan": decimal_text(central_amt),
        "rolling_quantity_mwh": decimal_text(rolling_qty),
        "rolling_amount_yuan": decimal_text(rolling_amt),
        "by_asset": by_asset_out,
    }


# ---------------------------------------------------------------------------
# Stage 1: 月度集中竞价（3 段 × 机组/客户 × 峰平谷）
# ---------------------------------------------------------------------------


def _central_quota_details(
    scenario: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    role = state["role"]
    role_assets = scenario["roles"][role]["assets"]
    p_weights = scenario["period_weights"]
    player_active_or_done = [
        b
        for b in state["central"]["bids"]
        if b["owner"] == "player" and b["status"] != "cancelled"
    ]

    with localcontext() as ctx:
        ctx.prec = 64
        total_monthly = Decimal(scenario["roles"][role]["monthly_quota_mwh"])
        by_asset: dict[str, Any] = {}
        total_used = Decimal(0)

        for asset in role_assets:
            aid = asset["asset_id"]
            a_monthly = _asset_monthly_quota(role, asset)
            a_bids = [b for b in player_active_or_done if b["asset_id"] == aid]
            a_used = sum((Decimal(b["quantity_mwh"]) for b in a_bids), Decimal(0))
            a_avail = max(Decimal(0), a_monthly - a_used)
            total_used += a_used

            by_period: dict[str, Any] = {}
            for p in PERIODS:
                p_lim = a_monthly * Decimal(p_weights[p])
                p_dec = sum(
                    (Decimal(b["quantity_mwh"]) for b in a_bids if b["period"] == p),
                    Decimal(0),
                )
                by_period[p] = {
                    "period_limit_mwh": decimal_text(p_lim),
                    "declared_mwh": decimal_text(p_dec),
                }

            by_asset[aid] = {
                "asset_id": aid,
                "monthly_mwh": decimal_text(a_monthly),
                "used_mwh": decimal_text(a_used),
                "available_mwh": decimal_text(a_avail),
                "by_period": by_period,
            }

        total_avail = max(Decimal(0), total_monthly - total_used)

    return {
        "monthly_mwh": decimal_text(total_monthly),
        "used_mwh": decimal_text(total_used),
        "available_mwh": decimal_text(total_avail),
        "by_asset": by_asset,
    }


def central_view(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    side = _ROLE_SIDES[role]
    node_count = _scenario_node_count(scenario, state)
    assets_by_id = _role_assets_by_id(scenario, role)
    quota = _central_quota_details(scenario, state)
    result = state["central"]["result"]

    clearing_prices: dict[str, Decimal | None] = {p: None for p in PERIODS}
    if result is not None:
        for p in PERIODS:
            raw_cp = result.get("periods", {}).get(p, {}).get("clearing_price_yuan_mwh")
            clearing_prices[p] = Decimal(raw_cp) if raw_cp is not None else None

    player_bids = sorted(
        (b for b in state["central"]["bids"] if b["owner"] == "player"),
        key=lambda b: int(b["seq"]),
    )

    declarations: list[dict[str, Any]] = []
    cancellations: list[dict[str, Any]] = []
    completed: list[dict[str, Any]] = []

    with localcontext() as ctx:
        ctx.prec = 64
        for bid in player_bids:
            aid = bid["asset_id"]
            p = bid["period"]
            filled = Decimal(bid["filled_mwh"])
            cp = clearing_prices.get(p)
            amount = (
                filled * cp
                if result is not None and cp is not None and filled > 0
                else Decimal(0)
            )
            node = bid.get("node") or assets_by_id.get(aid, {}).get("node", "A")
            rec = {
                "bid_id": bid["bid_id"],
                "seq": int(bid["seq"]),
                "asset_id": aid,
                "asset_name": bid["asset_name"],
                "node": node,
                "period": p,
                "period_label": PERIOD_LABELS[p],
                "segment": int(bid["segment"]),
                "side": bid["side"],
                "quantity_mwh": bid["quantity_mwh"],
                "price_yuan_mwh": bid["price_yuan_mwh"],
                "filled_mwh": bid["filled_mwh"],
                "remaining_mwh": bid["remaining_mwh"],
                "status": bid["status"],
                "amount_yuan": decimal_text(amount),
            }
            declarations.append(rec)
            if bid["status"] == "cancelled":
                cancellations.append(copy.deepcopy(rec))
            if filled > 0:
                completed.append(copy.deepcopy(rec))

        # Position summary (non-cancelled bids count toward declared_mwh)
        valid_recs = [r for r in declarations if r["status"] != "cancelled"]

        def _summarize_recs(subset: list[dict[str, Any]]) -> dict[str, Any]:
            dec_q = sum((Decimal(r["quantity_mwh"]) for r in subset), Decimal(0))
            fil_q = (
                sum((Decimal(r["filled_mwh"]) for r in subset), Decimal(0))
                if result is not None
                else Decimal(0)
            )
            unf_q = dec_q - fil_q
            fil_amt = (
                sum((Decimal(r["amount_yuan"]) for r in subset), Decimal(0))
                if result is not None
                else Decimal(0)
            )
            return {
                "declared_mwh": decimal_text(dec_q),
                "filled_mwh": decimal_text(fil_q),
                "unfilled_mwh": decimal_text(unf_q),
                "filled_amount_yuan": decimal_text(fil_amt),
                "filled_avg_price_yuan_mwh": _avg_price_text(fil_amt, fil_q),
            }

        pos_overall = _summarize_recs(valid_recs)
        pos_by_period = {
            p: _summarize_recs([r for r in valid_recs if r["period"] == p])
            for p in PERIODS
        }
        pos_by_asset = {
            aid: _summarize_recs([r for r in valid_recs if r["asset_id"] == aid])
            for aid in assets_by_id
        }
        position = {
            **pos_overall,
            "by_period": pos_by_period,
            "by_asset": pos_by_asset,
        }

    return {
        "stage": CENTRAL,
        "title": _STAGE_TITLES[CENTRAL],
        "status": state["stages"][CENTRAL],
        "role": role,
        "side": side,
        "node_count": node_count,
        "assets": _role_assets_summary_list(scenario, role),
        "periods": _period_list_meta(scenario),
        "max_segments_per_asset_period": _MAX_CENTRAL_SEGMENTS,
        "quota": quota,
        "records": {
            "declarations": declarations,
            "cancellations": cancellations,
            "completed": completed,
        },
        "position": position,
        "result": copy.deepcopy(result),
        "notice": _notice(scenario),
    }


def add_central_bid(
    scenario: dict[str, Any],
    state: dict[str, Any],
    asset_id: str,
    period: str,
    segment: int,
    quantity_mwh: object,
    price_yuan_mwh: object,
) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(CENTRAL) != "open":
        raise PowerBlockedError("当前阶段不可申报", code="STAGE_LOCKED")

    assets_by_id = _role_assets_by_id(scenario, role)
    if not isinstance(asset_id, str) or asset_id not in assets_by_id:
        raise PowerInputError("资产无效或不属于当前角色", code="INVALID_PARAMS")
    checked_period = _validate_period(period)
    checked_segment = _validate_segment_no(segment)

    qty = _parse_decimal(quantity_mwh, "申报电量")
    price = _parse_decimal(price_yuan_mwh, "申报价格")
    p_min = Decimal(scenario["price_min"])
    p_max = Decimal(scenario["price_max"])

    if qty <= 0:
        raise PowerInputError("申报电量必须大于 0", code="INVALID_PARAMS")
    if not (p_min <= price <= p_max):
        raise PowerInputError(
            f"申报价格必须在 {decimal_text(p_min)}–{decimal_text(p_max)} 元/MWh 之间",
            code="INVALID_PARAMS",
        )

    duplicate = any(
        b["owner"] == "player"
        and b["status"] != "cancelled"
        and b["asset_id"] == asset_id
        and b["period"] == checked_period
        and int(b["segment"]) == checked_segment
        for b in state["central"]["bids"]
    )
    if duplicate:
        raise PowerInputError(
            f"资产 {asset_id} 在 {PERIOD_LABELS[checked_period]} 第 {checked_segment} 段已有有效申报",
            code="BID_LIMIT",
        )

    asset = assets_by_id[asset_id]
    with localcontext() as ctx:
        ctx.prec = 64
        asset_quota = _asset_monthly_quota(role, asset)
        asset_used = sum(
            (
                Decimal(b["quantity_mwh"])
                for b in state["central"]["bids"]
                if b["owner"] == "player"
                and b["status"] != "cancelled"
                and b["asset_id"] == asset_id
            ),
            Decimal(0),
        )
        if asset_used + qty > asset_quota:
            raise PowerInputError(
                f"资产 {asset_id} 累计申报电量超过月度额度 {decimal_text(asset_quota)} MWh",
                code="QUOTA_EXCEEDED",
            )

    seq = int(state["next_seq"])
    state["next_seq"] = seq + 1
    qty_text = decimal_text(qty)
    state["central"]["bids"].append(
        {
            "bid_id": f"bid-{seq:06d}",
            "seq": seq,
            "owner": "player",
            "participant_id": _PLAYER_ID,
            "participant_name": _PLAYER_NAMES[role],
            "asset_id": asset_id,
            "asset_name": asset["name"],
            "node": asset["node"],
            "period": checked_period,
            "segment": checked_segment,
            "side": _ROLE_SIDES[role],
            "quantity_mwh": qty_text,
            "price_yuan_mwh": decimal_text(price),
            "filled_mwh": "0",
            "remaining_mwh": qty_text,
            "status": "active",
        }
    )
    return central_view(scenario, state)


def cancel_central_bid(
    scenario: dict[str, Any],
    state: dict[str, Any],
    bid_id: str,
) -> dict[str, Any]:
    _validate_role(scenario, state["role"])
    if state["stages"].get(CENTRAL) != "open":
        raise PowerBlockedError("当前阶段不可撤单", code="STAGE_LOCKED")
    if not isinstance(bid_id, str) or not bid_id:
        raise PowerNotFoundError("申报不存在", code="NOT_FOUND")

    target = next(
        (
            b
            for b in state["central"]["bids"]
            if b["owner"] == "player" and b["bid_id"] == bid_id
        ),
        None,
    )
    if target is None:
        raise PowerNotFoundError("申报不存在", code="NOT_FOUND")
    if target["status"] != "active":
        raise PowerInputError("只能撤销未成交的申报", code="NOT_CANCELLABLE")

    target["status"] = "cancelled"
    target["remaining_mwh"] = "0"
    return central_view(scenario, state)


def _build_price_curve(
    bids: list[dict[str, Any]],
    *,
    descending: bool,
) -> list[dict[str, str]]:
    grouped: dict[Decimal, Decimal] = {}
    with localcontext() as ctx:
        ctx.prec = 64
        for bid in bids:
            price = Decimal(bid["price_yuan_mwh"])
            grouped[price] = grouped.get(price, Decimal(0)) + Decimal(bid["quantity_mwh"])
        ordered_prices = sorted(grouped.keys(), reverse=descending)
        curve: list[dict[str, str]] = []
        cumulative = Decimal(0)
        for price in ordered_prices:
            qty = grouped[price]
            cumulative += qty
            curve.append(
                {
                    "price_yuan_mwh": decimal_text(price),
                    "quantity_mwh": decimal_text(qty),
                    "cumulative_mwh": decimal_text(cumulative),
                }
            )
    return curve


def clear_central(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(CENTRAL) != "open":
        raise PowerBlockedError("当前阶段不可出清", code="STAGE_LOCKED")

    all_bids = state["central"]["bids"]
    has_player_active = any(
        b["owner"] == "player" and b["status"] == "active" for b in all_bids
    )
    if not has_player_active:
        raise PowerInputError("请先提交至少一笔有效申报", code="NO_BIDS")

    side = _ROLE_SIDES[role]
    asset_ids = [a["asset_id"] for a in scenario["roles"][role]["assets"]]

    with localcontext() as ctx:
        ctx.prec = 64
        periods_out: dict[str, Any] = {}
        total_own_filled = Decimal(0)
        total_own_amount = Decimal(0)
        total_own_by_asset: dict[str, list[Decimal]] = {
            aid: [Decimal(0), Decimal(0)] for aid in asset_ids
        }
        summary_matched_mwh = Decimal(0)
        summary_matched_amount = Decimal(0)

        for period in PERIODS:
            p_active = [
                b
                for b in all_bids
                if b["status"] == "active" and b["period"] == period
            ]
            active_sells = sorted(
                (b for b in p_active if b["side"] == "sell"),
                key=lambda b: (Decimal(b["price_yuan_mwh"]), int(b["seq"])),
            )
            active_buys = sorted(
                (b for b in p_active if b["side"] == "buy"),
                key=lambda b: (-Decimal(b["price_yuan_mwh"]), int(b["seq"])),
            )

            supply_curve = _build_price_curve(active_sells, descending=False)
            demand_curve = _build_price_curve(active_buys, descending=True)

            rem_sells = [Decimal(b["quantity_mwh"]) for b in active_sells]
            rem_buys = [Decimal(b["quantity_mwh"]) for b in active_buys]
            filled_by_id: dict[str, Decimal] = {}
            raw_matches: list[tuple[dict[str, Any], dict[str, Any], Decimal]] = []
            marginal_sell_price: Decimal | None = None

            i = 0
            j = 0
            while i < len(active_sells) and j < len(active_buys):
                sell_bid = active_sells[i]
                buy_bid = active_buys[j]
                sell_price = Decimal(sell_bid["price_yuan_mwh"])
                buy_price = Decimal(buy_bid["price_yuan_mwh"])
                if sell_price > buy_price:
                    break
                lot = min(rem_sells[i], rem_buys[j])
                if lot > 0:
                    rem_sells[i] -= lot
                    rem_buys[j] -= lot
                    filled_by_id[sell_bid["bid_id"]] = (
                        filled_by_id.get(sell_bid["bid_id"], Decimal(0)) + lot
                    )
                    filled_by_id[buy_bid["bid_id"]] = (
                        filled_by_id.get(buy_bid["bid_id"], Decimal(0)) + lot
                    )
                    raw_matches.append((sell_bid, buy_bid, lot))
                    marginal_sell_price = sell_price
                if rem_sells[i] == 0:
                    i += 1
                if rem_buys[j] == 0:
                    j += 1

            if not raw_matches or marginal_sell_price is None:
                clearing_price: Decimal | None = None
                p_matched_mwh = Decimal(0)
                p_matched_amt = Decimal(0)
            else:
                clearing_price = marginal_sell_price
                p_matched_mwh = sum((m[2] for m in raw_matches), Decimal(0))
                p_matched_amt = p_matched_mwh * clearing_price

            for bid in p_active:
                qty = Decimal(bid["quantity_mwh"])
                filled = filled_by_id.get(bid["bid_id"], Decimal(0))
                rem = qty - filled
                bid["filled_mwh"] = decimal_text(filled)
                bid["remaining_mwh"] = decimal_text(rem)
                if filled == 0:
                    bid["status"] = "unmatched"
                elif rem == 0:
                    bid["status"] = "filled"
                else:
                    bid["status"] = "partial"

            p_trades: list[dict[str, Any]] = []
            if clearing_price is not None:
                cp_text = decimal_text(clearing_price)
                for sell_bid, buy_bid, lot in raw_matches:
                    t_seq = int(state["next_seq"])
                    state["next_seq"] = t_seq + 1
                    p_trades.append(
                        {
                            "trade_id": f"ctrade-{t_seq:06d}",
                            "price_yuan_mwh": cp_text,
                            "quantity_mwh": decimal_text(lot),
                            "amount_yuan": decimal_text(lot * clearing_price),
                            "buyer_bid_id": buy_bid["bid_id"],
                            "seller_bid_id": sell_bid["bid_id"],
                            "buyer_name": buy_bid["participant_name"],
                            "seller_name": sell_bid["participant_name"],
                            "buyer_asset_id": buy_bid["asset_id"],
                            "seller_asset_id": sell_bid["asset_id"],
                        }
                    )

            p_own_by_asset: dict[str, dict[str, str]] = {}
            p_own_filled = Decimal(0)
            p_own_amt = Decimal(0)
            for aid in asset_ids:
                a_filled = sum(
                    (
                        Decimal(b["filled_mwh"])
                        for b in p_active
                        if b["owner"] == "player" and b["asset_id"] == aid
                    ),
                    Decimal(0),
                )
                a_amt = (
                    a_filled * clearing_price
                    if clearing_price is not None and a_filled > 0
                    else Decimal(0)
                )
                p_own_by_asset[aid] = {
                    "filled_mwh": decimal_text(a_filled),
                    "amount_yuan": decimal_text(a_amt),
                }
                p_own_filled += a_filled
                p_own_amt += a_amt
                total_own_by_asset[aid][0] += a_filled
                total_own_by_asset[aid][1] += a_amt

            total_own_filled += p_own_filled
            total_own_amount += p_own_amt
            summary_matched_mwh += p_matched_mwh
            summary_matched_amount += p_matched_amt

            periods_out[period] = {
                "period": period,
                "label": PERIOD_LABELS[period],
                "clearing_price_yuan_mwh": (
                    decimal_text(clearing_price) if clearing_price is not None else None
                ),
                "matched_mwh": decimal_text(p_matched_mwh),
                "matched_amount_yuan": decimal_text(p_matched_amt),
                "no_trade": clearing_price is None,
                "own": {
                    "side": side,
                    "filled_mwh": decimal_text(p_own_filled),
                    "amount_yuan": decimal_text(p_own_amt),
                    "avg_price_yuan_mwh": _avg_price_text(p_own_amt, p_own_filled),
                    "by_asset": p_own_by_asset,
                },
                "supply_curve": supply_curve,
                "demand_curve": demand_curve,
                "trades": p_trades,
            }

        non_cancelled_bid_count = sum(
            1 for b in all_bids if b["status"] != "cancelled"
        )
        result_obj = {
            "periods": periods_out,
            "own": {
                "side": side,
                "filled_mwh": decimal_text(total_own_filled),
                "amount_yuan": decimal_text(total_own_amount),
                "avg_price_yuan_mwh": _avg_price_text(
                    total_own_amount, total_own_filled
                ),
                "by_period": {
                    p: {
                        "filled_mwh": periods_out[p]["own"]["filled_mwh"],
                        "amount_yuan": periods_out[p]["own"]["amount_yuan"],
                    }
                    for p in PERIODS
                },
                "by_asset": {
                    aid: {
                        "filled_mwh": decimal_text(total_own_by_asset[aid][0]),
                        "amount_yuan": decimal_text(total_own_by_asset[aid][1]),
                    }
                    for aid in asset_ids
                },
            },
            "summary": {
                "matched_mwh": decimal_text(summary_matched_mwh),
                "matched_amount_yuan": decimal_text(summary_matched_amount),
                "bid_count": non_cancelled_bid_count,
            },
        }

    state["central"]["result"] = result_obj
    state["stages"][CENTRAL] = "done"
    if state["stages"].get(ROLLING) == "locked":
        state["stages"][ROLLING] = "open"
    _sync_status(state)
    return central_view(scenario, state)


# ---------------------------------------------------------------------------
# Stage 2: 月度滚动撮合（峰平谷 / 机组 / 实时 tick / 图表 / 分解曲线 / 记录）
# ---------------------------------------------------------------------------


def _rolling_quota_details(
    scenario: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    role = state["role"]
    role_assets = scenario["roles"][role]["assets"]
    p_weights = scenario["period_weights"]
    central_bids = state["central"]["bids"]
    rolling_orders = state["rolling"]["orders"]
    rolling_trades = state["rolling"]["trades"]

    with localcontext() as ctx:
        ctx.prec = 64
        monthly_total = Decimal(scenario["roles"][role]["monthly_quota_mwh"])
        by_asset: dict[str, Any] = {}

        for asset in role_assets:
            aid = asset["asset_id"]
            a_monthly = _asset_monthly_quota(role, asset)
            periods_map: dict[str, Any] = {}
            for p in PERIODS:
                p_lim = a_monthly * Decimal(p_weights[p])
                side_info: dict[str, Any] = {}
                for side in ("buy", "sell"):
                    central_filled = sum(
                        (
                            Decimal(b["filled_mwh"])
                            for b in central_bids
                            if b["owner"] == "player"
                            and b["status"] != "cancelled"
                            and b["asset_id"] == aid
                            and b["period"] == p
                            and b["side"] == side
                        ),
                        Decimal(0),
                    )
                    if side == "buy":
                        roll_filled = sum(
                            (
                                Decimal(t["quantity_mwh"])
                                for t in rolling_trades
                                if t["period"] == p
                                and t.get("buyer_participant_id") == _PLAYER_ID
                                and t.get("buyer_asset_id") == aid
                            ),
                            Decimal(0),
                        )
                    else:
                        roll_filled = sum(
                            (
                                Decimal(t["quantity_mwh"])
                                for t in rolling_trades
                                if t["period"] == p
                                and t.get("seller_participant_id") == _PLAYER_ID
                                and t.get("seller_asset_id") == aid
                            ),
                            Decimal(0),
                        )
                    roll_open_rem = sum(
                        (
                            Decimal(o["remaining_mwh"])
                            for o in rolling_orders
                            if o["owner"] == "player"
                            and o["asset_id"] == aid
                            and o["period"] == p
                            and o["side"] == side
                            and o["status"] in ("active", "partial")
                        ),
                        Decimal(0),
                    )
                    used = central_filled + roll_filled + roll_open_rem
                    avail = max(Decimal(0), p_lim - used)
                    side_info[side] = {
                        "period_limit_mwh": decimal_text(p_lim),
                        "used_mwh": decimal_text(used),
                        "available_mwh": decimal_text(avail),
                    }
                periods_map[p] = {
                    "period_limit_mwh": decimal_text(p_lim),
                    "buy": side_info["buy"],
                    "sell": side_info["sell"],
                }

            by_asset[aid] = {
                "asset_id": aid,
                "name": asset["name"],
                "monthly_mwh": decimal_text(a_monthly),
                "periods": periods_map,
            }

    return {
        "monthly_mwh": decimal_text(monthly_total),
        "by_asset": by_asset,
    }


def _record_rolling_trade(
    state: dict[str, Any],
    *,
    step: int,
    period: str,
    buyer: dict[str, Any],
    seller: dict[str, Any],
    fill_qty: Decimal,
    trade_price: Decimal,
) -> None:
    trade_amt = fill_qty * trade_price
    trade_seq = int(state["next_seq"])
    state["next_seq"] = trade_seq + 1
    mine = (
        buyer["participant_id"] == _PLAYER_ID
        or seller["participant_id"] == _PLAYER_ID
    )
    state["rolling"]["trades"].append(
        {
            "trade_id": f"trade-{trade_seq:06d}",
            "seq": trade_seq,
            "step": step,
            "period": period,
            "price_yuan_mwh": decimal_text(trade_price),
            "quantity_mwh": decimal_text(fill_qty),
            "amount_yuan": decimal_text(trade_amt),
            "buyer_order_id": buyer["order_id"],
            "seller_order_id": seller["order_id"],
            "buyer_participant_id": buyer["participant_id"],
            "buyer_name": buyer["participant_name"],
            "seller_participant_id": seller["participant_id"],
            "seller_name": seller["participant_name"],
            "buyer_asset_id": buyer["asset_id"],
            "seller_asset_id": seller["asset_id"],
            "mine": mine,
        }
    )


def _match_incoming_rolling_order(
    state: dict[str, Any],
    incoming: dict[str, Any],
    *,
    step: int,
) -> None:
    direction = incoming["side"]
    period = incoming["period"]
    opposite_side = "buy" if direction == "sell" else "sell"

    with localcontext() as ctx:
        ctx.prec = 64
        price = Decimal(incoming["price_yuan_mwh"])
        new_rem = Decimal(incoming["remaining_mwh"])
        new_filled = Decimal(incoming["filled_mwh"])

        candidates = [
            o
            for o in state["rolling"]["orders"]
            if o is not incoming
            and o["period"] == period
            and o["side"] == opposite_side
            and o["status"] in ("active", "partial")
            and Decimal(o["remaining_mwh"]) > 0
            and not (
                incoming["participant_id"] == _PLAYER_ID
                and o["participant_id"] == _PLAYER_ID
            )
        ]
        if direction == "sell":
            candidates.sort(
                key=lambda o: (-Decimal(o["price_yuan_mwh"]), int(o["seq"]))
            )
        else:
            candidates.sort(
                key=lambda o: (Decimal(o["price_yuan_mwh"]), int(o["seq"]))
            )

        for cand in candidates:
            if new_rem <= 0:
                break
            cand_price = Decimal(cand["price_yuan_mwh"])
            if direction == "sell" and cand_price < price:
                break
            if direction == "buy" and cand_price > price:
                break

            cand_rem = Decimal(cand["remaining_mwh"])
            cand_filled = Decimal(cand["filled_mwh"])
            fill_qty = min(new_rem, cand_rem)
            if fill_qty <= 0:
                continue

            # 被动方为较早在簿（seq 更小）的委托
            passive = cand if int(cand["seq"]) < int(incoming["seq"]) else incoming
            trade_price = Decimal(passive["price_yuan_mwh"])
            buyer = incoming if direction == "buy" else cand
            seller = cand if direction == "buy" else incoming

            _record_rolling_trade(
                state,
                step=step,
                period=period,
                buyer=buyer,
                seller=seller,
                fill_qty=fill_qty,
                trade_price=trade_price,
            )

            new_rem -= fill_qty
            new_filled += fill_qty
            cand_rem -= fill_qty
            cand_filled += fill_qty
            cand["filled_mwh"] = decimal_text(cand_filled)
            cand["remaining_mwh"] = decimal_text(cand_rem)
            cand["status"] = "filled" if cand_rem == 0 else "partial"

        incoming["filled_mwh"] = decimal_text(new_filled)
        incoming["remaining_mwh"] = decimal_text(new_rem)
        if new_rem == 0:
            incoming["status"] = "filled"
        elif new_filled > 0:
            incoming["status"] = "partial"
        else:
            incoming["status"] = "active"


def _sweep_period_book(
    state: dict[str, Any],
    period: str,
    *,
    step: int,
) -> None:
    with localcontext() as ctx:
        ctx.prec = 64
        while True:
            buys = sorted(
                (
                    o
                    for o in state["rolling"]["orders"]
                    if o["period"] == period
                    and o["side"] == "buy"
                    and o["status"] in ("active", "partial")
                    and Decimal(o["remaining_mwh"]) > 0
                ),
                key=lambda o: (-Decimal(o["price_yuan_mwh"]), int(o["seq"])),
            )
            sells = sorted(
                (
                    o
                    for o in state["rolling"]["orders"]
                    if o["period"] == period
                    and o["side"] == "sell"
                    and o["status"] in ("active", "partial")
                    and Decimal(o["remaining_mwh"]) > 0
                ),
                key=lambda o: (Decimal(o["price_yuan_mwh"]), int(o["seq"])),
            )
            matched_pair: tuple[dict[str, Any], dict[str, Any]] | None = None
            for b in buys:
                b_price = Decimal(b["price_yuan_mwh"])
                for s in sells:
                    s_price = Decimal(s["price_yuan_mwh"])
                    if s_price > b_price:
                        break
                    if (
                        b["participant_id"] == _PLAYER_ID
                        and s["participant_id"] == _PLAYER_ID
                    ):
                        continue
                    matched_pair = (b, s)
                    break
                if matched_pair is not None:
                    break

            if matched_pair is None:
                break

            buyer, seller = matched_pair
            b_rem = Decimal(buyer["remaining_mwh"])
            s_rem = Decimal(seller["remaining_mwh"])
            fill_qty = min(b_rem, s_rem)
            passive = buyer if int(buyer["seq"]) < int(seller["seq"]) else seller
            trade_price = Decimal(passive["price_yuan_mwh"])

            _record_rolling_trade(
                state,
                step=step,
                period=period,
                buyer=buyer,
                seller=seller,
                fill_qty=fill_qty,
                trade_price=trade_price,
            )

            for ord_obj, rem_before in ((buyer, b_rem), (seller, s_rem)):
                rem_after = rem_before - fill_qty
                filled_after = Decimal(ord_obj["filled_mwh"]) + fill_qty
                ord_obj["filled_mwh"] = decimal_text(filled_after)
                ord_obj["remaining_mwh"] = decimal_text(rem_after)
                ord_obj["status"] = "filled" if rem_after == 0 else "partial"


def _build_order_book_side(
    orders: list[dict[str, Any]],
    *,
    period: str,
    side: str,
    descending: bool,
) -> list[dict[str, Any]]:
    grouped_qty: dict[Decimal, Decimal] = {}
    grouped_cnt: dict[Decimal, int] = {}
    with localcontext() as ctx:
        ctx.prec = 64
        for order in orders:
            if (
                order["period"] != period
                or order["side"] != side
                or order["status"] not in ("active", "partial")
            ):
                continue
            rem = Decimal(order["remaining_mwh"])
            if rem <= 0:
                continue
            price = Decimal(order["price_yuan_mwh"])
            grouped_qty[price] = grouped_qty.get(price, Decimal(0)) + rem
            grouped_cnt[price] = grouped_cnt.get(price, 0) + 1
    return [
        {
            "price_yuan_mwh": decimal_text(price),
            "quantity_mwh": decimal_text(grouped_qty[price]),
            "order_count": grouped_cnt[price],
        }
        for price in sorted(grouped_qty.keys(), reverse=descending)
    ]


def _trade_scope_stats(
    trades: list[dict[str, Any]],
    open_orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    with localcontext() as ctx:
        ctx.prec = 64
        trade_count = len(trades)
        total_qty = sum((Decimal(t["quantity_mwh"]) for t in trades), Decimal(0))
        total_amt = sum((Decimal(t["amount_yuan"]) for t in trades), Decimal(0))
        if trade_count == 0:
            avg_p = high_p = low_p = last_p = None
        else:
            prices = [Decimal(t["price_yuan_mwh"]) for t in trades]
            avg_p = _avg_price_text(total_amt, total_qty)
            high_p = decimal_text(max(prices))
            low_p = decimal_text(min(prices))
            last_p = decimal_text(prices[-1])

    out: dict[str, Any] = {
        "trade_count": trade_count,
        "total_quantity_mwh": decimal_text(total_qty),
        "total_amount_yuan": decimal_text(total_amt),
        "avg_price_yuan_mwh": avg_p,
        "high_price_yuan_mwh": high_p,
        "low_price_yuan_mwh": low_p,
        "last_price_yuan_mwh": last_p,
    }
    if open_orders is not None:
        buyers = {
            o["participant_id"]
            for o in open_orders
            if o["side"] == "buy"
            and o["status"] in ("active", "partial")
            and Decimal(o["remaining_mwh"]) > 0
        }
        sellers = {
            o["participant_id"]
            for o in open_orders
            if o["side"] == "sell"
            and o["status"] in ("active", "partial")
            and Decimal(o["remaining_mwh"]) > 0
        }
        out["buyer_count"] = len(buyers)
        out["seller_count"] = len(sellers)
    return out


def _build_market_chart_series(
    trades: list[dict[str, Any]],
    max_step: int,
) -> tuple[list[str], list[str | None], list[str]]:
    labels = ["初始", *[f"第{s}轮" for s in range(1, max_step + 1)]]
    avg_prices: list[str | None] = []
    volumes: list[str] = []
    with localcontext() as ctx:
        ctx.prec = 64
        for s in range(max_step + 1):
            step_trades = [t for t in trades if int(t.get("step", 0)) == s]
            qty = sum((Decimal(t["quantity_mwh"]) for t in step_trades), Decimal(0))
            amt = sum((Decimal(t["amount_yuan"]) for t in step_trades), Decimal(0))
            volumes.append(decimal_text(qty))
            avg_prices.append(_avg_price_text(amt, qty) if qty > 0 else None)
    return labels, avg_prices, volumes


def _build_decomposition_curve(
    scenario: dict[str, Any],
    role: str,
) -> dict[str, Any]:
    labels = _scenario_labels_96(scenario)
    weights = [Decimal(w) for w in scenario["contract_weights_96"]]
    role_cfg = scenario["roles"][role]
    role_monthly = Decimal(role_cfg["monthly_quota_mwh"])

    with localcontext() as ctx:
        ctx.prec = 64
        total_by_slot = [decimal_text(role_monthly * w) for w in weights]
        by_asset: dict[str, Any] = {}
        for asset in role_cfg["assets"]:
            aid = asset["asset_id"]
            a_quota = _asset_monthly_quota(role, asset)
            by_asset[aid] = {
                "asset_id": aid,
                "name": asset["name"],
                "node": asset["node"],
                "monthly_quota_mwh": decimal_text(a_quota),
                "mwh_by_slot": [decimal_text(a_quota * w) for w in weights],
            }

    return {
        "labels": labels,
        "weights": list(scenario["contract_weights_96"]),
        "total_mwh_by_slot": total_by_slot,
        "by_asset": by_asset,
        "period_shares": copy.deepcopy(scenario["period_weights"]),
    }


def rolling_view(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    node_count = _scenario_node_count(scenario, state)
    assets_by_id = _role_assets_by_id(scenario, role)
    quota = _rolling_quota_details(scenario, state)
    step = int(state["rolling"].get("step", 0))
    orders = state["rolling"]["orders"]
    raw_trades = sorted(state["rolling"]["trades"], key=lambda t: int(t["seq"]))

    with localcontext() as ctx:
        ctx.prec = 64
        order_fill_amounts: dict[str, Decimal] = {}
        for trade in raw_trades:
            amt = Decimal(trade["amount_yuan"])
            b_oid = trade.get("buyer_order_id")
            s_oid = trade.get("seller_order_id")
            if isinstance(b_oid, str):
                order_fill_amounts[b_oid] = order_fill_amounts.get(b_oid, Decimal(0)) + amt
            if isinstance(s_oid, str):
                order_fill_amounts[s_oid] = order_fill_amounts.get(s_oid, Decimal(0)) + amt

        declarations: list[dict[str, Any]] = []
        cancellations: list[dict[str, Any]] = []
        for order in sorted(
            (o for o in orders if o["owner"] == "player"),
            key=lambda o: int(o["seq"]),
        ):
            aid = order["asset_id"]
            p = order["period"]
            filled = Decimal(order["filled_mwh"])
            fill_amt = (
                order_fill_amounts.get(
                    order["order_id"],
                    filled * Decimal(order["price_yuan_mwh"]),
                )
                if filled > 0
                else Decimal(0)
            )
            avg_fill = _avg_price_text(fill_amt, filled) if filled > 0 else None
            node = order.get("node") or assets_by_id.get(aid, {}).get("node", "A")
            rec = {
                "order_id": order["order_id"],
                "seq": int(order["seq"]),
                "step": int(order.get("step", 0)),
                "asset_id": aid,
                "asset_name": order["asset_name"],
                "node": node,
                "period": p,
                "period_label": PERIOD_LABELS[p],
                "side": order["side"],
                "quantity_mwh": order["quantity_mwh"],
                "price_yuan_mwh": order["price_yuan_mwh"],
                "filled_mwh": order["filled_mwh"],
                "remaining_mwh": order["remaining_mwh"],
                "status": order["status"],
                "amount_yuan": decimal_text(fill_amt),
                "avg_fill_price_yuan_mwh": avg_fill,
            }
            declarations.append(rec)
            if order["status"] == "cancelled":
                cancellations.append(copy.deepcopy(rec))

        completed: list[dict[str, Any]] = []
        trades_out: list[dict[str, Any]] = []
        for t in raw_trades:
            t_out = {
                "trade_id": t["trade_id"],
                "seq": int(t["seq"]),
                "step": int(t.get("step", 0)),
                "period": t["period"],
                "period_label": PERIOD_LABELS[t["period"]],
                "price_yuan_mwh": t["price_yuan_mwh"],
                "quantity_mwh": t["quantity_mwh"],
                "amount_yuan": t["amount_yuan"],
                "buyer_order_id": t["buyer_order_id"],
                "seller_order_id": t["seller_order_id"],
                "buyer_participant_id": t["buyer_participant_id"],
                "buyer_name": t["buyer_name"],
                "seller_participant_id": t["seller_participant_id"],
                "seller_name": t["seller_name"],
                "buyer_asset_id": t["buyer_asset_id"],
                "seller_asset_id": t["seller_asset_id"],
                "mine": bool(t["mine"]),
            }
            trades_out.append(t_out)
            if t["mine"]:
                is_buyer = t["buyer_participant_id"] == _PLAYER_ID
                my_side = "buy" if is_buyer else "sell"
                my_aid = t["buyer_asset_id"] if is_buyer else t["seller_asset_id"]
                my_oid = t["buyer_order_id"] if is_buyer else t["seller_order_id"]
                counterparty = t["seller_name"] if is_buyer else t["buyer_name"]
                my_asset = assets_by_id.get(my_aid, {})
                completed.append(
                    {
                        "trade_id": t["trade_id"],
                        "seq": int(t["seq"]),
                        "step": int(t.get("step", 0)),
                        "period": t["period"],
                        "period_label": PERIOD_LABELS[t["period"]],
                        "side": my_side,
                        "order_id": my_oid,
                        "asset_id": my_aid,
                        "asset_name": my_asset.get("name", my_aid),
                        "node": my_asset.get("node", "A"),
                        "price_yuan_mwh": t["price_yuan_mwh"],
                        "quantity_mwh": t["quantity_mwh"],
                        "amount_yuan": t["amount_yuan"],
                        "counterparty": counterparty,
                    }
                )

        books = {
            p: {
                "bids": _build_order_book_side(
                    orders, period=p, side="buy", descending=True
                ),
                "asks": _build_order_book_side(
                    orders, period=p, side="sell", descending=False
                ),
            }
            for p in PERIODS
        }

        stats_overall = _trade_scope_stats(raw_trades, orders)
        stats_by_period = {
            p: _trade_scope_stats(
                [t for t in raw_trades if t["period"] == p],
                [o for o in orders if o["period"] == p],
            )
            for p in PERIODS
        }

        chart_labels, chart_avg, chart_vol = _build_market_chart_series(raw_trades, step)
        chart_by_period: dict[str, Any] = {}
        for p in PERIODS:
            p_labels, p_avg, p_vol = _build_market_chart_series(
                [t for t in raw_trades if t["period"] == p],
                step,
            )
            chart_by_period[p] = {
                "labels": p_labels,
                "avg_price_yuan_mwh": p_avg,
                "volume_mwh": p_vol,
            }

    return {
        "stage": ROLLING,
        "title": _STAGE_TITLES[ROLLING],
        "status": state["stages"][ROLLING],
        "role": role,
        "default_direction": _ROLE_SIDES[role],
        "node_count": node_count,
        "step": step,
        "periods": _period_list_meta(scenario),
        "assets": _role_assets_summary_list(scenario, role),
        "quota": quota,
        "records": {
            "declarations": declarations,
            "cancellations": cancellations,
            "completed": completed,
        },
        "trades": trades_out,
        "books": books,
        "stats": {
            "overall": stats_overall,
            "by_period": stats_by_period,
        },
        "market_chart": {
            "labels": chart_labels,
            "avg_price_yuan_mwh": chart_avg,
            "volume_mwh": chart_vol,
            "by_period": chart_by_period,
        },
        "decomposition_curve": _build_decomposition_curve(scenario, role),
        "result": copy.deepcopy(state["rolling"]["result"]),
        "notice": _notice(scenario),
    }


def add_rolling_order(
    scenario: dict[str, Any],
    state: dict[str, Any],
    asset_id: str,
    period: str,
    direction: str,
    quantity_mwh: object,
    price_yuan_mwh: object,
) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(ROLLING) != "open":
        raise PowerBlockedError("当前阶段不可申报", code="STAGE_LOCKED")

    assets_by_id = _role_assets_by_id(scenario, role)
    if not isinstance(asset_id, str) or asset_id not in assets_by_id:
        raise PowerInputError("资产无效或不属于当前角色", code="INVALID_PARAMS")
    checked_period = _validate_period(period)
    if not isinstance(direction, str) or direction not in ("buy", "sell"):
        raise PowerInputError("交易方向无效，仅支持 buy 或 sell", code="INVALID_DIRECTION")

    qty = _parse_decimal(quantity_mwh, "申报电量")
    price = _parse_decimal(price_yuan_mwh, "申报价格")
    p_min = Decimal(scenario["price_min"])
    p_max = Decimal(scenario["price_max"])

    if qty <= 0:
        raise PowerInputError("申报电量必须大于 0", code="INVALID_PARAMS")
    if not (p_min <= price <= p_max):
        raise PowerInputError(
            f"申报价格必须在 {decimal_text(p_min)}–{decimal_text(p_max)} 元/MWh 之间",
            code="INVALID_PARAMS",
        )

    quota = _rolling_quota_details(scenario, state)
    avail = Decimal(
        quota["by_asset"][asset_id]["periods"][checked_period][direction]["available_mwh"]
    )
    if qty > avail:
        raise PowerInputError(
            f"申报电量超过资产 {asset_id} 在 {PERIOD_LABELS[checked_period]} 的可用额度 {decimal_text(avail)} MWh",
            code="QUOTA_EXCEEDED",
        )

    asset = assets_by_id[asset_id]
    step = int(state["rolling"].get("step", 0))
    order_seq = int(state["next_seq"])
    state["next_seq"] = order_seq + 1
    qty_text = decimal_text(qty)
    new_order: dict[str, Any] = {
        "order_id": f"order-{order_seq:06d}",
        "seq": order_seq,
        "step": step,
        "owner": "player",
        "participant_id": _PLAYER_ID,
        "participant_name": _PLAYER_NAMES[role],
        "asset_id": asset_id,
        "asset_name": asset["name"],
        "node": asset["node"],
        "period": checked_period,
        "side": direction,
        "quantity_mwh": qty_text,
        "price_yuan_mwh": decimal_text(price),
        "filled_mwh": "0",
        "remaining_mwh": qty_text,
        "status": "active",
    }
    state["rolling"]["orders"].append(new_order)
    _match_incoming_rolling_order(state, new_order, step=step)
    return rolling_view(scenario, state)


def _det_u32(seed_prefix: str, tag: str) -> int:
    digest = hashlib.sha256(f"{seed_prefix}:{tag}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def tick_rolling(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(ROLLING) != "open":
        raise PowerBlockedError("当前阶段不可推进滚动行情", code="STAGE_LOCKED")

    node_count = _scenario_node_count(scenario, state)
    node_ids = _scenario_node_ids(scenario)
    step = int(state["rolling"].get("step", 0)) + 1
    state["rolling"]["step"] = step

    seed_prefix = f"{scenario['scenario_id']}:{role}:{node_count}:{step}"
    p_min = Decimal(scenario["price_min"])
    p_max = Decimal(scenario["price_max"])

    with localcontext() as ctx:
        ctx.prec = 64
        for period in PERIODS:
            # 1. 按确定性概率取消少量旧未成交 NPC 委托（绝不取消玩家委托）
            for side in ("buy", "sell"):
                open_npc_side = sorted(
                    (
                        o
                        for o in state["rolling"]["orders"]
                        if o["owner"] == "npc"
                        and o["period"] == period
                        and o["side"] == side
                        and o["status"] in ("active", "partial")
                        and Decimal(o["remaining_mwh"]) > 0
                        and int(o.get("step", 0)) < step
                    ),
                    key=lambda o: int(o["seq"]),
                )
                if (
                    len(open_npc_side) >= 2
                    and _det_u32(seed_prefix, f"{period}:{side}:cancel_gate") % 3 == 0
                ):
                    c_idx = _det_u32(
                        seed_prefix, f"{period}:{side}:cancel_pick"
                    ) % len(open_npc_side)
                    victim = open_npc_side[c_idx]
                    victim["status"] = "cancelled"
                    victim["remaining_mwh"] = "0"

            # 2. 每个 period 生成至少 1 买 + 1 卖 NPC 委托并按价格优先/时间优先撮合
            mid = _TICK_PERIOD_MIDS[period]

            b_idx = _det_u32(seed_prefix, f"{period}:buy:who") % len(_TICK_NPC_BUYERS)
            b_pid, b_pname, b_aid, b_aname = _TICK_NPC_BUYERS[b_idx]
            b_node = node_ids[b_idx % len(node_ids)]
            b_qty = Decimal(300 + (_det_u32(seed_prefix, f"{period}:buy:qty") % 8) * 200)
            b_offset = (_det_u32(seed_prefix, f"{period}:buy:price") % 31) - 18
            b_price = min(p_max, max(p_min, Decimal(mid + b_offset)))

            b_seq = int(state["next_seq"])
            state["next_seq"] = b_seq + 1
            b_qty_text = decimal_text(b_qty)
            npc_buy: dict[str, Any] = {
                "order_id": f"order-{b_seq:06d}",
                "seq": b_seq,
                "step": step,
                "owner": "npc",
                "participant_id": b_pid,
                "participant_name": b_pname,
                "asset_id": b_aid,
                "asset_name": b_aname,
                "node": b_node,
                "period": period,
                "side": "buy",
                "quantity_mwh": b_qty_text,
                "price_yuan_mwh": decimal_text(b_price),
                "filled_mwh": "0",
                "remaining_mwh": b_qty_text,
                "status": "active",
            }
            state["rolling"]["orders"].append(npc_buy)
            _match_incoming_rolling_order(state, npc_buy, step=step)

            s_idx = _det_u32(seed_prefix, f"{period}:sell:who") % len(_TICK_NPC_SELLERS)
            s_pid, s_pname, s_aid, s_aname = _TICK_NPC_SELLERS[s_idx]
            s_node = node_ids[s_idx % len(node_ids)]
            s_qty = Decimal(300 + (_det_u32(seed_prefix, f"{period}:sell:qty") % 8) * 200)
            s_offset = (_det_u32(seed_prefix, f"{period}:sell:price") % 31) - 12
            s_price = min(p_max, max(p_min, Decimal(mid + s_offset)))

            s_seq = int(state["next_seq"])
            state["next_seq"] = s_seq + 1
            s_qty_text = decimal_text(s_qty)
            npc_sell: dict[str, Any] = {
                "order_id": f"order-{s_seq:06d}",
                "seq": s_seq,
                "step": step,
                "owner": "npc",
                "participant_id": s_pid,
                "participant_name": s_pname,
                "asset_id": s_aid,
                "asset_name": s_aname,
                "node": s_node,
                "period": period,
                "side": "sell",
                "quantity_mwh": s_qty_text,
                "price_yuan_mwh": decimal_text(s_price),
                "filled_mwh": "0",
                "remaining_mwh": s_qty_text,
                "status": "active",
            }
            state["rolling"]["orders"].append(npc_sell)
            _match_incoming_rolling_order(state, npc_sell, step=step)

            # 3. 执行该 period 全簿扫描，确保无残余可成交交叉盘口
            _sweep_period_book(state, period, step=step)

    return rolling_view(scenario, state)


def cancel_rolling_order(
    scenario: dict[str, Any],
    state: dict[str, Any],
    order_id: str,
) -> dict[str, Any]:
    _validate_role(scenario, state["role"])
    if state["stages"].get(ROLLING) != "open":
        raise PowerBlockedError("当前阶段不可撤单", code="STAGE_LOCKED")
    if not isinstance(order_id, str) or not order_id:
        raise PowerNotFoundError("订单不存在", code="NOT_FOUND")

    target = next(
        (
            o
            for o in state["rolling"]["orders"]
            if o["owner"] == "player" and o["order_id"] == order_id
        ),
        None,
    )
    if target is None:
        raise PowerNotFoundError("订单不存在", code="NOT_FOUND")
    if target["status"] not in ("active", "partial"):
        raise PowerInputError("只能撤销未成交的订单", code="NOT_CANCELLABLE")

    target["status"] = "cancelled"
    target["remaining_mwh"] = "0"
    return rolling_view(scenario, state)


def close_rolling(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(ROLLING) != "open":
        raise PowerBlockedError("当前阶段不可收盘", code="STAGE_LOCKED")

    player_orders = [o for o in state["rolling"]["orders"] if o["owner"] == "player"]
    if not player_orders:
        raise PowerInputError("请先提交至少一笔申报", code="NO_ORDERS")

    asset_ids = [a["asset_id"] for a in scenario["roles"][role]["assets"]]
    raw_trades = sorted(state["rolling"]["trades"], key=lambda t: int(t["seq"]))

    with localcontext() as ctx:
        ctx.prec = 64
        for order in state["rolling"]["orders"]:
            if order["status"] in ("active", "partial"):
                order["status"] = "cancelled"
                order["remaining_mwh"] = "0"

        mine_trades = [t for t in raw_trades if t.get("mine")]
        own_filled_qty = sum((Decimal(t["quantity_mwh"]) for t in mine_trades), Decimal(0))
        own_filled_amt = sum((Decimal(t["amount_yuan"]) for t in mine_trades), Decimal(0))

        own_by_period: dict[str, Any] = {}
        for p in PERIODS:
            p_mine = [t for t in mine_trades if t["period"] == p]
            p_qty = sum((Decimal(t["quantity_mwh"]) for t in p_mine), Decimal(0))
            p_amt = sum((Decimal(t["amount_yuan"]) for t in p_mine), Decimal(0))
            own_by_period[p] = {
                "filled_mwh": decimal_text(p_qty),
                "amount_yuan": decimal_text(p_amt),
                "avg_price_yuan_mwh": _avg_price_text(p_amt, p_qty),
                "trade_count": len(p_mine),
            }

        own_by_asset: dict[str, Any] = {}
        for aid in asset_ids:
            a_mine = [
                t
                for t in mine_trades
                if (
                    t["buyer_participant_id"] == _PLAYER_ID
                    and t["buyer_asset_id"] == aid
                )
                or (
                    t["seller_participant_id"] == _PLAYER_ID
                    and t["seller_asset_id"] == aid
                )
            ]
            a_qty = sum((Decimal(t["quantity_mwh"]) for t in a_mine), Decimal(0))
            a_amt = sum((Decimal(t["amount_yuan"]) for t in a_mine), Decimal(0))
            own_by_asset[aid] = {
                "filled_mwh": decimal_text(a_qty),
                "amount_yuan": decimal_text(a_amt),
                "avg_price_yuan_mwh": _avg_price_text(a_amt, a_qty),
                "trade_count": len(a_mine),
            }

        periods_stats = {
            p: _trade_scope_stats([t for t in raw_trades if t["period"] == p])
            for p in PERIODS
        }
        total_stats = _trade_scope_stats(raw_trades)
        totals = contract_totals(scenario, state)

    state["rolling"]["result"] = {
        "closed": True,
        "final_step": int(state["rolling"].get("step", 0)),
        "own": {
            "order_count": len(player_orders),
            "trade_count": len(mine_trades),
            "filled_mwh": decimal_text(own_filled_qty),
            "amount_yuan": decimal_text(own_filled_amt),
            "avg_price_yuan_mwh": _avg_price_text(own_filled_amt, own_filled_qty),
            "by_period": own_by_period,
            "by_asset": own_by_asset,
        },
        "periods": periods_stats,
        "total": total_stats,
        "contract": totals,
    }
    state["stages"][ROLLING] = "done"
    if state["stages"].get(DAY_AHEAD) == "locked":
        state["stages"][DAY_AHEAD] = "open"
    _sync_status(state)
    return rolling_view(scenario, state)


# ---------------------------------------------------------------------------
# Stage 3: 日前交易（96 点、多节点链式网络、最小费用最大流与右侧增量节点电价）
# ---------------------------------------------------------------------------


def _player_unit_availability_96(unit: dict[str, Any]) -> list[str]:
    if "forecast_mw_96" in unit:
        return [decimal_text(Decimal(x)) for x in unit["forecast_mw_96"]]
    cap = decimal_text(Decimal(unit["capacity_mw"]))
    return [cap] * SLOT_COUNT


def _npc_unit_availability_96(
    scenario: dict[str, Any],
    unit: dict[str, Any],
) -> list[Decimal]:
    if "availability_mw_96" in unit and isinstance(unit["availability_mw_96"], list):
        if len(unit["availability_mw_96"]) != SLOT_COUNT:
            raise PowerInputError("NPC 机组 96 点可用曲线长度必须为 96", code="INVALID_PARAMS")
        return [Decimal(x) for x in unit["availability_mw_96"]]
    mode = unit.get("availability", "capacity")
    if mode == "capacity":
        cap = Decimal(unit["capacity_mw"])
        return [cap] * SLOT_COUNT
    if isinstance(mode, list) and len(mode) == SLOT_COUNT:
        return [Decimal(x) for x in mode]
    if mode == "series_96":
        node = unit["node"]
        series = scenario["node_renewable_forecast_96"][node]["npc_wind"]
        return [Decimal(x) for x in series]
    raise PowerInputError(f"未知机组可用率模式：{mode}", code="INVALID_PARAMS")


def day_ahead_view(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    node_count = _scenario_node_count(scenario, state)
    labels = _scenario_labels_96(scenario)

    common_req: dict[str, Any] = {
        "intervals": SLOT_COUNT,
        "slot_minutes": SLOT_MINUTES,
        "labels": labels,
        "price_min": decimal_text(Decimal(scenario["price_min"])),
        "price_max": decimal_text(Decimal(scenario["price_max"])),
        "price_forecast_96": list(scenario["price_forecast_96"]),
    }

    if role == "power":
        units_req = [
            {
                "asset_id": u["asset_id"],
                "name": u["name"],
                "node": u["node"],
                "capacity_mw": decimal_text(Decimal(u["capacity_mw"])),
                "min_output_mw": decimal_text(Decimal(u.get("min_output_mw", "0"))),
                "max_segments": _MAX_DA_SEGMENTS,
                "availability_mw_96": _player_unit_availability_96(u),
            }
            for u in scenario["roles"]["power"]["assets"]
        ]
        requirements: dict[str, Any] = {
            **common_req,
            "units": units_req,
        }
    else:
        seller_users = scenario["roles"]["seller"]["assets"]
        with localcontext() as ctx:
            ctx.prec = 64
            typical_total_96 = [
                decimal_text(
                    sum(
                        (Decimal(u["typical_load_96_mw"][idx]) for u in seller_users),
                        Decimal(0),
                    )
                )
                for idx in range(SLOT_COUNT)
            ]
        customers_req = [
            {
                "asset_id": u["asset_id"],
                "name": u["name"],
                "node": u["node"],
                "monthly_demand_mwh": decimal_text(Decimal(u["monthly_demand_mwh"])),
                "delivery_price_yuan_mwh": decimal_text(
                    Decimal(u["delivery_price_yuan_mwh"])
                ),
                "typical_load_96_mw": list(u["typical_load_96_mw"]),
            }
            for u in seller_users
        ]
        requirements = {
            **common_req,
            "max_load_mw": decimal_text(_MAX_SELLER_SLOT_LOAD),
            "customers": customers_req,
            "typical_total_96_mw": typical_total_96,
        }

    return {
        "stage": DAY_AHEAD,
        "title": _STAGE_TITLES[DAY_AHEAD],
        "status": state["stages"][DAY_AHEAD],
        "role": role,
        "node_count": node_count,
        "requirements": requirements,
        "submission": copy.deepcopy(state["day_ahead"]["submission"]),
        "result": copy.deepcopy(state["day_ahead"]["result"]),
        "notice": _notice(scenario),
    }


def submit_day_ahead(
    scenario: dict[str, Any],
    state: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(DAY_AHEAD) != "open":
        raise PowerBlockedError("当前阶段不可提交日前申报", code="STAGE_LOCKED")
    if not isinstance(payload, dict):
        raise PowerInputError("日前申报数据必须是对象", code="INVALID_PARAMS")

    if role == "power":
        if set(payload.keys()) != {"units"} or not isinstance(payload["units"], list):
            raise PowerInputError(
                "发电企业日前申报必须且只能包含 units 列表",
                code="INVALID_SEGMENTS",
            )
        player_assets = scenario["roles"]["power"]["assets"]
        asset_by_id = {u["asset_id"]: u for u in player_assets}
        submitted_by_id: dict[str, list[dict[str, Any]]] = {}
        for item in payload["units"]:
            if not isinstance(item, dict) or set(item.keys()) != {"asset_id", "segments"}:
                raise PowerInputError(
                    "机组申报项必须且只能包含 asset_id 与 segments",
                    code="INVALID_SEGMENTS",
                )
            aid = item["asset_id"]
            if not isinstance(aid, str) or aid not in asset_by_id:
                raise PowerInputError(f"存在未知机组：{aid}", code="INVALID_SEGMENTS")
            if aid in submitted_by_id:
                raise PowerInputError(f"机组 {aid} 重复申报", code="INVALID_SEGMENTS")
            if not isinstance(item["segments"], list):
                raise PowerInputError(
                    f"机组 {aid} 的 segments 必须是列表",
                    code="INVALID_SEGMENTS",
                )
            submitted_by_id[aid] = item["segments"]

        if set(submitted_by_id.keys()) != set(asset_by_id.keys()):
            raise PowerInputError("必须完整覆盖全部本企业机组", code="INVALID_SEGMENTS")

        p_min = Decimal(scenario["price_min"])
        p_max = Decimal(scenario["price_max"])
        norm_units: list[dict[str, Any]] = []
        for asset in player_assets:
            aid = asset["asset_id"]
            cap = Decimal(asset["capacity_mw"])
            raw_segs = submitted_by_id[aid]
            if not (1 <= len(raw_segs) <= _MAX_DA_SEGMENTS):
                raise PowerInputError(
                    f"机组 {aid} 分段数必须在 1–{_MAX_DA_SEGMENTS} 段之间",
                    code="INVALID_SEGMENTS",
                )
            prev_end = Decimal(0)
            prev_price: Decimal | None = None
            norm_segs: list[dict[str, str]] = []
            for idx, seg in enumerate(raw_segs):
                if not isinstance(seg, dict) or set(seg.keys()) != {
                    "start_mw",
                    "end_mw",
                    "price_yuan_mwh",
                }:
                    raise PowerInputError(
                        "每段报价必须且只能包含 start_mw、end_mw、price_yuan_mwh",
                        code="INVALID_SEGMENTS",
                    )
                start = _parse_decimal(
                    seg["start_mw"], f"{aid} 第{idx + 1}段起点", code="INVALID_SEGMENTS"
                )
                end = _parse_decimal(
                    seg["end_mw"], f"{aid} 第{idx + 1}段终点", code="INVALID_SEGMENTS"
                )
                price = _parse_decimal(
                    seg["price_yuan_mwh"],
                    f"{aid} 第{idx + 1}段报价",
                    code="INVALID_SEGMENTS",
                )
                if idx == 0 and start != 0:
                    raise PowerInputError(
                        f"机组 {aid} 首段起点必须为 0",
                        code="INVALID_SEGMENTS",
                    )
                if start != prev_end:
                    raise PowerInputError(
                        f"机组 {aid} 分段容量必须连续衔接",
                        code="INVALID_SEGMENTS",
                    )
                if not (Decimal(0) <= start < end <= cap):
                    raise PowerInputError(
                        f"机组 {aid} 分段容量区间无效或超出装机容量",
                        code="INVALID_SEGMENTS",
                    )
                if not (p_min <= price <= p_max):
                    raise PowerInputError(
                        f"机组 {aid} 分段报价必须在 {decimal_text(p_min)}–{decimal_text(p_max)} 元/MWh 之间",
                        code="INVALID_SEGMENTS",
                    )
                if prev_price is not None and not (price > prev_price):
                    raise PowerInputError(
                        f"机组 {aid} 分段报价必须严格递增",
                        code="INVALID_SEGMENTS",
                    )
                prev_end = end
                prev_price = price
                norm_segs.append(
                    {
                        "start_mw": decimal_text(start),
                        "end_mw": decimal_text(end),
                        "price_yuan_mwh": decimal_text(price),
                    }
                )
            if prev_end != cap:
                raise PowerInputError(
                    f"机组 {aid} 末段终点必须等于额定容量 {decimal_text(cap)} MW",
                    code="INVALID_SEGMENTS",
                )
            norm_units.append({"asset_id": aid, "segments": norm_segs})

        state["day_ahead"]["submission"] = {"units": norm_units}
        return day_ahead_view(scenario, state)

    # role == "seller"
    if set(payload.keys()) != {"customers"} or not isinstance(
        payload["customers"], list
    ):
        raise PowerInputError(
            "售电企业日前申报必须且只能包含 customers 列表",
            code="INVALID_LOAD",
        )
    seller_customers = scenario["roles"]["seller"]["assets"]
    cust_by_id = {c["asset_id"]: c for c in seller_customers}
    submitted_loads: dict[str, list[Any]] = {}

    for item in payload["customers"]:
        if not isinstance(item, dict) or set(item.keys()) != {"asset_id", "load_96_mw"}:
            raise PowerInputError(
                "客户负荷申报项必须且只能包含 asset_id 与 load_96_mw",
                code="INVALID_LOAD",
            )
        cid = item["asset_id"]
        if not isinstance(cid, str) or cid not in cust_by_id:
            raise PowerInputError(f"存在未知客户：{cid}", code="INVALID_LOAD")
        if cid in submitted_loads:
            raise PowerInputError(f"客户 {cid} 重复申报", code="INVALID_LOAD")
        if not isinstance(item["load_96_mw"], list) or len(item["load_96_mw"]) != SLOT_COUNT:
            raise PowerInputError(
                f"客户 {cid} 的 load_96_mw 必须包含 {SLOT_COUNT} 个时段负荷",
                code="INVALID_LOAD",
            )
        submitted_loads[cid] = item["load_96_mw"]

    if set(submitted_loads.keys()) != set(cust_by_id.keys()):
        raise PowerInputError("必须完整覆盖全部代理客户", code="INVALID_LOAD")

    norm_customers: list[dict[str, Any]] = []
    for cust in seller_customers:
        cid = cust["asset_id"]
        raw_series = submitted_loads[cid]
        parsed_series: list[Decimal] = []
        for idx, val in enumerate(raw_series):
            mw = _parse_decimal(
                val,
                f"客户 {cid} 第{idx + 1}时段负荷",
                code="INVALID_LOAD",
            )
            if not (Decimal(0) <= mw <= _MAX_SELLER_SLOT_LOAD):
                raise PowerInputError(
                    f"客户 {cid} 第{idx + 1}时段负荷必须在 0–{decimal_text(_MAX_SELLER_SLOT_LOAD)} MW 之间",
                    code="INVALID_LOAD",
                )
            parsed_series.append(mw)
        if sum(parsed_series, Decimal(0)) <= 0:
            raise PowerInputError(
                f"客户 {cid} 96 时段总申报负荷必须大于 0",
                code="INVALID_LOAD",
            )
        norm_customers.append(
            {
                "asset_id": cid,
                "load_96_mw": [decimal_text(v) for v in parsed_series],
            }
        )

    state["day_ahead"]["submission"] = {"customers": norm_customers}
    return day_ahead_view(scenario, state)


def _truncate_segments(
    segments: list[dict[str, str]],
    avail_mw: Decimal,
    asset_id: str,
) -> list[tuple[Decimal, str, int, Decimal]]:
    out: list[tuple[Decimal, str, int, Decimal]] = []
    for seg_idx, seg in enumerate(segments):
        start = Decimal(seg["start_mw"])
        end = Decimal(seg["end_mw"])
        price = Decimal(seg["price_yuan_mwh"])
        if start >= avail_mw:
            continue
        eff_end = min(end, avail_mw)
        qty = eff_end - start
        if qty > 0:
            out.append((price, asset_id, seg_idx, qty))
    return out


def _add_mcf_edge(
    adj: list[list[list[Any]]],
    u: int,
    v: int,
    cap: Decimal,
    c1: Decimal,
    c2: int,
) -> tuple[int, int, Decimal]:
    fwd_pos = len(adj[u])
    rev_pos = len(adj[v])
    adj[u].append([v, rev_pos, cap, c1, c2])
    adj[v].append([u, fwd_pos, Decimal(0), -c1, -c2])
    return u, fwd_pos, cap


def _solve_min_cost_flow(
    num_nodes: int,
    supply_by_node: list[list[tuple[Decimal, str, int, Decimal]]],
    line_specs: list[tuple[str, int, int, Decimal, Decimal]],
    demands: list[Decimal],
    shortage_price: Decimal,
) -> tuple[Decimal, dict[str, Decimal], dict[str, Decimal], list[Decimal]]:
    """连续容量带势 Dijkstra 最小费用最大流（字典序次级权重消除无损环流与跨区等价值冗余潮流）。"""
    source = 0
    sink = num_nodes + 1
    num_v = num_nodes + 2
    adj: list[list[list[Any]]] = [[] for _ in range(num_v)]

    required_flow = sum(demands, Decimal(0))
    if required_flow <= 0:
        return (
            Decimal(0),
            {},
            {lid: Decimal(0) for lid, *_ in line_specs},
            [Decimal(0)] * num_nodes,
        )

    supply_refs: list[tuple[str, int, int, Decimal]] = []
    for n_idx in range(num_nodes):
        for price, asset_id, _seg_idx, qty in supply_by_node[n_idx]:
            u, pos, init_cap = _add_mcf_edge(
                adj, source, 1 + n_idx, qty, price, 0
            )
            supply_refs.append((asset_id, u, pos, init_cap))

    big_cap = required_flow + Decimal(100)
    shortage_refs: list[tuple[int, int, Decimal]] = []
    for n_idx in range(num_nodes):
        u, pos, init_cap = _add_mcf_edge(
            adj, source, 1 + n_idx, big_cap, shortage_price, 0
        )
        shortage_refs.append((u, pos, init_cap))

    line_refs: list[tuple[str, tuple[int, int, Decimal], tuple[int, int, Decimal]]] = []
    for lid, from_idx, to_idx, min_mw, max_mw in line_specs:
        fwd_cap = max(Decimal(0), max_mw)
        bwd_cap = max(Decimal(0), -min_mw)
        fwd_ref = _add_mcf_edge(
            adj, 1 + from_idx, 1 + to_idx, fwd_cap, Decimal(0), 1
        )
        bwd_ref = _add_mcf_edge(
            adj, 1 + to_idx, 1 + from_idx, bwd_cap, Decimal(0), 1
        )
        line_refs.append((lid, fwd_ref, bwd_ref))

    for n_idx in range(num_nodes):
        if demands[n_idx] > 0:
            _add_mcf_edge(adj, 1 + n_idx, sink, demands[n_idx], Decimal(0), 0)

    pi1 = [Decimal(0)] * num_v
    pi2 = [0] * num_v
    total_flow = Decimal(0)
    total_cost = Decimal(0)

    while total_flow < required_flow:
        dist1: list[Decimal | None] = [None] * num_v
        dist2 = [0] * num_v
        visited = [False] * num_v
        prev_v = [-1] * num_v
        prev_e = [-1] * num_v
        dist1[source] = Decimal(0)
        dist2[source] = 0

        for _ in range(num_v):
            u_best = -1
            best_d1: Decimal | None = None
            best_d2 = 0
            for cand_v in range(num_v):
                if visited[cand_v] or dist1[cand_v] is None:
                    continue
                cd1 = dist1[cand_v]
                assert cd1 is not None
                cd2 = dist2[cand_v]
                if best_d1 is None or (cd1, cd2) < (best_d1, best_d2):
                    best_d1 = cd1
                    best_d2 = cd2
                    u_best = cand_v
            if u_best < 0 or best_d1 is None:
                break

            visited[u_best] = True
            pu1 = pi1[u_best]
            pu2 = pi2[u_best]
            for ei, edge in enumerate(adj[u_best]):
                if edge[2] <= 0:
                    continue
                nxt = edge[0]
                if visited[nxt]:
                    continue
                nd1 = best_d1 + edge[3] + pu1 - pi1[nxt]
                nd2 = best_d2 + edge[4] + pu2 - pi2[nxt]
                cur_d1 = dist1[nxt]
                if cur_d1 is None or (nd1, nd2) < (cur_d1, dist2[nxt]):
                    dist1[nxt] = nd1
                    dist2[nxt] = nd2
                    prev_v[nxt] = u_best
                    prev_e[nxt] = ei

        sink_d1 = dist1[sink]
        if sink_d1 is None:
            break
        sink_d2 = dist2[sink]

        for v_idx in range(num_v):
            vd1 = dist1[v_idx]
            if vd1 is not None:
                pi1[v_idx] += vd1
                pi2[v_idx] += dist2[v_idx]
            else:
                pi1[v_idx] += sink_d1
                pi2[v_idx] += sink_d2

        push = required_flow - total_flow
        cur = sink
        while cur != source:
            pv = prev_v[cur]
            pe = prev_e[cur]
            rem_cap = adj[pv][pe][2]
            if rem_cap < push:
                push = rem_cap
            cur = pv

        cur = sink
        while cur != source:
            pv = prev_v[cur]
            pe = prev_e[cur]
            edge = adj[pv][pe]
            edge[2] -= push
            rev_pos = edge[1]
            adj[cur][rev_pos][2] += push
            total_cost += push * edge[3]
            cur = pv

        total_flow += push

    awards: dict[str, Decimal] = {}
    for asset_id, u, pos, init_cap in supply_refs:
        used = init_cap - adj[u][pos][2]
        if used > 0:
            awards[asset_id] = awards.get(asset_id, Decimal(0)) + used

    flows: dict[str, Decimal] = {}
    for lid, (fu, fpos, fcap), (bu, bpos, bcap) in line_refs:
        fwd_flow = fcap - adj[fu][fpos][2]
        bwd_flow = bcap - adj[bu][bpos][2]
        flows[lid] = fwd_flow - bwd_flow

    shortages = [
        init_cap - adj[u][pos][2]
        for u, pos, init_cap in shortage_refs
    ]
    return total_cost, awards, flows, shortages


def clear_day_ahead(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if state["stages"].get(DAY_AHEAD) != "open":
        raise PowerBlockedError("当前阶段不可出清", code="STAGE_LOCKED")
    submission = state["day_ahead"].get("submission")
    if submission is None:
        raise PowerInputError("请先提交日前申报", code="NO_SUBMISSION")

    node_ids = _scenario_node_ids(scenario)
    num_nodes = len(node_ids)
    node_pos_map = {nid: idx for idx, nid in enumerate(node_ids)}
    labels = _scenario_labels_96(scenario)
    line_limits = scenario["line_limits"]

    with localcontext() as ctx:
        ctx.prec = 64
        shortage_price = Decimal(scenario["shortage_price_yuan_mwh"])
        line_specs: list[tuple[str, int, int, Decimal, Decimal]] = []
        for line in line_limits:
            min_mw = Decimal(line["min_mw"])
            max_mw = Decimal(line["max_mw"])
            if min_mw > 0 or max_mw < 0 or min_mw > max_mw:
                raise PowerInputError("联络线限额配置无效", code="INVALID_PARAMS")
            line_specs.append(
                (
                    line["line_id"],
                    node_pos_map[line["from_node"]],
                    node_pos_map[line["to_node"]],
                    min_mw,
                    max_mw,
                )
            )

        base_loads: dict[str, list[Decimal]] = {
            nid: [Decimal(x) for x in scenario["node_load_forecast_96"][nid]]
            for nid in node_ids
        }

        unit_specs: list[dict[str, Any]] = []
        if role == "power":
            sub_segs_by_id = {
                u["asset_id"]: u["segments"] for u in submission["units"]
            }
            for asset in scenario["roles"]["power"]["assets"]:
                avail_strs = _player_unit_availability_96(asset)
                unit_specs.append(
                    {
                        "asset_id": asset["asset_id"],
                        "name": asset["name"],
                        "node": asset["node"],
                        "owner": "player",
                        "avail_96": [Decimal(x) for x in avail_strs],
                        "segments": sub_segs_by_id[asset["asset_id"]],
                    }
                )
        for npc_gen in scenario["npc_day_ahead_generators"]:
            if npc_gen["node"] not in node_pos_map:
                continue
            unit_specs.append(
                {
                    "asset_id": npc_gen["asset_id"],
                    "name": npc_gen["name"],
                    "node": npc_gen["node"],
                    "owner": "npc",
                    "avail_96": _npc_unit_availability_96(scenario, npc_gen),
                    "segments": npc_gen["segments"],
                }
            )

        ordered_units = sorted(
            unit_specs,
            key=lambda u: (node_pos_map[u["node"]], 0 if u["owner"] == "player" else 1, u["asset_id"]),
        )

        customer_assets = scenario["roles"]["seller"]["assets"]
        cust_loads_96: dict[str, list[Decimal]] = {}
        extra_node_loads: dict[str, list[Decimal]] = {
            nid: [Decimal(0)] * SLOT_COUNT for nid in node_ids
        }
        if role == "seller":
            sub_cust_map = {
                c["asset_id"]: [Decimal(x) for x in c["load_96_mw"]]
                for c in submission["customers"]
            }
            for cust in customer_assets:
                cid = cust["asset_id"]
                cnode = cust["node"]
                series = sub_cust_map[cid]
                cust_loads_96[cid] = series
                for idx in range(SLOT_COUNT):
                    extra_node_loads[cnode][idx] += series[idx]

        rows_out: list[dict[str, Any]] = []
        prices_by_node: dict[str, list[Decimal]] = {nid: [] for nid in node_ids}
        loads_by_node: dict[str, list[Decimal]] = {nid: [] for nid in node_ids}
        flows_by_line: dict[str, list[Decimal]] = {
            line["line_id"]: [] for line in line_limits
        }
        shortages_by_node: dict[str, list[Decimal]] = {nid: [] for nid in node_ids}
        slot_costs_yuan: list[Decimal] = []
        player_unit_awards: dict[str, list[Decimal]] = (
            {u["asset_id"]: [] for u in scenario["roles"]["power"]["assets"]}
            if role == "power"
            else {}
        )
        player_total_loads_96: list[Decimal] = []

        # 缓存相同时段输入（例如同一小时内 4 个 15 分钟点参数完全相同时避免重复求解）
        slot_cache: dict[
            tuple[Any, ...],
            tuple[
                Decimal,
                dict[str, Decimal],
                dict[str, Decimal],
                list[Decimal],
                list[Decimal],
            ],
        ] = {}

        for idx in range(SLOT_COUNT):
            demands = [
                base_loads[nid][idx] + extra_node_loads[nid][idx]
                for nid in node_ids
            ]
            supply_by_node: list[list[tuple[Decimal, str, int, Decimal]]] = [
                [] for _ in range(num_nodes)
            ]
            for unit in ordered_units:
                n_pos = node_pos_map[unit["node"]]
                supply_by_node[n_pos].extend(
                    _truncate_segments(
                        unit["segments"],
                        unit["avail_96"][idx],
                        unit["asset_id"],
                    )
                )
            for n_pos in range(num_nodes):
                supply_by_node[n_pos].sort(key=lambda s: (s[0], s[1], s[2]))

            cache_key = (
                tuple(demands),
                tuple(tuple(segs) for segs in supply_by_node),
            )
            cached = slot_cache.get(cache_key)
            if cached is None:
                f_base, awards_map, flows_map, shortages_list = _solve_min_cost_flow(
                    num_nodes,
                    supply_by_node,
                    line_specs,
                    demands,
                    shortage_price,
                )
                nodal_prices: list[Decimal] = []
                for n_pos in range(num_nodes):
                    eps_demands = list(demands)
                    eps_demands[n_pos] = eps_demands[n_pos] + _EPS
                    f_eps, *_ = _solve_min_cost_flow(
                        num_nodes,
                        supply_by_node,
                        line_specs,
                        eps_demands,
                        shortage_price,
                    )
                    nodal_prices.append((f_eps - f_base) / _EPS)
                cached = (f_base, awards_map, flows_map, shortages_list, nodal_prices)
                slot_cache[cache_key] = cached
            else:
                f_base, awards_map, flows_map, shortages_list, nodal_prices = cached

            slot_cost_yuan = f_base * SLOT_HOURS_DECIMAL
            slot_costs_yuan.append(slot_cost_yuan)

            for n_pos, nid in enumerate(node_ids):
                loads_by_node[nid].append(demands[n_pos])
                prices_by_node[nid].append(nodal_prices[n_pos])
                shortages_by_node[nid].append(shortages_list[n_pos])
            for line in line_limits:
                lid = line["line_id"]
                flows_by_line[lid].append(flows_map[lid])

            awards_list = [
                {
                    "asset_id": u["asset_id"],
                    "name": u["name"],
                    "node": u["node"],
                    "owner": u["owner"],
                    "award_mw": decimal_text(awards_map.get(u["asset_id"], Decimal(0))),
                }
                for u in ordered_units
            ]

            if role == "power":
                p_units_slot: list[dict[str, str]] = []
                for p_asset in scenario["roles"]["power"]["assets"]:
                    aid = p_asset["asset_id"]
                    aw = awards_map.get(aid, Decimal(0))
                    player_unit_awards[aid].append(aw)
                    p_units_slot.append({"asset_id": aid, "award_mw": decimal_text(aw)})
                player_slot: dict[str, Any] = {"units": p_units_slot}
            else:
                p_custs_slot: list[dict[str, str]] = []
                slot_p_load = Decimal(0)
                for cust in customer_assets:
                    cid = cust["asset_id"]
                    cmw = cust_loads_96[cid][idx]
                    slot_p_load += cmw
                    p_custs_slot.append({"asset_id": cid, "load_mw": decimal_text(cmw)})
                player_total_loads_96.append(slot_p_load)
                player_slot = {
                    "load_mw": decimal_text(slot_p_load),
                    "customers": p_custs_slot,
                }

            rows_out.append(
                {
                    "slot": idx + 1,
                    "time": labels[idx],
                    "loads_mw": {
                        nid: decimal_text(demands[node_pos_map[nid]])
                        for nid in node_ids
                    },
                    "prices_yuan_mwh": {
                        nid: decimal_text(nodal_prices[node_pos_map[nid]])
                        for nid in node_ids
                    },
                    "flows_mw": {
                        line["line_id"]: decimal_text(flows_map[line["line_id"]])
                        for line in line_limits
                    },
                    "total_cost_yuan": money_text(slot_cost_yuan, 2),
                    "shortage_mw": {
                        nid: decimal_text(shortages_list[node_pos_map[nid]])
                        for nid in node_ids
                    },
                    "awards": awards_list,
                    "player": player_slot,
                }
            )

        avg_prices_out = {
            nid: decimal_text(
                (sum(prices_by_node[nid], Decimal(0)) / Decimal(SLOT_COUNT)).quantize(
                    _QUANT_4, rounding=ROUND_HALF_UP
                )
            )
            for nid in node_ids
        }
        sum_cost_yuan = sum(slot_costs_yuan, Decimal(0))
        total_load_mwh = (
            sum(
                (sum(loads_by_node[nid], Decimal(0)) for nid in node_ids),
                Decimal(0),
            )
            * SLOT_HOURS_DECIMAL
        )
        total_flow_abs_mwh = (
            sum(
                (
                    sum((abs(f) for f in flows_by_line[line["line_id"]]), Decimal(0))
                    for line in line_limits
                ),
                Decimal(0),
            )
            * SLOT_HOURS_DECIMAL
        )
        total_shortage_mwh = (
            sum(
                (sum(shortages_by_node[nid], Decimal(0)) for nid in node_ids),
                Decimal(0),
            )
            * SLOT_HOURS_DECIMAL
        )

        if role == "power":
            award_by_unit_mwh = {
                aid: sum(vals, Decimal(0)) * SLOT_HOURS_DECIMAL
                for aid, vals in player_unit_awards.items()
            }
            player_summary: dict[str, Any] = {
                "award_by_unit": {
                    aid: _quantize_text(val, _QUANT_3)
                    for aid, val in award_by_unit_mwh.items()
                },
                "total_award_mwh": _quantize_text(
                    sum(award_by_unit_mwh.values(), Decimal(0)),
                    _QUANT_3,
                ),
            }
        else:
            by_customer_mwh = {
                cust["asset_id"]: sum(cust_loads_96[cust["asset_id"]], Decimal(0))
                * SLOT_HOURS_DECIMAL
                for cust in customer_assets
            }
            player_summary = {
                "declared_load_mwh": _quantize_text(
                    sum(by_customer_mwh.values(), Decimal(0)),
                    _QUANT_3,
                ),
                "by_customer_mwh": {
                    cid: _quantize_text(val, _QUANT_3)
                    for cid, val in by_customer_mwh.items()
                },
            }

        curves: dict[str, Any] = {
            "labels": labels,
            "total_load_mw": [
                decimal_text(
                    sum((loads_by_node[nid][idx] for nid in node_ids), Decimal(0))
                )
                for idx in range(SLOT_COUNT)
            ],
            "loads_mw": {
                nid: [decimal_text(v) for v in loads_by_node[nid]]
                for nid in node_ids
            },
            "prices_yuan_mwh": {
                nid: [decimal_text(v) for v in prices_by_node[nid]]
                for nid in node_ids
            },
            "flows_mw": {
                line["line_id"]: [
                    decimal_text(v) for v in flows_by_line[line["line_id"]]
                ]
                for line in line_limits
            },
        }
        if role == "power":
            curves["player_units_mw"] = {
                aid: [decimal_text(v) for v in player_unit_awards[aid]]
                for aid in player_unit_awards
            }
        else:
            curves["player_customers_mw"] = {
                cust["asset_id"]: [
                    decimal_text(v) for v in cust_loads_96[cust["asset_id"]]
                ]
                for cust in customer_assets
            }
            curves["player_total_mw"] = [
                decimal_text(v) for v in player_total_loads_96
            ]

        line_desc = (
            "单节点无跨区联络线约束"
            if not line_limits
            else "链式联络线限额："
            + "、".join(
                f"{l['line_id']} [{l['min_mw']}, {l['max_mw']}] MW"
                for l in line_limits
            )
        )
        result_obj = {
            "intervals": SLOT_COUNT,
            "slot_minutes": SLOT_MINUTES,
            "labels": labels,
            "rows": rows_out,
            "summary": {
                "avg_prices_yuan_mwh": avg_prices_out,
                "total_yuan": money_text(sum_cost_yuan, 2),
                "total_load_mwh": _quantize_text(total_load_mwh, _QUANT_3),
                "total_flow_abs_mwh": _quantize_text(total_flow_abs_mwh, _QUANT_3),
                "shortage_mwh": _quantize_text(total_shortage_mwh, _QUANT_3),
                "player": player_summary,
            },
            "curves": curves,
            "methodology": [
                f"{_notice(scenario)}：日前市场采用 96 个 15 分钟时段（单时段 0.25 小时）× {num_nodes} 节点（{','.join(node_ids)}）无损运输网络经济调度模型，不含机组启停与爬坡约束。",
                f"{line_desc}；采用带势 Dijkstra 连续容量最小费用最大流求解，并在等成本解中最小化跨线绝对潮流以消除无损环流。",
                "各节点供给段按 (报价升序, asset_id 升序, 分段序号升序) 出清，风电机组可用上限按 96 点预测可用出力逐时段截断。",
                f"各节点电价采用右侧增量成本法（ΔD = {decimal_text(_EPS)} MW，price_x = (F_eps - F_base) / 0.001）计算教学边际电价，单时段系统费用 = F_base × 0.25；缺供电量按惩罚价 {decimal_text(shortage_price)} 元/MWh 计入。",
            ],
            "notice": _notice(scenario),
        }

    state["day_ahead"]["result"] = result_obj
    state["stages"][DAY_AHEAD] = "done"
    _sync_status(state)
    return day_ahead_view(scenario, state)


# ---------------------------------------------------------------------------
# Stage 4: 月度综合结算（完整科目 + 月/日/96分时报表）
# ---------------------------------------------------------------------------


def _format_settlement_metrics(
    raw: dict[str, Decimal],
    *,
    include_aliases: bool = False,
) -> dict[str, str]:
    actual = raw["actual_mwh"]
    profit = raw["profit_yuan"]
    with localcontext() as ctx:
        ctx.prec = 64
        unit_profit = profit / actual if actual > 0 else Decimal(0)

    out = {
        "contract_quantity_mwh": _quantize_text(raw["contract_quantity_mwh"], _QUANT_3),
        "contract_amount_yuan": money_text(raw["contract_amount_yuan"], 2),
        "difference_yuan": money_text(raw["difference_yuan"], 2),
        "spot_amount_yuan": money_text(raw["spot_amount_yuan"], 2),
        "fuel_cost_yuan": money_text(raw["fuel_cost_yuan"], 2),
        "environment_cost_yuan": money_text(raw["environment_cost_yuan"], 2),
        "no_load_cost_yuan": money_text(raw["no_load_cost_yuan"], 2),
        "retail_income_yuan": money_text(raw["retail_income_yuan"], 2),
        "delivery_income_yuan": money_text(raw["delivery_income_yuan"], 2),
        "delivery_cost_yuan": money_text(raw["delivery_cost_yuan"], 2),
        "rt_deviation_yuan": money_text(raw["rt_deviation_yuan"], 2),
        "total_income_yuan": money_text(raw["total_income_yuan"], 2),
        "total_cost_yuan": money_text(raw["total_cost_yuan"], 2),
        "profit_yuan": money_text(profit, 2),
        "actual_mwh": _quantize_text(actual, _QUANT_3),
        "da_mwh": _quantize_text(raw["da_mwh"], _QUANT_3),
        "unit_profit_yuan_mwh": money_text(unit_profit, 2),
    }
    if include_aliases:
        out["contract_volume_mwh"] = out["contract_quantity_mwh"]
        out["total_actual_mwh"] = out["actual_mwh"]
        out["contract_mwh"] = out["contract_quantity_mwh"]
    return out


def _empty_metric_acc() -> dict[str, Decimal]:
    return {
        "contract_quantity_mwh": Decimal(0),
        "contract_amount_yuan": Decimal(0),
        "difference_yuan": Decimal(0),
        "spot_amount_yuan": Decimal(0),
        "fuel_cost_yuan": Decimal(0),
        "environment_cost_yuan": Decimal(0),
        "no_load_cost_yuan": Decimal(0),
        "retail_income_yuan": Decimal(0),
        "delivery_income_yuan": Decimal(0),
        "delivery_cost_yuan": Decimal(0),
        "rt_deviation_yuan": Decimal(0),
        "total_income_yuan": Decimal(0),
        "total_cost_yuan": Decimal(0),
        "profit_yuan": Decimal(0),
        "actual_mwh": Decimal(0),
        "da_mwh": Decimal(0),
    }


def _add_metrics_into(dst: dict[str, Decimal], src: dict[str, Decimal]) -> None:
    for key, val in src.items():
        dst[key] += val


def settlement_view(scenario: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    role = _validate_role(scenario, state["role"])
    if (
        state["stages"].get(DAY_AHEAD) != "done"
        or state["day_ahead"].get("result") is None
    ):
        raise PowerBlockedError(
            "日前交易尚未完成，无法生成结算报告",
            code="SETTLEMENT_NOT_READY",
        )

    node_count = _scenario_node_count(scenario, state)
    node_ids = _scenario_node_ids(scenario)
    labels = _scenario_labels_96(scenario)
    role_cfg = scenario["roles"][role]
    role_assets = role_cfg["assets"]
    totals = contract_totals(scenario, state)
    da_rows = state["day_ahead"]["result"]["rows"]

    with localcontext() as ctx:
        ctx.prec = 64
        days_int = int(scenario["days"])
        days = Decimal(days_int)
        weights = [Decimal(w) for w in scenario["contract_weights_96"]]
        p_rt = [Decimal(p) for p in scenario["rt_price_96"]]
        fuel_prices = {
            nid: Decimal(val)
            for nid, val in scenario["fuel_prices_yuan_per_ton"].items()
        }
        retail_price = (
            Decimal(role_cfg["retail_price_yuan_mwh"])
            if role == "seller"
            else Decimal(0)
        )

        # 提取各资产 96 时段日前中标/申报 MW
        da_mw_by_asset: dict[str, list[Decimal]] = {
            a["asset_id"]: [] for a in role_assets
        }
        for idx in range(SLOT_COUNT):
            p_slot = da_rows[idx]["player"]
            if role == "power":
                u_map = {
                    u["asset_id"]: Decimal(u["award_mw"])
                    for u in p_slot["units"]
                }
                for a in role_assets:
                    aid = a["asset_id"]
                    da_mw_by_asset[aid].append(u_map.get(aid, Decimal(0)))
            else:
                c_map = {
                    c["asset_id"]: Decimal(c["load_mw"])
                    for c in p_slot["customers"]
                }
                for a in role_assets:
                    aid = a["asset_id"]
                    da_mw_by_asset[aid].append(c_map.get(aid, Decimal(0)))

        monthly_acc_by_asset: dict[str, dict[str, Decimal]] = {
            a["asset_id"]: _empty_metric_acc() for a in role_assets
        }
        daily_acc_by_asset: dict[str, dict[str, Decimal]] = {
            a["asset_id"]: _empty_metric_acc() for a in role_assets
        }
        monthly_total_acc = _empty_metric_acc()
        daily_total_acc = _empty_metric_acc()

        hourly_report: list[dict[str, Any]] = []

        for idx in range(SLOT_COUNT):
            w_i = weights[idx]
            rt_p = p_rt[idx]
            slot_prices_text = copy.deepcopy(da_rows[idx]["prices_yuan_mwh"])
            slot_prices_dec = {
                nid: Decimal(slot_prices_text[nid]) for nid in node_ids
            }

            slot_total_day_acc = _empty_metric_acc()
            slot_rows_out: list[dict[str, Any]] = []

            for asset in role_assets:
                aid = asset["asset_id"]
                anode = asset["node"]
                atype = asset.get("type", "customer")
                p_da_i = slot_prices_dec[anode]

                asset_c_qty_m = Decimal(totals["by_asset"][aid]["quantity_mwh"])
                asset_c_amt_m = Decimal(totals["by_asset"][aid]["amount_yuan"])

                q_c_month = asset_c_qty_m * w_i
                c_c_month = asset_c_amt_m * w_i
                q_c_day = q_c_month / days
                c_c_day = c_c_month / days

                da_mw = da_mw_by_asset[aid][idx]
                if role == "power":
                    if "actual_mw_96" in asset:
                        actual_mw = Decimal(asset["actual_mw_96"][idx])
                    else:
                        actual_mw = da_mw
                else:
                    actual_mw = Decimal(asset["actual_load_96_mw"][idx])

                q_da_day = da_mw * SLOT_HOURS_DECIMAL
                q_act_day = actual_mw * SLOT_HOURS_DECIMAL
                q_da_month = q_da_day * days
                q_act_month = q_act_day * days

                spot_day = q_da_day * p_da_i
                spot_month = q_da_month * p_da_i
                diff_month = c_c_month - q_c_month * p_da_i
                diff_day = diff_month / days
                rt_dev_day = (q_act_day - q_da_day) * rt_p
                rt_dev_month = (q_act_month - q_da_month) * rt_p

                if role == "power":
                    cap_mw = Decimal(asset["capacity_mw"])
                    r = actual_mw / cap_mw if cap_mw > 0 else Decimal(0)
                    if r < 0:
                        r = Decimal(0)
                    elif r > 1:
                        r = Decimal(1)
                    fa = Decimal(asset.get("fuel_a", "0"))
                    fb = Decimal(asset.get("fuel_b", "0"))
                    fc = Decimal(asset.get("fuel_c", "0"))
                    fuel_rate = fa * r * r + fb * r + fc
                    f_price = fuel_prices[anode]

                    fuel_day = q_act_day * fuel_rate * f_price
                    fuel_month = q_act_month * fuel_rate * f_price

                    env_rate = Decimal(asset.get("co2_yuan_per_mwh", "0")) + Decimal(
                        asset.get("pollution_yuan_per_mwh", "0")
                    )
                    env_day = q_act_day * env_rate
                    env_month = q_act_month * env_rate

                    no_load_hr = Decimal(
                        asset.get("no_load_cost_yuan_per_hour", "0")
                    )
                    no_load_day = no_load_hr * SLOT_HOURS_DECIMAL
                    no_load_month = no_load_day * days

                    ret_inc_day = ret_inc_month = Decimal(0)
                    del_inc_day = del_inc_month = Decimal(0)
                    del_cst_day = del_cst_month = Decimal(0)

                    inc_day = spot_day + diff_day + rt_dev_day
                    inc_month = spot_month + diff_month + rt_dev_month
                    cst_day = fuel_day + env_day + no_load_day
                    cst_month = fuel_month + env_month + no_load_month
                else:
                    fuel_day = fuel_month = Decimal(0)
                    env_day = env_month = Decimal(0)
                    no_load_day = no_load_month = Decimal(0)

                    deliv_price = Decimal(asset["delivery_price_yuan_mwh"])
                    ret_inc_day = q_act_day * retail_price
                    ret_inc_month = q_act_month * retail_price
                    del_inc_day = q_act_day * deliv_price
                    del_inc_month = q_act_month * deliv_price
                    del_cst_day = q_da_day * deliv_price
                    del_cst_month = q_da_month * deliv_price

                    inc_day = ret_inc_day + del_inc_day
                    inc_month = ret_inc_month + del_inc_month
                    cst_day = spot_day + diff_day + rt_dev_day + del_cst_day
                    cst_month = spot_month + diff_month + rt_dev_month + del_cst_month

                prof_day = inc_day - cst_day
                prof_month = inc_month - cst_month

                day_item = {
                    "contract_quantity_mwh": q_c_day,
                    "contract_amount_yuan": c_c_day,
                    "difference_yuan": diff_day,
                    "spot_amount_yuan": spot_day,
                    "fuel_cost_yuan": fuel_day,
                    "environment_cost_yuan": env_day,
                    "no_load_cost_yuan": no_load_day,
                    "retail_income_yuan": ret_inc_day,
                    "delivery_income_yuan": del_inc_day,
                    "delivery_cost_yuan": del_cst_day,
                    "rt_deviation_yuan": rt_dev_day,
                    "total_income_yuan": inc_day,
                    "total_cost_yuan": cst_day,
                    "profit_yuan": prof_day,
                    "actual_mwh": q_act_day,
                    "da_mwh": q_da_day,
                }
                month_item = {
                    "contract_quantity_mwh": q_c_month,
                    "contract_amount_yuan": c_c_month,
                    "difference_yuan": diff_month,
                    "spot_amount_yuan": spot_month,
                    "fuel_cost_yuan": fuel_month,
                    "environment_cost_yuan": env_month,
                    "no_load_cost_yuan": no_load_month,
                    "retail_income_yuan": ret_inc_month,
                    "delivery_income_yuan": del_inc_month,
                    "delivery_cost_yuan": del_cst_month,
                    "rt_deviation_yuan": rt_dev_month,
                    "total_income_yuan": inc_month,
                    "total_cost_yuan": cst_month,
                    "profit_yuan": prof_month,
                    "actual_mwh": q_act_month,
                    "da_mwh": q_da_month,
                }

                _add_metrics_into(daily_acc_by_asset[aid], day_item)
                _add_metrics_into(monthly_acc_by_asset[aid], month_item)
                _add_metrics_into(slot_total_day_acc, day_item)

                formatted_slot_row = _format_settlement_metrics(
                    day_item, include_aliases=True
                )
                slot_rows_out.append(
                    {
                        "asset_id": aid,
                        "asset_name": asset["name"],
                        "node": anode,
                        "type": atype,
                        "da_price_yuan_mwh": decimal_text(p_da_i),
                        "rt_price_yuan_mwh": decimal_text(rt_p),
                        **formatted_slot_row,
                    }
                )

            _add_metrics_into(daily_total_acc, slot_total_day_acc)
            hourly_report.append(
                {
                    "slot": idx + 1,
                    "time": labels[idx],
                    "prices_yuan_mwh": slot_prices_text,
                    "rt_price_yuan_mwh": decimal_text(rt_p),
                    "rows": slot_rows_out,
                    "total": _format_settlement_metrics(
                        slot_total_day_acc, include_aliases=True
                    ),
                }
            )

        for asset in role_assets:
            aid = asset["asset_id"]
            _add_metrics_into(monthly_total_acc, monthly_acc_by_asset[aid])

        monthly_rows = [
            {
                "asset_id": a["asset_id"],
                "asset_name": a["name"],
                "node": a["node"],
                "type": a.get("type", "customer"),
                **_format_settlement_metrics(monthly_acc_by_asset[a["asset_id"]]),
            }
            for a in role_assets
        ]
        daily_rows = [
            {
                "asset_id": a["asset_id"],
                "asset_name": a["name"],
                "node": a["node"],
                "type": a.get("type", "customer"),
                **_format_settlement_metrics(daily_acc_by_asset[a["asset_id"]]),
            }
            for a in role_assets
        ]

        monthly_total_fmt = _format_settlement_metrics(
            monthly_total_acc, include_aliases=True
        )
        daily_total_fmt = _format_settlement_metrics(
            daily_total_acc, include_aliases=True
        )

        components = {
            "contract_volume_mwh": monthly_total_fmt["contract_volume_mwh"],
            "contract_amount_yuan": monthly_total_fmt["contract_amount_yuan"],
            "difference_yuan": monthly_total_fmt["difference_yuan"],
            "spot_amount_yuan": monthly_total_fmt["spot_amount_yuan"],
            "fuel_cost_yuan": monthly_total_fmt["fuel_cost_yuan"],
            "environment_cost_yuan": monthly_total_fmt["environment_cost_yuan"],
            "no_load_cost_yuan": monthly_total_fmt["no_load_cost_yuan"],
            "retail_income_yuan": monthly_total_fmt["retail_income_yuan"],
            "delivery_income_yuan": monthly_total_fmt["delivery_income_yuan"],
            "delivery_cost_yuan": monthly_total_fmt["delivery_cost_yuan"],
            "rt_deviation_yuan": monthly_total_fmt["rt_deviation_yuan"],
            "total_income_yuan": monthly_total_fmt["total_income_yuan"],
            "total_cost_yuan": monthly_total_fmt["total_cost_yuan"],
            "profit_yuan": monthly_total_fmt["profit_yuan"],
            "total_actual_mwh": monthly_total_fmt["total_actual_mwh"],
            "unit_profit_yuan_mwh": monthly_total_fmt["unit_profit_yuan_mwh"],
        }

    methodology = [
        f"{_notice(scenario)}：本报告基于 v2 多节点 96 点（15 分钟）三阶段教学模型合成结算，不代表任何省级电力市场真实结算单据。",
        "中长期与差价合约口径：按资产/客户汇总峰平谷集中竞价（统一出清价）与滚动撮合（被动方价格）净合约电量/金额，并按 96 点典型负荷权重（合计精确为 1）分解，计算差价电费 difference = C_contract - Σ q_contract × p_DA_node。",
        f"现货与实时偏差口径：各资产按所在节点日前边际电价结算日前现货电费 spot = Σ Q_DA × p_DA_node，实际与日前偏差按实时电价结算 rt_deviation = Σ (Q_actual - Q_DA) × p_RT；满足恒等式 spot + difference + rt_deviation = C_contract + Σ(Q_DA - Q_contract)p_DA + rt_deviation（全月按典型日 × {days_int} 天折算）。",
        "发电侧成本口径：燃煤机组实际出力等于日前中标出力，负载率 r = clamp(actual_mw / capacity_mw, 0, 1)，单位煤耗 = fuel_a·r² + fuel_b·r + fuel_c（吨/MWh）乘以所在节点煤价计入燃料成本，按 (CO₂ + 污染) 单价计入环保成本，按空载小时成本 × 24 × 天数计入空载成本；风电机组按 96 点实际风电出力核算偏差，燃料/环保/空载成本均为 0。",
        "售电侧收支口径：总收入包含按实际用电量计收的零售电费（retail_income）与输配代收电费（delivery_income）；总成本包含日前现货、中长期差价、实时偏差以及按日前申报电量计付的输配代付成本（delivery_cost）。",
        f"月/日/分时报表对账口径：hourly 报表展示典型日 96 个 15 分钟时段单日明细（空载成本按每时段 0.25 小时均摊），daily 报表为典型日单日汇总（等于月度报表除以 {days_int} 天），monthly 报表为全月 {days_int} 天汇总。",
    ]

    return {
        "role": role,
        "role_label": role_cfg["label"],
        "month": scenario["month"],
        "days": days_int,
        "node_count": node_count,
        "notice": _notice(scenario),
        "contract_quantity_mwh": monthly_total_fmt["contract_quantity_mwh"],
        "contract_amount_yuan": monthly_total_fmt["contract_amount_yuan"],
        "total_actual_mwh": monthly_total_fmt["total_actual_mwh"],
        "revenue_yuan": monthly_total_fmt["total_income_yuan"],
        "cost_yuan": monthly_total_fmt["total_cost_yuan"],
        "profit_yuan": monthly_total_fmt["profit_yuan"],
        "unit_profit_yuan_mwh": monthly_total_fmt["unit_profit_yuan_mwh"],
        "components": components,
        "reports": {
            "monthly": {
                "rows": monthly_rows,
                "total": monthly_total_fmt,
            },
            "daily": {
                "rows": daily_rows,
                "total": daily_total_fmt,
            },
            "hourly": hourly_report,
        },
        "methodology": methodology,
    }


def calculate_settlement(
    scenario: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    """触发月度结算重算并在 state 中保存最新快照（幂等、确定性）。"""
    report = settlement_view(scenario, state)
    state["settlement"] = copy.deepcopy(report)
    return report
