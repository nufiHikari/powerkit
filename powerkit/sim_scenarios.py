"""电力交易教学仿真 v2 内置场景定义与确定性多节点 96 点合成数据。"""

from __future__ import annotations

import copy
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Any

from powerkit.models import PowerInputError, PowerNotFoundError, decimal_text

SIM_NOTICE = "教学仿真，非真实交易或结算依据"
DEFAULT_SCENARIO_ID = "monthly_2026_01"

MIN_NODES = 1
MAX_NODES = 5
DEFAULT_NODES = 2
ALL_NODES: tuple[str, ...] = ("A", "B", "C", "D", "E")

SLOT_COUNT = 96
SLOT_MINUTES = 15
SLOT_HOURS_DECIMAL = Decimal("0.25")

PERIODS: tuple[str, ...] = ("peak", "flat", "valley")
PERIOD_LABELS: dict[str, str] = {
    "peak": "峰段",
    "flat": "平段",
    "valley": "谷段",
}
PERIOD_HOURS: dict[str, tuple[int, ...]] = {
    "peak": (8, 9, 10, 11, 14, 15, 16, 17),
    "flat": (6, 7, 12, 13, 18, 19, 20, 21),
    "valley": (0, 1, 2, 3, 4, 5, 22, 23),
}
_HOUR_TO_PERIOD: dict[int, str] = {
    hour: period
    for period, hours in PERIOD_HOURS.items()
    for hour in hours
}

SLOT_LABELS_96: list[str] = [
    f"{((slot - 1) * SLOT_MINUTES) // 60:02d}:{((slot - 1) * SLOT_MINUTES) % 60:02d}"
    for slot in range(1, SLOT_COUNT + 1)
]

_ALL_FUEL_PRICES: dict[str, str] = {
    "A": "800",
    "B": "850",
    "C": "820",
    "D": "870",
    "E": "810",
}

# 节点基础负荷分配比例（n>=3 时和精确为 1，略偏节点 A，总负荷曲线不变）
_NODE_LOAD_SHARES: dict[int, tuple[str, ...]] = {
    1: ("1",),
    3: ("0.45", "0.30", "0.25"),
    4: ("0.35", "0.25", "0.22", "0.18"),
    5: ("0.30", "0.22", "0.18", "0.16", "0.14"),
}

# n>=3 链式线路传输极限（MW）；n=2 固定使用 ±25 MW
_MULTI_NODE_LINE_CAPS: dict[str, str] = {
    "A-B": "30",
    "B-C": "25",
    "C-D": "25",
    "D-E": "20",
}

# 各节点 NPC 可调火电/燃气机组两段报价（前 40% / 后 60%，随节点与燃料价确定）
_NPC_THERMAL_META: dict[str, tuple[str, str, str, str]] = {
    "A": ("npc_coal_a", "燃煤A", "260", "330"),
    "B": ("npc_gas_b", "燃气B", "310", "380"),
    "C": ("npc_coal_c", "燃煤C", "285", "355"),
    "D": ("npc_gas_d", "燃气D", "325", "395"),
    "E": ("npc_coal_e", "燃煤E", "275", "345"),
}

_PERIOD_PRICE_SHIFT: dict[str, int] = {
    "peak": 60,
    "flat": 0,
    "valley": -70,
}

_RAW_TOTAL_TYPICAL_DAY = (
    9, 8, 8, 8, 8, 9, 11, 12, 13, 14, 15, 15,
    14, 14, 14, 14, 15, 16, 16, 15, 14, 13, 12, 13,
)
_RAW_NPC_LOAD_A = (
    70, 66, 64, 62, 64, 68, 78, 86, 92, 96, 98, 100,
    98, 96, 94, 96, 100, 104, 108, 104, 98, 90, 82, 76,
)
_RAW_NPC_LOAD_B = (
    40, 38, 36, 35, 36, 38, 44, 50, 54, 56, 58, 60,
    58, 56, 55, 56, 58, 60, 62, 60, 56, 50, 46, 42,
)
_RAW_NPC_WIND = (
    30, 34, 36, 38, 36, 32, 28, 24, 20, 18, 16, 14,
    12, 14, 18, 22, 26, 30, 32, 34, 36, 38, 36, 32,
)
_RAW_PLAYER_WIND_FORECAST = (
    40, 42, 44, 46, 48, 50, 48, 46, 44, 42, 40, 38,
    36, 34, 32, 30, 32, 34, 36, 38, 40, 42, 44, 42,
)
_RAW_PLAYER_WIND_ACTUAL = (
    36, 38, 40, 42, 44, 46, 44, 42, 40, 38, 36, 34,
    32, 30, 28, 26, 28, 30, 32, 34, 36, 38, 40, 38,
)
_RAW_PRICE_FORECAST = (
    200, 190, 185, 180, 185, 200, 250, 300, 350, 400, 420, 430,
    440, 420, 390, 370, 360, 390, 430, 470, 490, 450, 370, 280,
)
_RAW_RT_PRICE = (
    230, 220, 215, 210, 215, 235, 280, 330, 380, 420, 440, 450,
    460, 440, 410, 390, 380, 410, 450, 490, 520, 470, 390, 300,
)


def _expand_24_to_96(series_24: tuple[int, ...] | list[str]) -> list[str]:
    out: list[str] = []
    for val in series_24:
        text = str(val)
        out.extend((text, text, text, text))
    return out


def slot_period(slot: int) -> str:
    if isinstance(slot, bool) or not isinstance(slot, int) or not (1 <= slot <= SLOT_COUNT):
        raise PowerInputError(f"slot 必须在 1–{SLOT_COUNT} 之间", code="INVALID_PARAMS")
    hour = (slot - 1) // 4
    return _HOUR_TO_PERIOD[hour]


# 保留 24h 常量以兼容外部导入，同时提供 96 点标准常量
TOTAL_TYPICAL_DAY: list[str] = [str(x) for x in _RAW_TOTAL_TYPICAL_DAY]
NPC_LOAD_A: list[str] = [str(x) for x in _RAW_NPC_LOAD_A]
NPC_LOAD_B: list[str] = [str(x) for x in _RAW_NPC_LOAD_B]
NPC_WIND: list[str] = [str(x) for x in _RAW_NPC_WIND]
PLAYER_WIND_FORECAST: list[str] = [str(x) for x in _RAW_PLAYER_WIND_FORECAST]
PLAYER_WIND_ACTUAL: list[str] = [str(x) for x in _RAW_PLAYER_WIND_ACTUAL]
PRICE_FORECAST: list[str] = [str(x) for x in _RAW_PRICE_FORECAST]
RT_PRICE: list[str] = [str(x) for x in _RAW_RT_PRICE]

TOTAL_TYPICAL_DAY_96: list[str] = _expand_24_to_96(_RAW_TOTAL_TYPICAL_DAY)
NPC_LOAD_A_96: list[str] = _expand_24_to_96(_RAW_NPC_LOAD_A)
NPC_LOAD_B_96: list[str] = _expand_24_to_96(_RAW_NPC_LOAD_B)
NPC_WIND_96: list[str] = _expand_24_to_96(_RAW_NPC_WIND)
PLAYER_WIND_FORECAST_96: list[str] = _expand_24_to_96(_RAW_PLAYER_WIND_FORECAST)
PLAYER_WIND_ACTUAL_96: list[str] = _expand_24_to_96(_RAW_PLAYER_WIND_ACTUAL)
PRICE_FORECAST_96: list[str] = _expand_24_to_96(_RAW_PRICE_FORECAST)
RT_PRICE_96: list[str] = _expand_24_to_96(_RAW_RT_PRICE)


def _validate_node_count(node_count: object) -> int:
    if (
        isinstance(node_count, bool)
        or not isinstance(node_count, int)
        or not (MIN_NODES <= node_count <= MAX_NODES)
    ):
        raise PowerInputError(
            f"节点数 node_count 必须是 {MIN_NODES}–{MAX_NODES} 之间的整数",
            code="INVALID_PARAMS",
        )
    return node_count


def _build_scaled_curve_96(base_96: list[str], ratio: str) -> list[str]:
    factor = Decimal(ratio)
    with localcontext() as ctx:
        ctx.prec = 64
        return [decimal_text(Decimal(val) * factor) for val in base_96]


def _build_contract_weights_96(typical_96: list[str]) -> list[str]:
    quant = Decimal("0.00000001")
    with localcontext() as ctx:
        ctx.prec = 64
        total = sum((Decimal(val) for val in typical_96), Decimal(0))
        first_95 = [
            (Decimal(val) / total).quantize(quant, rounding=ROUND_HALF_UP)
            for val in typical_96[:95]
        ]
        last = Decimal(1) - sum(first_95, Decimal(0))
        weights = [*first_95, last]
        return [decimal_text(w) for w in weights]


def _build_period_weights(weights_96: list[str]) -> dict[str, str]:
    with localcontext() as ctx:
        ctx.prec = 64
        acc: dict[str, Decimal] = {p: Decimal(0) for p in PERIODS}
        for idx, w_str in enumerate(weights_96):
            p = slot_period(idx + 1)
            acc[p] += Decimal(w_str)
        return {p: decimal_text(acc[p]) for p in PERIODS}


def _build_node_loads_96(
    node_count: int,
    node_ids: list[str],
) -> tuple[dict[str, list[str]], list[str]]:
    raw_total_24 = tuple(
        _RAW_NPC_LOAD_A[h] + _RAW_NPC_LOAD_B[h] for h in range(24)
    )
    total_96 = _expand_24_to_96(raw_total_24)
    if node_count == 2:
        return (
            {
                "A": list(NPC_LOAD_A_96),
                "B": list(NPC_LOAD_B_96),
            },
            total_96,
        )
    if node_count == 1:
        return ({"A": list(total_96)}, total_96)

    shares = _NODE_LOAD_SHARES[node_count]
    node_loads: dict[str, list[str]] = {}
    for nid, share in zip(node_ids, shares):
        node_loads[nid] = _build_scaled_curve_96(total_96, share)
    return node_loads, total_96


def _build_line_limits(node_count: int, node_ids: list[str]) -> list[dict[str, str]]:
    if node_count == 1:
        return []
    if node_count == 2:
        return [
            {
                "line_id": "A-B",
                "from_node": "A",
                "to_node": "B",
                "min_mw": "-25",
                "max_mw": "25",
            }
        ]
    lines: list[dict[str, str]] = []
    for idx in range(node_count - 1):
        u = node_ids[idx]
        v = node_ids[idx + 1]
        lid = f"{u}-{v}"
        cap = _MULTI_NODE_LINE_CAPS[lid]
        lines.append(
            {
                "line_id": lid,
                "from_node": u,
                "to_node": v,
                "min_mw": f"-{cap}",
                "max_mw": cap,
            }
        )
    return lines


def _build_npc_day_ahead_generators(
    node_count: int,
    node_ids: list[str],
    node_loads_96: dict[str, list[str]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, list[str]]]]:
    generators: list[dict[str, Any]] = []
    with localcontext() as ctx:
        ctx.prec = 64
        for nid in node_ids:
            peak_mw = max(Decimal(x) for x in node_loads_96[nid])
            # 按该节点峰值负荷约 2 倍向上取 10 MW 整数倍（至少 50 MW）
            raw_twice = peak_mw * Decimal(2)
            rounded_tens = int(((raw_twice + Decimal("9.999999")) // Decimal(10)) * 10)
            cap_int = max(50, rounded_tens)
            seg1_end = (cap_int * 4) // 10
            aid, name, p1, p2 = _NPC_THERMAL_META[nid]
            generators.append(
                {
                    "asset_id": aid,
                    "name": name,
                    "node": nid,
                    "capacity_mw": str(cap_int),
                    "availability": "capacity",
                    "segments": [
                        {
                            "start_mw": "0",
                            "end_mw": str(seg1_end),
                            "price_yuan_mwh": p1,
                        },
                        {
                            "start_mw": str(seg1_end),
                            "end_mw": str(cap_int),
                            "price_yuan_mwh": p2,
                        },
                    ],
                }
            )

    renewable_forecast: dict[str, dict[str, list[str]]] = {nid: {} for nid in node_ids}
    if node_count == 1:
        renewable_forecast["A"] = {
            "player_wind": list(PLAYER_WIND_FORECAST_96),
            "npc_wind": list(NPC_WIND_96),
        }
        generators.append(
            {
                "asset_id": "npc_wind_a",
                "name": "风电A",
                "node": "A",
                "capacity_mw": "60",
                "availability": "series_96",
                "availability_mw_96": list(NPC_WIND_96),
                "segments": [
                    {"start_mw": "0", "end_mw": "60", "price_yuan_mwh": "0"},
                ],
            }
        )
    else:
        renewable_forecast["B"] = {
            "player_wind": list(PLAYER_WIND_FORECAST_96),
            "npc_wind": list(NPC_WIND_96),
        }
        generators.append(
            {
                "asset_id": "npc_wind_b",
                "name": "风电B",
                "node": "B",
                "capacity_mw": "60",
                "availability": "series_96",
                "availability_mw_96": list(NPC_WIND_96),
                "segments": [
                    {"start_mw": "0", "end_mw": "60", "price_yuan_mwh": "0"},
                ],
            }
        )
        if node_count >= 3:
            npc_wind_c_96 = _expand_24_to_96(tuple(x // 2 for x in _RAW_NPC_WIND))
            renewable_forecast["C"] = {
                "npc_wind": list(npc_wind_c_96),
            }
            generators.append(
                {
                    "asset_id": "npc_wind_c",
                    "name": "风电C",
                    "node": "C",
                    "capacity_mw": "30",
                    "availability": "series_96",
                    "availability_mw_96": list(npc_wind_c_96),
                    "segments": [
                        {"start_mw": "0", "end_mw": "30", "price_yuan_mwh": "0"},
                    ],
                }
            )

    return generators, renewable_forecast


def _build_npc_central_bids(node_ids: list[str]) -> list[dict[str, Any]]:
    n = len(node_ids)
    n0 = node_ids[0]
    n1 = node_ids[1 % n]
    n2 = node_ids[2 % n]

    seller_templates = (
        (
            "npc_seller_1",
            "华能燃煤电厂",
            "npc_cgen_1",
            "华能燃煤#1",
            n0,
            ((1, "3000", 260), (2, "3500", 300), (3, "3500", 345)),
        ),
        (
            "npc_seller_2",
            "国电燃气电厂",
            "npc_cgen_2",
            "国电燃气#1",
            n1,
            ((1, "2500", 285), (2, "3000", 325), (3, "3000", 375)),
        ),
        (
            "npc_seller_3",
            "绿源风电场",
            "npc_cgen_3",
            "绿源风电#1",
            n2,
            ((1, "2000", 190), (2, "2000", 230)),
        ),
    )
    buyer_templates = (
        (
            "npc_buyer_1",
            "星辰售电公司",
            "npc_cload_1",
            "星辰代理负荷",
            n0,
            ((1, "3500", 410), (2, "3000", 365), (3, "2500", 320)),
        ),
        (
            "npc_buyer_2",
            "远大售电公司",
            "npc_cload_2",
            "远大代理负荷",
            n1,
            ((1, "3000", 390), (2, "3000", 345), (3, "2500", 300)),
        ),
        (
            "npc_buyer_3",
            "宏达大工业用户",
            "npc_cload_3",
            "宏达专线负荷",
            n2,
            ((1, "2500", 375), (2, "2500", 330)),
        ),
    )

    bids: list[dict[str, Any]] = []
    for period in PERIODS:
        shift = _PERIOD_PRICE_SHIFT[period]
        for pid, pname, aid, aname, node, segs in seller_templates:
            for seg_no, qty, base_price in segs:
                bids.append(
                    {
                        "participant_id": pid,
                        "participant_name": pname,
                        "asset_id": aid,
                        "asset_name": aname,
                        "node": node,
                        "period": period,
                        "segment": seg_no,
                        "side": "sell",
                        "quantity_mwh": qty,
                        "price_yuan_mwh": str(base_price + shift),
                    }
                )
        for pid, pname, aid, aname, node, segs in buyer_templates:
            for seg_no, qty, base_price in segs:
                bids.append(
                    {
                        "participant_id": pid,
                        "participant_name": pname,
                        "asset_id": aid,
                        "asset_name": aname,
                        "node": node,
                        "period": period,
                        "segment": seg_no,
                        "side": "buy",
                        "quantity_mwh": qty,
                        "price_yuan_mwh": str(base_price + shift),
                    }
                )
    return bids


def _build_npc_rolling_orders(node_ids: list[str]) -> list[dict[str, Any]]:
    n = len(node_ids)
    n0 = node_ids[0]
    n1 = node_ids[1 % n]
    n2 = node_ids[2 % n]

    # 每 period 买盘与卖盘均不少于 2 个价档、最优买价 < 最优卖价，且最优买/卖价档各有 2 笔委托（order_count=2）
    sell_templates = (
        ("npc_roll_s1", "市场卖方甲", "npc_rgen_1", "市场卖方机组甲", n0, "2000", 330),
        ("npc_roll_s2", "市场卖方乙", "npc_rgen_2", "市场卖方机组乙", n1, "1500", 330),
        ("npc_roll_s3", "市场卖方丙", "npc_rgen_3", "市场卖方机组丙", n2, "3000", 345),
    )
    buy_templates = (
        ("npc_roll_b1", "市场买方甲", "npc_rload_1", "市场买方负荷甲", n0, "2000", 320),
        ("npc_roll_b2", "市场买方乙", "npc_rload_2", "市场买方负荷乙", n1, "1500", 320),
        ("npc_roll_b3", "市场买方丙", "npc_rload_3", "市场买方负荷丙", n2, "3000", 305),
    )

    orders: list[dict[str, Any]] = []
    for period in PERIODS:
        shift = _PERIOD_PRICE_SHIFT[period]
        for pid, pname, aid, aname, node, qty, base_price in sell_templates:
            orders.append(
                {
                    "participant_id": pid,
                    "participant_name": pname,
                    "asset_id": aid,
                    "asset_name": aname,
                    "node": node,
                    "period": period,
                    "side": "sell",
                    "quantity_mwh": qty,
                    "price_yuan_mwh": str(base_price + shift),
                }
            )
        for pid, pname, aid, aname, node, qty, base_price in buy_templates:
            orders.append(
                {
                    "participant_id": pid,
                    "participant_name": pname,
                    "asset_id": aid,
                    "asset_name": aname,
                    "node": node,
                    "period": period,
                    "side": "buy",
                    "quantity_mwh": qty,
                    "price_yuan_mwh": str(base_price + shift),
                }
            )
    return orders


def _build_monthly_2026_01(node_count: int = DEFAULT_NODES) -> dict[str, Any]:
    checked_n = _validate_node_count(node_count)
    node_ids = list(ALL_NODES[:checked_n])
    fuel_prices = {nid: _ALL_FUEL_PRICES[nid] for nid in node_ids}
    nodes_info = [
        {
            "node_id": nid,
            "fuel_price_yuan_per_ton": fuel_prices[nid],
        }
        for nid in node_ids
    ]

    contract_weights_96 = _build_contract_weights_96(TOTAL_TYPICAL_DAY_96)
    period_weights = _build_period_weights(contract_weights_96)
    period_definitions = [
        {
            "period": p,
            "key": p,
            "label": PERIOD_LABELS[p],
            "hours": list(PERIOD_HOURS[p]),
            "weight": period_weights[p],
        }
        for p in PERIODS
    ]

    node_loads_96, total_load_96 = _build_node_loads_96(checked_n, node_ids)
    line_limits = _build_line_limits(checked_n, node_ids)
    npc_da_gens, renewable_forecast_96 = _build_npc_day_ahead_generators(
        checked_n, node_ids, node_loads_96
    )

    wind_node = "B" if checked_n >= 2 else "A"
    user_a_96 = _build_scaled_curve_96(TOTAL_TYPICAL_DAY_96, "0.5")
    user_b_96 = _build_scaled_curve_96(TOTAL_TYPICAL_DAY_96, "0.3")
    user_c_96 = _build_scaled_curve_96(TOTAL_TYPICAL_DAY_96, "0.2")

    return {
        "scenario_id": "monthly_2026_01",
        "version": "2.0",
        "title": "电力交易月度综合训练 · 2026-01",
        "description": (
            "覆盖峰平谷月度集中竞价（3段）、月度滚动撮合、96点多节点日前现货出清与完整科目结算的本地教学仿真；"
            "所有数据均为确定性合成样例，不代表真实市场规则。"
        ),
        "month": "2026-01",
        "days": 31,
        "node_count": checked_n,
        "min_nodes": MIN_NODES,
        "max_nodes": MAX_NODES,
        "default_nodes": DEFAULT_NODES,
        "node_ids": node_ids,
        "nodes": nodes_info,
        "intervals": SLOT_COUNT,
        "slot_minutes": SLOT_MINUTES,
        "labels_96": list(SLOT_LABELS_96),
        "periods": list(PERIODS),
        "period_labels": dict(PERIOD_LABELS),
        "period_hours": {p: list(PERIOD_HOURS[p]) for p in PERIODS},
        "period_weights": period_weights,
        "period_definitions": period_definitions,
        "contract_weights_96": contract_weights_96,
        "max_segments_per_asset_period": 3,
        "max_central_bids": 27,
        "price_min": "0",
        "price_max": "1500",
        "shortage_price_yuan_mwh": "1500",
        "notice": SIM_NOTICE,
        "price_forecast_96": list(PRICE_FORECAST_96),
        "rt_price_96": list(RT_PRICE_96),
        "node_load_forecast_96": node_loads_96,
        "total_load_forecast_96": total_load_96,
        "node_renewable_forecast_96": renewable_forecast_96,
        "line_limits": line_limits,
        "fuel_prices_yuan_per_ton": fuel_prices,
        "roles": {
            "power": {
                "label": "发电企业",
                "tag": "市场供应方",
                "description": (
                    "负责电能生产与发售，管理机组二次煤耗、环保与空载成本，"
                    "制定峰平谷中长期与 96 点日前分段报价策略。"
                ),
                "summary": "2 台机组 · 总装机 400 MW · 月度可发电量 95,000 MWh",
                "monthly_quota_mwh": "95000",
                "assets": [
                    {
                        "asset_id": "coal_1",
                        "name": "燃煤_0501",
                        "type": "coal",
                        "type_label": "燃煤",
                        "node": "A",
                        "capacity_mw": "300",
                        "min_output_mw": "0",
                        "monthly_quota_mwh": "80000",
                        "fuel_node": "A",
                        "fuel_a": "0.06",
                        "fuel_b": "0.20",
                        "fuel_c": "0.04",
                        "co2_yuan_per_mwh": "30",
                        "pollution_yuan_per_mwh": "20",
                        "no_load_cost_yuan_per_hour": "2400",
                    },
                    {
                        "asset_id": "wind_1",
                        "name": "风电_3201",
                        "type": "wind",
                        "type_label": "风电",
                        "node": wind_node,
                        "capacity_mw": "100",
                        "min_output_mw": "0",
                        "monthly_quota_mwh": "15000",
                        "fuel_a": "0",
                        "fuel_b": "0",
                        "fuel_c": "0",
                        "co2_yuan_per_mwh": "0",
                        "pollution_yuan_per_mwh": "0",
                        "no_load_cost_yuan_per_hour": "0",
                        "forecast_mw_96": list(PLAYER_WIND_FORECAST_96),
                        "actual_mw_96": list(PLAYER_WIND_ACTUAL_96),
                    },
                ],
            },
            "seller": {
                "label": "售电企业",
                "tag": "市场中介方",
                "description": (
                    "负责批发侧峰平谷购电并零售给多节点工业用户，"
                    "管理客户级 96 点负荷申报、输配电费代收代付与偏差结算。"
                ),
                "summary": "3 家工业用户 · 月度用电需求 9,300 MWh · 典型日负荷 300 MWh",
                "monthly_quota_mwh": "9300",
                "retail_price_yuan_mwh": "420",
                "assets": [
                    {
                        "asset_id": "user_a",
                        "name": "工业用户A",
                        "type": "customer",
                        "type_label": "工业用户",
                        "node": node_ids[0 % checked_n],
                        "monthly_demand_mwh": "4650",
                        "delivery_price_yuan_mwh": "50",
                        "typical_load_96_mw": user_a_96,
                        "actual_load_96_mw": list(user_a_96),
                    },
                    {
                        "asset_id": "user_b",
                        "name": "工业用户B",
                        "type": "customer",
                        "type_label": "工业用户",
                        "node": node_ids[1 % checked_n],
                        "monthly_demand_mwh": "2790",
                        "delivery_price_yuan_mwh": "50",
                        "typical_load_96_mw": user_b_96,
                        "actual_load_96_mw": list(user_b_96),
                    },
                    {
                        "asset_id": "user_c",
                        "name": "工业用户C",
                        "type": "customer",
                        "type_label": "工业用户",
                        "node": node_ids[2 % checked_n],
                        "monthly_demand_mwh": "1860",
                        "delivery_price_yuan_mwh": "50",
                        "typical_load_96_mw": user_c_96,
                        "actual_load_96_mw": list(user_c_96),
                    },
                ],
            },
        },
        "npc_central_bids": _build_npc_central_bids(node_ids),
        "npc_rolling_orders": _build_npc_rolling_orders(node_ids),
        "npc_day_ahead_generators": npc_da_gens,
    }


_SCENARIO_BUILDERS = {
    "monthly_2026_01": _build_monthly_2026_01,
}


def list_scenarios() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for builder in _SCENARIO_BUILDERS.values():
        scenario = builder(DEFAULT_NODES)
        roles_meta = [
            {
                "role": role_key,
                "label": role_cfg["label"],
                "tag": role_cfg["tag"],
                "description": role_cfg["description"],
                "summary": role_cfg["summary"],
            }
            for role_key, role_cfg in scenario["roles"].items()
        ]
        items.append(
            {
                "scenario_id": scenario["scenario_id"],
                "version": scenario["version"],
                "title": scenario["title"],
                "description": scenario["description"],
                "month": scenario["month"],
                "days": scenario["days"],
                "min_nodes": MIN_NODES,
                "max_nodes": MAX_NODES,
                "default_nodes": DEFAULT_NODES,
                "notice": scenario["notice"],
                "roles": roles_meta,
            }
        )
    return copy.deepcopy(items)


def get_scenario(
    scenario_id: str,
    node_count: int = DEFAULT_NODES,
) -> dict[str, Any]:
    if not isinstance(scenario_id, str) or scenario_id not in _SCENARIO_BUILDERS:
        raise PowerNotFoundError("未知仿真场景", code="NOT_FOUND")
    checked_n = _validate_node_count(node_count)
    return copy.deepcopy(_SCENARIO_BUILDERS[scenario_id](checked_n))
