"""PowerDesk FastAPI 应用。旧 tvdot 服务与路由不挂入本应用。"""

from __future__ import annotations

import json
from urllib.parse import urlsplit
from importlib import resources

from fastapi import FastAPI, HTTPException
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool

from powerkit.models import PowerError, PowerInputError, PowerLimitError, PowerNotFoundError
from powerkit.engine import clearing, rules, storage_dispatch
from powerkit.service import PowerService
from powerkit.settings import MAX_CSV_BYTES, MAX_JSON_BYTES
from powerkit.sim_service import SimulationService

from powerkit import PRODUCT_NAME, __version__
from powerkit.models import SCHEMA_VERSION
from powerkit.settings import Settings

_STATIC_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "learn.js": "text/javascript; charset=utf-8",
    "clean.js": "text/javascript; charset=utf-8",
    "policy.js": "text/javascript; charset=utf-8",
    "news.js": "text/javascript; charset=utf-8",
    "sim.js": "text/javascript; charset=utf-8",
    "api.js": "text/javascript; charset=utf-8",
    "charts.js": "text/javascript; charset=utf-8",
    "table.js": "text/javascript; charset=utf-8",
}


def _static_bytes(name: str) -> bytes:
    try:
        return resources.files("powerkit").joinpath("web_ui", name).read_bytes()
    except (FileNotFoundError, ModuleNotFoundError, OSError) as exc:
        raise PowerNotFoundError("资源不存在", code="NOT_FOUND") from exc


class ForbiddenOrigin(PowerError):
    status_code = 403
    code = "FORBIDDEN_ORIGIN"


def _authority(value: str, scheme: str):
    parsed = urlsplit(value)
    if (parsed.scheme != scheme or not parsed.hostname or parsed.username is not None
            or parsed.path or parsed.query or parsed.fragment or parsed.netloc.endswith(":")):
        raise ValueError
    default = 443 if scheme == "https" else 80
    return parsed.hostname, parsed.port if parsed.port is not None else default


def _check_origin(request: Request):
    headers = request.headers
    if any(v.lower() == "cross-site" for v in headers.getlist("sec-fetch-site")):
        raise ForbiddenOrigin("禁止跨站请求")
    origins = headers.getlist("origin")
    if not origins:
        return
    try:
        origin, = origins
        host, = headers.getlist("host")
        scheme = urlsplit(origin).scheme
        if scheme in ("http", "https") and _authority(origin, scheme) == _authority(
            f"{request.url.scheme}://{host}", request.url.scheme
        ):
            return
    except ValueError:
        pass
    raise ForbiddenOrigin("来源不匹配")


def _params(request: Request, *allowed: str) -> dict:
    values = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed or key in values:
            raise PowerInputError("未知或重复参数", code="INVALID_PARAMS")
        if key in ("offset", "limit", "slot"):
            try:
                if not value.isascii() or not value.isdigit():
                    raise ValueError
                value = int(value)
            except ValueError as exc:
                raise PowerInputError(f"{key} 必须为整数", code="INVALID_PARAMS") from exc
        values[key] = value
    return values


async def _body(request: Request, *allowed: str, decimal_text=False) -> dict:
    _check_origin(request)
    _params(request)
    for length in request.headers.getlist("content-length"):
        if not length.isascii() or not length.isdigit():
            raise PowerInputError("Content-Length 无效", code="INVALID_PARAMS")
        digits = length.lstrip("0") or "0"
        if len(digits) > len(str(MAX_JSON_BYTES)) or int(digits) > MAX_JSON_BYTES:
            raise PowerLimitError("请求体过大")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_JSON_BYTES:
            raise PowerLimitError("请求体过大")
        data.extend(chunk)
    if not data and not allowed:
        return {}
    try:
        obj = json.loads(data.decode("utf-8"), parse_float=str if decimal_text else float)
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise PowerInputError("无效 JSON", code="INVALID_JSON") from exc
    if not isinstance(obj, dict) or obj.keys() - set(allowed):
        raise PowerInputError("请求字段无效", code="INVALID_PARAMS")
    return obj


async def _write(method, *args):
    result = await run_in_threadpool(method, *args)
    return JSONResponse(result, status_code=200 if result["reused"] else 201)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_env()
    app = FastAPI(
        title=PRODUCT_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = app_settings

    service = PowerService(app_settings)
    simulation = SimulationService(service.storage)

    @app.exception_handler(PowerError)
    async def domain_error(request, exc):
        return JSONResponse(exc.to_dict(), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(PowerInputError("请求无效", code="INVALID_PARAMS").to_dict(), 422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(PowerError(str(exc.detail), code=code).to_dict(),
                            exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        return JSONResponse(PowerError("内部错误", code="INTERNAL_ERROR").to_dict(), 500)

    @app.get("/api/v1/clean/presets")
    def clean_presets(request: Request):
        from powerkit.cleaner.service import perform
        _params(request)
        return perform("presets", {}, service)

    @app.post("/api/v1/clean/{action}")
    async def clean_table(action: str, request: Request):
        from powerkit.cleaner.service import perform
        if action not in ("inspect", "preview", "export", "import"):
            raise HTTPException(404)
        body = await _body(request, "source", "recipe", "meta", "format")
        result = await run_in_threadpool(perform, action, body, service)
        if action == "export":
            fmt = body.get("format", "csv")
            return Response(result, media_type="application/octet-stream",
                            headers={"Content-Disposition": f'attachment; filename="clean.{fmt}"'})
        return result

    @app.post("/api/v1/lab/clearing")
    async def lab_clearing(request: Request):
        body = await _body(request, *clearing.FIELDS, decimal_text=True)
        return clearing.solve_market(body)

    @app.post("/api/v1/lab/storage")
    async def lab_storage(request: Request):
        body = await _body(request, *storage_dispatch.FIELDS, decimal_text=True)
        return await run_in_threadpool(storage_dispatch.simulate_storage, body)

    def _news_bool(value: object, field: str, default: bool = False) -> bool:
        if value is None:
            return default
        if not isinstance(value, bool):
            raise PowerInputError(f"{field} 必须为布尔值", code="INVALID_PARAMS")
        return value

    @app.get("/api/v1/policies/sources")
    def policy_sources(request: Request):
        from powerkit.policy.provincial import catalog_summary

        _params(request)
        return catalog_summary(app_settings.home.resolve())

    @app.get("/api/v1/policies")
    def policies(request: Request):
        from powerkit.policy.library import search

        params = _params(
            request, "q", "province", "start", "end", "kind", "exchange", "offset", "limit", "history"
        )
        params["history"] = params.get("history") == "1"
        try:
            return search(app_settings.home.resolve(), **params)
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

    @app.get("/api/v1/policies/{key}")
    def policy_detail(key: str, request: Request):
        from powerkit.policy.library import detail, compare

        other = _params(request, "compare").get("compare")
        try:
            if other:
                return compare(app_settings.home.resolve(), key, other)
            return detail(app_settings.home.resolve(), key)
        except LookupError as exc:
            raise PowerNotFoundError(str(exc), code="NOT_FOUND") from exc
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

    @app.post("/api/v1/policies/collect")
    async def policy_collect(request: Request):
        from powerkit.policy.collect import collect

        body = await _body(request, "page", "source")
        page = body.get("page", 1)
        if type(page) is not int or not 1 <= page <= 20:
            raise PowerInputError("页码范围为 1 至 20", code="INVALID_PARAMS")
        source = body.get("source", "all")
        if not isinstance(source, str) or not source.strip():
            raise PowerInputError("source 必须为非空字符串", code="INVALID_PARAMS")
        try:
            return await run_in_threadpool(
                collect, app_settings.home.resolve(), 1, page, source.strip()
            )
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

    @app.post("/api/v1/policies/import")
    async def policy_import(request: Request):
        import base64
        import binascii
        from powerkit.policy.collect import import_exchange_file

        body = await _body(
            request,
            "exchange_id",
            "filename",
            "data",
            "title",
            "published",
            "province",
            "number",
            "url",
        )
        exchange_id = body.get("exchange_id")
        filename = body.get("filename")
        raw_data = body.get("data")
        if (
            not isinstance(exchange_id, str)
            or not exchange_id.strip()
            or not isinstance(filename, str)
            or not filename.strip()
            or not isinstance(raw_data, str)
            or not raw_data.strip()
        ):
            raise PowerInputError("exchange_id、filename 与 data 均为必填非空字符串", code="INVALID_PARAMS")
        opts: dict[str, str] = {}
        for field in ("title", "published", "province", "number", "url"):
            val = body.get(field)
            if val is not None and not isinstance(val, str):
                raise PowerInputError(f"{field} 必须为字符串", code="INVALID_PARAMS")
            opts[field] = val or ""
        try:
            decoded = base64.b64decode(raw_data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise PowerInputError("data 必须为合法 Base64 字符串", code="INVALID_PARAMS") from exc
        if len(decoded) > 8 * 1024 * 1024:
            raise PowerLimitError("文件超过 8 MiB")
        try:
            result = await run_in_threadpool(
                import_exchange_file,
                app_settings.home.resolve(),
                exchange_id=exchange_id.strip(),
                filename=filename.strip(),
                data=decoded,
                **opts,
            )
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc
        return JSONResponse(result, status_code=201 if result["imported"] > 0 else 200)

    @app.get("/api/v1/news/presets")
    def news_presets(request: Request):
        from powerkit.datasource.adapters.news_crawler import list_news_presets
        from powerkit.datasource.profiles import PROVINCE_PROFILES

        _params(request)
        items = list_news_presets()
        provinces = [
            {"code": "ALL", "name": "全部省份"},
            {"code": "NATIONAL", "name": "全国/跨省"},
            *[{"code": p.code, "name": p.name} for p in PROVINCE_PROFILES.values()],
        ]
        return {"items": items, "total": len(items), "provinces": provinces}

    @app.get("/api/v1/news")
    async def news_list(request: Request):
        import pandas as pd
        from powerkit.datasource.base import validate_date_range
        from powerkit.datasource.profiles import normalize_news_scope
        from powerkit.datasource.store import NEWS_CATEGORIES, MarketDataStore

        params = _params(
            request,
            "province",
            "include_national",
            "start",
            "end",
            "category",
            "keyword",
            "source_id",
            "limit",
        )
        limit = params.get("limit", 50)
        if not 1 <= limit <= 500:
            raise PowerInputError("limit 必须为 1–500 的整数", code="INVALID_PARAMS")

        raw_inc = str(params.get("include_national", "")).strip().lower()
        if raw_inc in ("", "0", "false"):
            include_national = False
        elif raw_inc in ("1", "true"):
            include_national = True
        else:
            raise PowerInputError("include_national 必须为布尔值", code="INVALID_PARAMS")

        raw_prov = params.get("province")
        province = None
        if raw_prov is not None and raw_prov.strip():
            try:
                province = normalize_news_scope(raw_prov)
            except ValueError as exc:
                raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

        raw_cat = params.get("category")
        category = None
        if raw_cat is not None and raw_cat.strip():
            cat_norm = raw_cat.strip().lower()
            if cat_norm not in NEWS_CATEGORIES:
                raise PowerInputError(
                    f"非法资讯类别：{raw_cat!r}；可选：{NEWS_CATEGORIES}",
                    code="INVALID_PARAMS",
                )
            category = cat_norm

        raw_start = params.get("start")
        raw_end = params.get("end")
        start_date = raw_start.strip() if raw_start and raw_start.strip() else None
        end_date = raw_end.strip() if raw_end and raw_end.strip() else None
        if start_date is not None or end_date is not None:
            try:
                validate_date_range(start_date or "2000-01-01", end_date or "2099-12-31")
            except ValueError as exc:
                raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

        keyword = params.get("keyword")
        keyword = keyword.strip() if keyword and keyword.strip() else None
        source_id = params.get("source_id")
        source_id = source_id.strip() if source_id and source_id.strip() else None

        db_path = app_settings.home / "market_data.sqlite3"
        if not db_path.exists():
            return {"items": [], "total": 0}

        def _query():
            store = MarketDataStore(db_path=db_path)
            df = store.query_news(
                province=province,
                start_date=start_date,
                end_date=end_date,
                category=category,
                keyword=keyword,
                source_id=source_id,
                include_national=include_national,
                limit=limit,
            )
            items = [
                {k: (None if pd.isna(v) else v) for k, v in rec.items()}
                for rec in df.to_dict(orient="records")
            ]
            return {"items": items, "total": len(items)}

        return await run_in_threadpool(_query)

    @app.get("/api/v1/news/{news_id}/card.png")
    def news_card(news_id: str, request: Request):
        from contextlib import closing
        from powerkit.datasource.news_brief import render_card
        from powerkit.datasource.store import MarketDataStore

        _params(request)
        path = app_settings.home / "market_data.sqlite3"
        if not path.exists():
            raise PowerNotFoundError("资讯不存在", code="NOT_FOUND")
        with closing(MarketDataStore(path).connect()) as db:
            row = db.execute("SELECT * FROM market_news WHERE news_id = ?", (news_id,)).fetchone()
        if row is None:
            raise PowerNotFoundError("资讯不存在", code="NOT_FOUND")
        try:
            content = render_card(dict(row))
        except (ImportError, OSError):
            raise HTTPException(503, "图卡需要 Pillow 和中文字体") from None
        return Response(content, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/news/ledger")
    async def news_ledger(request: Request):
        from powerkit.datasource.store import MarketDataStore

        params = _params(request, "limit")
        limit = params.get("limit", 20)
        if not 1 <= limit <= 200:
            raise PowerInputError("limit 必须为 1–200 的整数", code="INVALID_PARAMS")
        db_path = app_settings.home / "market_data.sqlite3"
        if not db_path.exists():
            return {"items": [], "total": 0}

        def _load_ledger():
            items = MarketDataStore(db_path=db_path).list_tasks(
                adapter_name="PowerNewsCrawlerAdapter",
                limit=limit,
            )
            return {"items": items, "total": len(items)}

        return await run_in_threadpool(_load_ledger)

    @app.post("/api/v1/news/crawl")
    async def news_crawl(request: Request):
        import pandas as pd
        from powerkit.datasource.adapters.news_crawler import (
            NEWS_SOURCE_PRESETS,
            PowerNewsCrawlerAdapter,
            sync_news_to_notices,
        )
        from powerkit.datasource.base import validate_date_range
        from powerkit.datasource.profiles import normalize_news_scope
        from powerkit.datasource.store import NEWS_CATEGORIES, MarketDataStore

        body = await _body(
            request,
            "preset",
            "sample",
            "province",
            "include_national",
            "start",
            "end",
            "category",
            "keyword",
            "fetch_detail",
            "max_detail",
            "sync_notices",
        )
        sample = _news_bool(body.get("sample"), "sample", False)
        raw_preset = body.get("preset")
        if raw_preset is not None and not isinstance(raw_preset, str):
            raise PowerInputError("preset 必须为字符串", code="INVALID_PARAMS")
        preset_text = raw_preset.strip() if raw_preset is not None else ""
        if sample == bool(preset_text):
            raise PowerInputError("必须且只能指定 sample=true 或 preset 之一", code="INVALID_PARAMS")

        include_national = _news_bool(body.get("include_national"), "include_national", False)
        fetch_detail = _news_bool(body.get("fetch_detail"), "fetch_detail", False)
        sync_notices = _news_bool(body.get("sync_notices"), "sync_notices", False)

        raw_max_detail = body.get("max_detail", 5)
        if isinstance(raw_max_detail, bool) or not isinstance(raw_max_detail, int) or not 0 <= raw_max_detail <= 20:
            raise PowerInputError("max_detail 必须为 0–20 的整数", code="INVALID_PARAMS")
        max_detail = raw_max_detail

        raw_prov = body.get("province", "ALL")
        if not isinstance(raw_prov, str):
            raise PowerInputError("province 必须为字符串", code="INVALID_PARAMS")
        try:
            scope = normalize_news_scope(raw_prov)
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc

        raw_start = body.get("start")
        raw_end = body.get("end")
        if raw_start is not None and not isinstance(raw_start, str):
            raise PowerInputError("start 必须为 YYYY-MM-DD 字符串", code="INVALID_PARAMS")
        if raw_end is not None and not isinstance(raw_end, str):
            raise PowerInputError("end 必须为 YYYY-MM-DD 字符串", code="INVALID_PARAMS")
        try:
            start_dt, end_dt = validate_date_range(
                (raw_start or "").strip() or "2000-01-01",
                (raw_end or "").strip() or "2099-12-31",
            )
        except ValueError as exc:
            raise PowerInputError(str(exc), code="INVALID_PARAMS") from exc
        start_str, end_str = start_dt.isoformat(), end_dt.isoformat()

        raw_cat = body.get("category")
        category = None
        if raw_cat is not None:
            if not isinstance(raw_cat, str):
                raise PowerInputError("category 必须为字符串", code="INVALID_PARAMS")
            if raw_cat.strip():
                cat_norm = raw_cat.strip().lower()
                if cat_norm not in NEWS_CATEGORIES:
                    raise PowerInputError(
                        f"非法资讯类别：{raw_cat!r}；可选：{NEWS_CATEGORIES}",
                        code="INVALID_PARAMS",
                    )
                category = cat_norm

        raw_kw = body.get("keyword")
        keywords: list[str] = []
        if raw_kw is not None:
            if isinstance(raw_kw, str):
                if raw_kw.strip():
                    keywords = [raw_kw.strip()]
            elif isinstance(raw_kw, list) and all(isinstance(k, str) for k in raw_kw):
                keywords = [k.strip() for k in raw_kw if k.strip()]
            else:
                raise PowerInputError("keyword 必须为字符串或字符串数组", code="INVALID_PARAMS")

        preset_ids: list[str] = []
        if not sample:
            if preset_text.lower() == "all":
                preset_ids = list(NEWS_SOURCE_PRESETS.keys())
            else:
                preset_ids = [p.strip() for p in preset_text.split(",") if p.strip()]
            if not preset_ids:
                raise PowerInputError("preset 不能为空", code="INVALID_PARAMS")
            unknown = [p for p in preset_ids if p not in NEWS_SOURCE_PRESETS]
            if unknown:
                known = ", ".join(sorted(NEWS_SOURCE_PRESETS))
                raise PowerInputError(
                    f"未知资讯预设 {unknown}；可选：{known} 或 all",
                    code="INVALID_PARAMS",
                )

        def _execute():
            store = MarketDataStore(db_path=app_settings.home / "market_data.sqlite3")
            if sample:
                sample_html = (
                    resources.files("powerkit")
                    .joinpath("samples", "datasource", "power_news_sample.html")
                    .read_text(encoding="utf-8")
                )
                adapter = PowerNewsCrawlerAdapter(
                    store=store,
                    source_id="offline_sample",
                    province_filter=scope,
                    include_national=include_national,
                    category_filter=category,
                    keywords=keywords,
                    fetch_detail=False,
                    max_detail_items=0,
                )
                result = adapter.run_pipeline(scope, start_str, end_str, raw_text=sample_html)
                collected = adapter.last_df if adapter.last_df is not None else pd.DataFrame()
            else:
                results: list[dict[str, object]] = []
                frames: list[pd.DataFrame] = []
                for pid in preset_ids:
                    adapter = PowerNewsCrawlerAdapter(
                        store=store,
                        preset=pid,
                        province_filter=scope,
                        include_national=include_national,
                        category_filter=category,
                        keywords=keywords,
                        fetch_detail=fetch_detail,
                        max_detail_items=max_detail,
                    )
                    res = adapter.run_pipeline(scope, start_str, end_str)
                    results.append(res)
                    if adapter.last_df is not None and not adapter.last_df.empty:
                        frames.append(adapter.last_df)
                if len(results) == 1:
                    result = results[0]
                else:
                    statuses = [str(r["status"]) for r in results]
                    if all(s == "FAILED" for s in statuses):
                        overall = "FAILED"
                    elif any(s in ("FAILED", "PARTIAL") for s in statuses):
                        overall = "PARTIAL"
                    else:
                        overall = "SUCCESS"
                    result = {
                        "status": overall,
                        "total_sources": len(results),
                        "total_records": sum(int(r["record_count"]) for r in results),
                        "results": results,
                    }
                collected = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

            if sync_notices:
                result["synced_notices"] = sync_news_to_notices(collected, service.storage)
            return result

        return await run_in_threadpool(_execute)

    @app.get("/api/v1/samples")
    def samples(request: Request):
        _params(request)
        items = service.list_samples()
        return {"items": items, "total": len(items)}

    @app.post("/api/v1/samples/{name}/import")
    async def import_sample(request: Request, name: str):
        await _body(request)
        return await _write(service.import_sample, name)

    @app.post("/api/v1/datasets")
    async def upload(request: Request):
        body = await _body(request, "meta", "csv_text")
        meta, csv = body.get("meta"), body.get("csv_text")
        if not isinstance(meta, dict) or not isinstance(csv, str):
            raise PowerInputError("需要 meta 对象和 csv_text 字符串", code="INVALID_PARAMS")
        if len(csv.encode("utf-8")) > MAX_CSV_BYTES:
            raise PowerLimitError("CSV 过大")
        return await _write(service.import_dataset, meta, csv)

    @app.get("/api/v1/datasets")
    def datasets(request: Request):
        return service.list_datasets(**_params(
            request, "market", "delivery_date", "portfolio_id", "kind", "status", "offset", "limit"
        ))

    @app.get("/api/v1/datasets/{dataset_id}")
    def dataset(request: Request, dataset_id: str):
        _params(request)
        return service.get_dataset(dataset_id)

    @app.get("/api/v1/datasets/{dataset_id}/issues")
    def issues(request: Request, dataset_id: str):
        return service.list_issues(dataset_id, **_params(request, "code", "offset", "limit"))

    @app.get("/api/v1/datasets/{dataset_id}/rows")
    def rows(request: Request, dataset_id: str):
        return service.list_rows(dataset_id, **_params(request, "series_id", "slot", "offset", "limit"))

    @app.post("/api/v1/datasets/{dataset_id}/runs")
    async def run(request: Request, dataset_id: str):
        body = await _body(request, "operation", "params")
        operation, params = body.get("operation"), body.get("params")
        if not isinstance(operation, str) or (params is not None and not isinstance(params, dict)):
            raise PowerInputError("运行参数无效", code="INVALID_PARAMS")
        return await _write(service.run, dataset_id, operation, params or {})

    forecast_fields = ("market", "portfolio_id", "price_point", "interval_min",
                       "cutoff", "method", "same_day_type")

    @app.post("/api/v1/forecast")
    async def forecast(request: Request):
        body = await _body(request, *forecast_fields, "delivery_date")
        return await run_in_threadpool(service.forecast, **body)

    @app.post("/api/v1/backtest")
    async def backtest(request: Request):
        body = await _body(request, *forecast_fields, "start", "end", "evaluation_at")
        return await run_in_threadpool(service.backtest, **body)

    @app.post("/api/v1/rules/resolve")
    async def resolve_rule(request: Request):
        return service.resolve_rule(**await _body(request, *rules.QUERY_FIELDS))

    @app.post("/api/v1/aggregations/review")
    async def aggregate_review(request: Request):
        body = await _body(
            request, "market", "portfolio_id", "price_point", "start", "end",
            "run_ids", "selection_policy", "format",
        )
        fmt = body.pop("format", "json")
        if fmt not in ("json", "xlsx"):
            raise PowerInputError("format 必须为 json 或 xlsx", code="INVALID_PARAMS")
        result = await run_in_threadpool(service.aggregate_review, **body)
        if fmt == "json":
            return result
        from powerkit.reports import render_summary

        filename, data = await run_in_threadpool(render_summary, result)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                 "Cache-Control": "no-store"})

    @app.get("/api/v1/runs")
    def runs(request: Request):
        params = _params(request, "dataset_id")
        if not params.get("dataset_id", "").strip():
            raise PowerInputError("缺少 dataset_id", code="INVALID_PARAMS")
        return service.list_runs(params["dataset_id"])

    @app.get("/api/v1/runs/{run_id}/export")
    def export(request: Request, run_id: str):
        from powerkit.reports import render_report

        fmt = _params(request, "format").get("format")
        filename, data = render_report(service, run_id, fmt)
        mime = (
            "text/markdown" if fmt == "md"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        return Response(data, media_type=mime, headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        })

    @app.get("/api/v1/runs/{run_id}")
    def snapshot(request: Request, run_id: str):
        _params(request)
        return service.get_run(run_id)

    @app.get("/api/v1/sim/scenarios")
    def sim_scenarios(request: Request):
        _check_origin(request)
        _params(request)
        return simulation.list_scenarios()

    @app.get("/api/v1/sim/sessions")
    async def sim_sessions(request: Request):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.list_sessions)

    @app.post("/api/v1/sim/sessions")
    async def sim_create_session(request: Request):
        body = await _body(request, "scenario_id", "role", "node_count")
        scenario_id, role = body.get("scenario_id"), body.get("role")
        if not isinstance(scenario_id, str) or not isinstance(role, str):
            raise PowerInputError("参数无效", code="INVALID_PARAMS")
        if "node_count" in body:
            raw_nodes = body["node_count"]
            if isinstance(raw_nodes, bool) or not isinstance(raw_nodes, int):
                raise PowerInputError(
                    "node_count 必须为整数", code="INVALID_PARAMS"
                )
            node_count = raw_nodes
        else:
            node_count = 2
        result = await run_in_threadpool(
            simulation.create_session, scenario_id, role, node_count
        )
        return JSONResponse(result, status_code=201)

    @app.get("/api/v1/sim/sessions/{session_id}")
    async def sim_get_session(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.get_session, session_id)

    @app.get("/api/v1/sim/sessions/{session_id}/assets")
    async def sim_assets(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.assets, session_id)

    @app.get("/api/v1/sim/sessions/{session_id}/market")
    async def sim_market(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.market, session_id)

    @app.get("/api/v1/sim/sessions/{session_id}/central")
    async def sim_central(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.central, session_id)

    @app.post("/api/v1/sim/sessions/{session_id}/central/bids")
    async def sim_add_central_bid(request: Request, session_id: str):
        body = await _body(
            request,
            "asset_id",
            "period",
            "segment",
            "quantity_mwh",
            "price_yuan_mwh",
        )
        raw_seg = body.get("segment")
        if isinstance(raw_seg, bool) or not isinstance(raw_seg, int):
            raise PowerInputError("segment 必须为 1–3 的整数", code="INVALID_PARAMS")
        return await run_in_threadpool(
            simulation.add_central_bid,
            session_id,
            body.get("asset_id"),
            body.get("period"),
            raw_seg,
            body.get("quantity_mwh"),
            body.get("price_yuan_mwh"),
        )

    @app.post("/api/v1/sim/sessions/{session_id}/central/bids/{bid_id}/cancel")
    async def sim_cancel_central_bid(request: Request, session_id: str, bid_id: str):
        await _body(request)
        return await run_in_threadpool(
            simulation.cancel_central_bid, session_id, bid_id
        )

    @app.post("/api/v1/sim/sessions/{session_id}/central/clear")
    async def sim_clear_central(request: Request, session_id: str):
        await _body(request)
        return await run_in_threadpool(simulation.clear_central, session_id)

    @app.get("/api/v1/sim/sessions/{session_id}/rolling")
    async def sim_rolling(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.rolling, session_id)

    @app.post("/api/v1/sim/sessions/{session_id}/rolling/orders")
    async def sim_add_rolling_order(request: Request, session_id: str):
        body = await _body(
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
            body.get("asset_id"),
            body.get("period"),
            body.get("direction"),
            body.get("quantity_mwh"),
            body.get("price_yuan_mwh"),
        )

    @app.post("/api/v1/sim/sessions/{session_id}/rolling/orders/{order_id}/cancel")
    async def sim_cancel_rolling_order(
        request: Request, session_id: str, order_id: str
    ):
        await _body(request)
        return await run_in_threadpool(
            simulation.cancel_rolling_order, session_id, order_id
        )

    @app.post("/api/v1/sim/sessions/{session_id}/rolling/tick")
    async def sim_tick_rolling(request: Request, session_id: str):
        await _body(request)
        return await run_in_threadpool(simulation.tick_rolling, session_id)

    @app.post("/api/v1/sim/sessions/{session_id}/rolling/close")
    async def sim_close_rolling(request: Request, session_id: str):
        await _body(request)
        return await run_in_threadpool(simulation.close_rolling, session_id)

    @app.get("/api/v1/sim/sessions/{session_id}/day-ahead")
    async def sim_day_ahead(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.day_ahead, session_id)

    @app.post("/api/v1/sim/sessions/{session_id}/day-ahead/submit")
    async def sim_submit_day_ahead(request: Request, session_id: str):
        body = await _body(request, "units", "customers")
        return await run_in_threadpool(simulation.submit_day_ahead, session_id, body)

    @app.post("/api/v1/sim/sessions/{session_id}/day-ahead/clear")
    async def sim_clear_day_ahead(request: Request, session_id: str):
        await _body(request)
        return await run_in_threadpool(simulation.clear_day_ahead, session_id)

    @app.get("/api/v1/sim/sessions/{session_id}/settlement")
    async def sim_settlement(request: Request, session_id: str):
        _check_origin(request)
        _params(request)
        return await run_in_threadpool(simulation.settlement, session_id)

    @app.post("/api/v1/sim/sessions/{session_id}/settlement/calculate")
    async def sim_calculate_settlement(request: Request, session_id: str):
        await _body(request)
        return await run_in_threadpool(simulation.calculate_settlement, session_id)

    @app.get("/api/v1/health")
    def health(request: Request) -> dict[str, object]:
        _params(request)
        return {
            "status": "ok",
            "product": PRODUCT_NAME,
            "version": __version__,
            "schema_version": SCHEMA_VERSION,
        }

    @app.get("/")
    def index() -> Response:
        return Response(
            content=_static_bytes("index.html"),
            media_type=_STATIC_TYPES["index.html"],
        )

    @app.get("/{asset_name}")
    def asset(asset_name: str) -> Response:
        media_type = _STATIC_TYPES.get(asset_name)
        if media_type is None:
            raise HTTPException(status_code=404, detail="资源不存在")
        return Response(content=_static_bytes(asset_name), media_type=media_type)

    return app
