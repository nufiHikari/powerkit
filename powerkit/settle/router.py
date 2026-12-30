"""结算单对账与多户零售组合核算。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from powerkit.models import PowerInputError
from powerkit.service import PowerService
from powerkit.settle.service import PORTFOLIO_FIELDS, RECONCILE_FIELDS, calculate_portfolio, reconcile


def build_settle_router(service: PowerService, *, body: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/settle", tags=["settle"])

    @router.post("/reconcile")
    async def settle_reconcile(request: Request):
        payload = await body(request, *RECONCILE_FIELDS, decimal_text=True)
        return await run_in_threadpool(reconcile, service, payload)

    @router.post("/portfolio")
    async def settle_portfolio(request: Request):
        payload = await body(request, *PORTFOLIO_FIELDS, decimal_text=True)
        return await run_in_threadpool(calculate_portfolio, payload)

    @router.post("/{kind}/export")
    async def export(kind: str, request: Request):
        from powerkit.settle.exports import render_report

        if kind not in ("reconcile", "portfolio"):
            raise PowerInputError("未知结算报告类型", code="INVALID_PARAMS")
        fields = RECONCILE_FIELDS if kind == "reconcile" else PORTFOLIO_FIELDS
        payload = await body(request, *fields, "format", decimal_text=True)
        fmt = payload.pop("format", "xlsx")
        if fmt not in ("xlsx", "md"):
            raise PowerInputError("导出格式仅支持 xlsx 或 md", code="INVALID_PARAMS")

        def render():
            report = reconcile(service, payload) if kind == "reconcile" else calculate_portfolio(payload)
            return render_report(kind, report, fmt)

        data = await run_in_threadpool(render)
        mime = (
            "text/markdown"
            if fmt == "md"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        return Response(
            data,
            media_type=mime,
            headers={
                "Content-Disposition": f'attachment; filename="{kind}.{fmt}"',
                "Cache-Control": "no-store",
            },
        )

    return router
