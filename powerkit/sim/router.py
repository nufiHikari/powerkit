"""power-sim FastAPI APIRouter，从主 web.py 解耦。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from powerkit.models import PowerInputError
from powerkit.sim_service import SimulationService


def build_sim_router(
    simulation: SimulationService,
    *,
    check_origin: Callable[[Request], None],
    params: Callable[..., dict[str, Any]],
    body: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/sim", tags=["sim"])

    @router.get("/scenarios")
    def sim_scenarios(request: Request):
        check_origin(request)
        params(request)
        return simulation.list_scenarios()

    @router.get("/sessions")
    async def sim_sessions(request: Request):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.list_sessions)

    @router.post("/sessions")
    async def sim_create_session(request: Request):
        payload = await body(request, "scenario_id", "role", "node_count")
        scenario_id, role = payload.get("scenario_id"), payload.get("role")
        if not isinstance(scenario_id, str) or not isinstance(role, str):
            raise PowerInputError("参数无效", code="INVALID_PARAMS")
        if "node_count" in payload:
            raw_nodes = payload["node_count"]
            if isinstance(raw_nodes, bool) or not isinstance(raw_nodes, int):
                raise PowerInputError("node_count 必须为整数", code="INVALID_PARAMS")
            node_count = raw_nodes
        else:
            node_count = 2
        result = await run_in_threadpool(simulation.create_session, scenario_id, role, node_count)
        return JSONResponse(result, status_code=201)

    @router.get("/sessions/{session_id}")
    async def sim_get_session(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.get_session, session_id)

    @router.get("/sessions/{session_id}/assets")
    async def sim_assets(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.assets, session_id)

    @router.get("/sessions/{session_id}/market")
    async def sim_market(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.market, session_id)

    @router.get("/sessions/{session_id}/central")
    async def sim_central(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.central, session_id)

    @router.post("/sessions/{session_id}/central/bids")
    async def sim_add_central_bid(request: Request, session_id: str):
        payload = await body(
            request,
            "asset_id",
            "period",
            "segment",
            "quantity_mwh",
            "price_yuan_mwh",
        )
        raw_seg = payload.get("segment")
        if isinstance(raw_seg, bool) or not isinstance(raw_seg, int):
            raise PowerInputError("segment 必须为 1–3 的整数", code="INVALID_PARAMS")
        return await run_in_threadpool(
            simulation.add_central_bid,
            session_id,
            payload.get("asset_id"),
            payload.get("period"),
            raw_seg,
            payload.get("quantity_mwh"),
            payload.get("price_yuan_mwh"),
        )

    @router.post("/sessions/{session_id}/central/bids/{bid_id}/cancel")
    async def sim_cancel_central_bid(request: Request, session_id: str, bid_id: str):
        await body(request)
        return await run_in_threadpool(simulation.cancel_central_bid, session_id, bid_id)

    @router.post("/sessions/{session_id}/central/clear")
    async def sim_clear_central(request: Request, session_id: str):
        await body(request)
        return await run_in_threadpool(simulation.clear_central, session_id)

    @router.get("/sessions/{session_id}/rolling")
    async def sim_rolling(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.rolling, session_id)

    @router.post("/sessions/{session_id}/rolling/orders")
    async def sim_add_rolling_order(request: Request, session_id: str):
        payload = await body(
            request,
            "asset_id",
            "period",
            "direction",
            "quantity_mwh",
            "price_yuan_mwh",
        )
        return await run_in_threadpool(
            simulation.add_rolling_order,
            session_id,
            payload.get("asset_id"),
            payload.get("period"),
            payload.get("direction"),
            payload.get("quantity_mwh"),
            payload.get("price_yuan_mwh"),
        )

    @router.post("/sessions/{session_id}/rolling/orders/{order_id}/cancel")
    async def sim_cancel_rolling_order(request: Request, session_id: str, order_id: str):
        await body(request)
        return await run_in_threadpool(simulation.cancel_rolling_order, session_id, order_id)

    @router.post("/sessions/{session_id}/rolling/tick")
    async def sim_tick_rolling(request: Request, session_id: str):
        await body(request)
        return await run_in_threadpool(simulation.tick_rolling, session_id)

    @router.post("/sessions/{session_id}/rolling/close")
    async def sim_close_rolling(request: Request, session_id: str):
        await body(request)
        return await run_in_threadpool(simulation.close_rolling, session_id)

    @router.get("/sessions/{session_id}/day-ahead")
    async def sim_day_ahead(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.day_ahead, session_id)

    @router.post("/sessions/{session_id}/day-ahead/submit")
    async def sim_submit_day_ahead(request: Request, session_id: str):
        payload = await body(request, "units", "customers")
        return await run_in_threadpool(simulation.submit_day_ahead, session_id, payload)

    @router.post("/sessions/{session_id}/day-ahead/clear")
    async def sim_clear_day_ahead(request: Request, session_id: str):
        await body(request)
        return await run_in_threadpool(simulation.clear_day_ahead, session_id)

    @router.get("/sessions/{session_id}/settlement")
    async def sim_settlement(request: Request, session_id: str):
        check_origin(request)
        params(request)
        return await run_in_threadpool(simulation.settlement, session_id)

    @router.post("/sessions/{session_id}/settlement/calculate")
    async def sim_calculate_settlement(request: Request, session_id: str):
        await body(request)
        return await run_in_threadpool(simulation.calculate_settlement, session_id)

    return router
