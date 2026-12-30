"""储能测算与电价滚动回测接口。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from powerkit.models import PowerInputError
from powerkit.quant.fields import BACKTEST_FIELDS, STORAGE_FIELDS, STORE_STORAGE_FIELDS
from powerkit.quant.service import price_backtest, storage_analysis
from powerkit.settings import Settings


def build_quant_router(app_settings: Settings, *, body: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/quant", tags=["quant"])

    @router.post("/storage/analyze")
    async def quant_storage_analyze(request: Request):
        payload = await body(request, *STORAGE_FIELDS, *STORE_STORAGE_FIELDS, decimal_text=True)
        return await run_in_threadpool(storage_analysis, app_settings, payload)

    @router.post("/price/backtest")
    async def quant_price_backtest(request: Request):
        payload = await body(request, *BACKTEST_FIELDS, decimal_text=True)
        return await run_in_threadpool(price_backtest, app_settings, payload)

    async def export(request, fields, calculate, render, name):
        payload = await body(request, *fields, "format", "data_version", decimal_text=True)
        if payload.pop("format", "xlsx") != "xlsx":
            raise PowerInputError("研究报告仅支持 xlsx 格式", code="INVALID_PARAMS")
        version = payload.pop("data_version", None)

        def create():
            report = calculate(app_settings, payload)
            if version is not None and version != report.get("source", {}).get("data_version"):
                raise PowerInputError("本机行情库已发生变化，请重新分析后导出", code="SOURCE_CHANGED")
            return render(report)

        data = await run_in_threadpool(create)
        return Response(
            data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{name}.xlsx"',
                "Cache-Control": "no-store",
            },
        )

    @router.post("/storage/analyze/export")
    async def export_storage(request: Request):
        from powerkit.quant.exports import storage_xlsx

        return await export(
            request, (*STORAGE_FIELDS, *STORE_STORAGE_FIELDS), storage_analysis, storage_xlsx, "storage"
        )

    @router.post("/price/backtest/export")
    async def export_backtest(request: Request):
        from powerkit.quant.exports import backtest_xlsx

        return await export(request, BACKTEST_FIELDS, price_backtest, backtest_xlsx, "backtest")

    return router
