"""电力交易教学仿真 v2 服务层：多节点场次生命周期、阶段推进、实时行情推进与内置演示。"""

from __future__ import annotations

import copy
from typing import Any
import uuid

from powerkit.engine import simulation as sim
from powerkit.models import PowerInputError, PowerNotFoundError
from powerkit.settings import Settings
from powerkit.sim_scenarios import (
    DEFAULT_NODES,
    DEFAULT_SCENARIO_ID,
    PERIODS,
    get_scenario,
    list_scenarios,
)
from powerkit.storage import PowerStorage, utc_now_iso

_POWER_DEMO_DAY_AHEAD: dict[str, Any] = {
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

_DEMO_PERIOD_SHIFTS: dict[str, int] = {
    "peak": 60,
    "flat": 0,
    "valley": -70,
}


def _attach_session_id(session_id: str, view: dict[str, Any]) -> dict[str, Any]:
    if "session_id" in view:
        return dict(view)
    return {"session_id": session_id, **view}


def _state_node_count(state: dict[str, Any]) -> int:
    raw = state.get("node_count", DEFAULT_NODES)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return DEFAULT_NODES
    return raw


class SimulationService:
    def __init__(
        self,
        storage: PowerStorage | None = None,
        settings: Settings | None = None,
    ) -> None:
        if storage is not None:
            self.storage = storage
            self.settings = settings
        else:
            resolved = settings or Settings.from_env()
            self.settings = resolved
            self.storage = PowerStorage(resolved.home)

    def _load(
        self, session_id: str
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        if not isinstance(session_id, str) or not session_id:
            raise PowerNotFoundError("仿真场次不存在", code="NOT_FOUND")
        row = self.storage.get_sim_session(session_id)
        if row is None:
            raise PowerNotFoundError("仿真场次不存在", code="NOT_FOUND")
        state = row["state"]
        node_count = _state_node_count(state)
        scenario = get_scenario(row["scenario_id"], node_count=node_count)
        return scenario, row, state

    def _save(
        self,
        session_id: str,
        state: dict[str, Any],
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        ts = updated_at or utc_now_iso()
        state["updated_at"] = ts
        status = sim.session_status(state)
        state["status"] = status
        if not self.storage.update_sim_session(session_id, status, state, ts):
            raise PowerNotFoundError("仿真场次不存在", code="NOT_FOUND")
        return state

    def list_scenarios(self) -> dict[str, Any]:
        items = list_scenarios()
        return {"items": items, "total": len(items)}

    def create_session(
        self,
        scenario_id: str,
        role: str,
        node_count: int = DEFAULT_NODES,
    ) -> dict[str, Any]:
        if not isinstance(scenario_id, str):
            raise PowerInputError("参数无效", code="INVALID_PARAMS")
        if isinstance(node_count, bool) or not isinstance(node_count, int):
            raise PowerInputError("节点数必须是 1–5 之间的整数", code="INVALID_PARAMS")
        scenario = get_scenario(scenario_id, node_count=node_count)
        if (
            not isinstance(role, str)
            or role not in sim.ROLES
            or role not in scenario.get("roles", {})
        ):
            raise PowerInputError("角色无效", code="INVALID_PARAMS")
        session_id = f"sim_{uuid.uuid4().hex}"
        created_at = utc_now_iso()
        state = sim.new_state(scenario, role, session_id, created_at)
        self.storage.create_sim_session(
            session_id,
            scenario["scenario_id"],
            role,
            sim.session_status(state),
            state,
            created_at,
            created_at,
        )
        return self.get_session(session_id)

    def list_sessions(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for row in self.storage.list_sim_sessions():
            state = row["state"]
            node_count = _state_node_count(state)
            scenario = get_scenario(row["scenario_id"], node_count=node_count)
            role_cfg = scenario["roles"][row["role"]]
            items.append(
                {
                    "session_id": row["session_id"],
                    "scenario_id": row["scenario_id"],
                    "scenario_version": state.get(
                        "scenario_version", scenario["version"]
                    ),
                    "scenario_title": scenario["title"],
                    "month": scenario["month"],
                    "days": scenario["days"],
                    "node_count": node_count,
                    "node_ids": list(scenario["node_ids"]),
                    "role": row["role"],
                    "role_label": role_cfg["label"],
                    "role_tag": role_cfg["tag"],
                    "attempt_no": row["attempt_no"],
                    "status": row["status"],
                    "readonly": row["status"] == "completed",
                    "current_stage": sim.current_stage(state),
                    "stages": sim.stage_summary(scenario, state),
                    "contract": sim.contract_totals(scenario, state),
                    "settlement_ready": state["stages"]["day_ahead"] == "done",
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            )
        return {"items": items, "total": len(items)}

    def get_session(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        node_count = _state_node_count(state)
        role_cfg = scenario["roles"][row["role"]]
        return {
            "session_id": row["session_id"],
            "scenario_id": row["scenario_id"],
            "scenario_version": state.get("scenario_version", scenario["version"]),
            "scenario_title": scenario["title"],
            "scenario_description": scenario["description"],
            "month": scenario["month"],
            "days": scenario["days"],
            "node_count": node_count,
            "node_ids": list(scenario["node_ids"]),
            "attempt_no": row["attempt_no"],
            "role": row["role"],
            "role_label": role_cfg["label"],
            "role_tag": role_cfg["tag"],
            "status": row["status"],
            "readonly": row["status"] == "completed",
            "current_stage": sim.current_stage(state),
            "stages": sim.stage_summary(scenario, state),
            "contract": sim.contract_totals(scenario, state),
            "settlement_ready": state["stages"]["day_ahead"] == "done",
            "notice": scenario["notice"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def assets(self, session_id: str) -> dict[str, Any]:
        scenario, row, _state = self._load(session_id)
        return _attach_session_id(
            row["session_id"], sim.assets_view(scenario, row["role"])
        )

    def market(self, session_id: str) -> dict[str, Any]:
        scenario, row, _state = self._load(session_id)
        return _attach_session_id(row["session_id"], sim.market_view(scenario))

    def central(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        return _attach_session_id(row["session_id"], sim.central_view(scenario, state))

    def rolling(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        return _attach_session_id(row["session_id"], sim.rolling_view(scenario, state))

    def day_ahead(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        return _attach_session_id(
            row["session_id"], sim.day_ahead_view(scenario, state)
        )

    def settlement(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        return _attach_session_id(
            row["session_id"], sim.settlement_view(scenario, state)
        )

    def calculate_settlement(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.calculate_settlement(scenario, state)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def add_central_bid(
        self,
        session_id: str,
        asset_id: str,
        period: str,
        segment: int,
        quantity_mwh: object,
        price_yuan_mwh: object,
    ) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.add_central_bid(
            scenario,
            state,
            asset_id,
            period,
            segment,
            quantity_mwh,
            price_yuan_mwh,
        )
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def cancel_central_bid(self, session_id: str, bid_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.cancel_central_bid(scenario, state, bid_id)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def clear_central(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.clear_central(scenario, state)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def add_rolling_order(
        self,
        session_id: str,
        asset_id: str,
        period: str,
        direction: str,
        quantity_mwh: object,
        price_yuan_mwh: object,
    ) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.add_rolling_order(
            scenario,
            state,
            asset_id,
            period,
            direction,
            quantity_mwh,
            price_yuan_mwh,
        )
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def cancel_rolling_order(self, session_id: str, order_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.cancel_rolling_order(scenario, state, order_id)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def tick_rolling(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.tick_rolling(scenario, state)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def close_rolling(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.close_rolling(scenario, state)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def submit_day_ahead(
        self,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        if not isinstance(payload, dict):
            raise PowerInputError("日前申报数据必须是对象", code="INVALID_PARAMS")
        view = sim.submit_day_ahead(scenario, state, payload)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def clear_day_ahead(self, session_id: str) -> dict[str, Any]:
        scenario, row, state = self._load(session_id)
        view = sim.clear_day_ahead(scenario, state)
        self._save(row["session_id"], state)
        return _attach_session_id(row["session_id"], view)

    def run_demo(
        self,
        role: str = "power",
        node_count: int = DEFAULT_NODES,
    ) -> dict[str, Any]:
        if not isinstance(role, str) or role not in sim.ROLES:
            raise PowerInputError("角色无效", code="INVALID_PARAMS")
        if isinstance(node_count, bool) or not isinstance(node_count, int):
            raise PowerInputError("节点数必须是 1–5 之间的整数", code="INVALID_PARAMS")

        created = self.create_session(
            DEFAULT_SCENARIO_ID,
            role,
            node_count=node_count,
        )
        session_id = created["session_id"]
        scenario = get_scenario(DEFAULT_SCENARIO_ID, node_count=node_count)

        if role == "power":
            for aid, base_q in (("coal_1", 2000), ("wind_1", 400)):
                for period in PERIODS:
                    shift = _DEMO_PERIOD_SHIFTS[period]
                    for seg, base_p in enumerate((250, 290, 330), start=1):
                        self.add_central_bid(
                            session_id,
                            aid,
                            period,
                            seg,
                            str(base_q),
                            str(base_p + shift),
                        )
            self.clear_central(session_id)

            self.add_rolling_order(
                session_id, "coal_1", "peak", "sell", "1500", "375"
            )
            self.add_rolling_order(
                session_id, "coal_1", "flat", "sell", "1500", "315"
            )
            self.add_rolling_order(
                session_id, "wind_1", "valley", "sell", "800", "245"
            )
            for _ in range(3):
                self.tick_rolling(session_id)
            self.close_rolling(session_id)

            self.submit_day_ahead(session_id, copy.deepcopy(_POWER_DEMO_DAY_AHEAD))
            self.clear_day_ahead(session_id)
        else:
            for aid, base_q in (("user_a", 200), ("user_b", 120), ("user_c", 80)):
                for period in PERIODS:
                    shift = _DEMO_PERIOD_SHIFTS[period]
                    for seg, base_p in enumerate((360, 335, 310), start=1):
                        self.add_central_bid(
                            session_id,
                            aid,
                            period,
                            seg,
                            str(base_q),
                            str(base_p + shift),
                        )
            self.clear_central(session_id)

            self.add_rolling_order(
                session_id, "user_a", "peak", "buy", "300", "395"
            )
            self.add_rolling_order(
                session_id, "user_b", "flat", "buy", "200", "335"
            )
            self.add_rolling_order(
                session_id, "user_c", "valley", "buy", "150", "265"
            )
            for _ in range(3):
                self.tick_rolling(session_id)
            self.close_rolling(session_id)

            seller_da = {
                "customers": [
                    {
                        "asset_id": cust["asset_id"],
                        "load_96_mw": list(cust["typical_load_96_mw"]),
                    }
                    for cust in scenario["roles"]["seller"]["assets"]
                ]
            }
            self.submit_day_ahead(session_id, seller_da)
            self.clear_day_ahead(session_id)

        settlement_view = self.calculate_settlement(session_id)
        return {
            "session_id": session_id,
            "role": role,
            "node_count": created["node_count"],
            "session": self.get_session(session_id),
            "central": self.central(session_id),
            "rolling": self.rolling(session_id),
            "day_ahead": self.day_ahead(session_id),
            "settlement": settlement_view,
        }
