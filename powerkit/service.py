"""电力业务唯一用例入口：导入、查询、运行与样例。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
from importlib import resources
import json
from typing import Any
import uuid

from powerkit.engine import rules, scenarios, settlement
from powerkit.ingest.validate import validate_import
from powerkit.models import (
    KINDS, MARKETS,
    KIND_OPERATION,
    CheckResult,
    CheckRow,
    CompareResult,
    PlanRow,
    PowerBlockedError,
    PowerError,
    PowerInputError,
    PowerNotFoundError,
    ReviewResult,
    ReviewRow,
    ScenarioSpec,
    canonical_json,
)
from powerkit.settings import MAX_PAGE_SIZE, MAX_RECORDS, Settings
from powerkit.storage import PowerStorage, utc_now_iso
from powerkit.timegrid import slot_count

SAMPLE_DEFS: tuple[dict[str, Any], ...] = (
    {
        "name": "review24",
        "title": "24 点教学复盘",
        "use": "已结束交付日的模拟复盘",
        "interval_min": 60,
        "expected_status": "valid",
        "operation": "review",
        "description": "24 个整点时段，演示合约、日前调整与实时偏差三段成本。",
    },
    {
        "name": "review96",
        "title": "96 点教学复盘",
        "use": "15 分钟粒度复盘",
        "interval_min": 15,
        "expected_status": "valid",
        "operation": "review",
        "description": "与 review24 同一交付日按 15 分钟展开，日汇总保持一致。",
    },
    {
        "name": "plan24",
        "title": "24 点事前方案 A/B",
        "use": "比较两个日前购电方案",
        "interval_min": 60,
        "expected_status": "valid",
        "operation": "compare",
        "description": "假设按计划成交，在 base 与 low_rt 两个情景下比较方案 A/B。",
    },
    {
        "name": "broken96",
        "title": "问题文件 96 点",
        "use": "缺失与重复问题定位",
        "interval_min": 15,
        "expected_status": "invalid",
        "operation": "review",
        "description": "缺少第 35 时段并重复第 18 时段，整批不可计算。",
    },
    {
        "name": "grid96",
        "title": "GridCheck 96 点常量检查",
        "use": "单价金额检查（不含合约）",
        "interval_min": 15,
        "expected_status": "valid",
        "operation": "check",
        "description": "100 MW、300 元/MWh 的 96 点合成样例，仅做单价金额检查。",
    },
)
_SAMPLE_NAMES = {item["name"] for item in SAMPLE_DEFS}


def load_sample_files(name: str) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
    if name not in _SAMPLE_NAMES:
        raise PowerNotFoundError(
            "未知内置样例",
            code="NOT_FOUND",
            details=[{"sample": name}],
            hint="可选样例：" + "、".join(item["name"] for item in SAMPLE_DEFS),
        )
    base = resources.files("powerkit").joinpath("samples", name)
    meta = json.loads(base.joinpath("meta.json").read_text(encoding="utf-8"))
    csv_text = base.joinpath("data.csv").read_text(encoding="utf-8")
    params = None
    if name == "plan24":
        params = json.loads(base.joinpath("params.json").read_text(encoding="utf-8"))
    return meta, csv_text, params


def _pagination(offset: int, limit: int) -> tuple[int, int]:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise PowerInputError("offset 必须是非负整数", code="INVALID_PARAMS")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise PowerInputError("limit 必须是正整数", code="INVALID_PARAMS")
    return offset, min(limit, MAX_PAGE_SIZE)


class PowerService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.storage = PowerStorage(self.settings.home)

    def list_samples(self) -> list[dict[str, Any]]:
        return [dict(item) for item in SAMPLE_DEFS]

    def import_dataset(
        self,
        meta: dict[str, Any] | str,
        csv_text: str,
    ) -> dict[str, Any]:
        raw_meta = meta
        if isinstance(meta, str):
            try:
                raw_meta = json.loads(meta)
            except ValueError as exc:
                raise PowerInputError(
                    "元数据不是有效的 JSON", code="INVALID_META"
                ) from exc
        result = validate_import(raw_meta, csv_text)
        dataset_id = f"ds_{uuid.uuid4().hex}"
        created_at = utc_now_iso()
        final_id, reused = self.storage.save_dataset(result, dataset_id, created_at)
        summary = self.dataset_summary(final_id)
        summary["reused"] = reused
        return summary

    def ingest_table(self, path, mapping, meta, encoding=None) -> dict[str, Any]:
        from powerkit.ingest.tabular import validate_table

        results, missing_count, issues = validate_table(path, mapping, meta, encoding)
        saved = self.storage.save_datasets(
            [(result, f"ds_{uuid.uuid4().hex}") for result in results], utc_now_iso()
        )
        datasets = []
        for result, (dataset_id, reused) in zip(results, saved, strict=True):
            datasets.append(dict(self.dataset_summary(dataset_id), reused=reused))
            for issue in result.issues[:MAX_PAGE_SIZE - len(issues)]:
                issues.append(dict(issue.to_dict(), delivery_date=result.meta.delivery_date,
                                   dataset_id=dataset_id))
        errors = missing_count + sum(item["error_count"] for item in datasets)
        return {
            "status": "invalid" if errors else "valid",
            "row_count": sum(item["row_count"] for item in datasets),
            "error_count": errors, "missing_day_count": missing_count,
            "datasets": datasets, "issues": issues,
            "issue_total": missing_count + sum(len(result.issues) for result in results),
        }

    def import_sample(self, name: str) -> dict[str, Any]:
        meta, csv_text, _params = load_sample_files(name)
        return self.import_dataset(meta, csv_text)

    def dataset_summary(self, dataset_id: str) -> dict[str, Any]:
        row = self.storage.get_dataset(dataset_id)
        if row is None:
            raise PowerNotFoundError("数据集不存在", code="NOT_FOUND", dataset_id=dataset_id)
        counts = self.storage.get_issue_counts(dataset_id)
        row.update({f"{key}_count": value for key, value in counts.items()})
        return self._summary(row)

    def list_datasets(
        self, *, market: str | None = None, delivery_date: str | None = None,
        portfolio_id: str | None = None, kind: str | None = None,
        status: str | None = None, offset: int = 0, limit: int = 100,
    ) -> dict[str, Any]:
        offset, cap = _pagination(offset, limit)
        filters = dict(market=market, delivery_date=delivery_date,
                       portfolio_id=portfolio_id, kind=kind, status=status)
        choices = {"market": MARKETS, "kind": KINDS, "status": ("valid", "invalid")}
        for key, value in filters.items():
            if value is None:
                continue
            if (not isinstance(value, str) or not value.strip()
                    or (key in choices and value not in choices[key])):
                raise PowerInputError(f"{key} 无效", code="INVALID_PARAMS")
        if delivery_date is not None:
            try:
                if date.fromisoformat(delivery_date).isoformat() != delivery_date:
                    raise ValueError
            except ValueError as exc:
                raise PowerInputError("交割日期必须为 YYYY-MM-DD", code="INVALID_PARAMS") from exc

        items = []
        for row in self.storage.list_datasets():
            item = self._summary(row)
            if all(v is None or item[k] == v for k, v in filters.items()):
                items.append(item)
        return {"items": items[offset:offset + cap], "total": len(items)}

    @staticmethod
    def _summary(row: dict[str, Any]) -> dict[str, Any]:
        meta = row["meta"]
        return {
            "dataset_id": row["id"],
            "status": row["status"],
            "row_count": row["row_count"],
            "error_count": row["error_count"],
            "warning_count": row["warning_count"],
            "info_count": row["info_count"],
            "fingerprint": row["fingerprint"],
            "created_at": row["created_at"],
            "kind": meta["kind"],
            "market": meta["market"],
            "portfolio_id": meta["portfolio_id"],
            "delivery_date": meta["delivery_date"],
            "price_point": meta["price_point"],
            "interval_min": meta["interval_min"],
            "label": meta["label"],
            "model_id": meta["model_id"],
            "source_kind": meta["source_kind"],
        }

    def get_dataset(self, dataset_id: str) -> dict[str, Any]:
        row = self.storage.get_dataset(dataset_id)
        if row is None:
            raise PowerNotFoundError("数据集不存在", code="NOT_FOUND", dataset_id=dataset_id)
        meta = row["meta"]
        counts = self.storage.get_issue_counts(dataset_id)
        series = self.storage.get_series_list(dataset_id)
        allowed = (
            [KIND_OPERATION[meta["kind"]]] if row["status"] == "valid" else []
        )
        return {
            "dataset_id": row["id"],
            "status": row["status"],
            "fingerprint": row["fingerprint"],
            "source_digest": row["source_digest"],
            "parser_version": row["parser_version"],
            "created_at": row["created_at"],
            "row_count": row["row_count"],
            "meta": meta,
            "area": meta["market"],
            "kind": meta["kind"],
            "market": meta["market"],
            "portfolio_id": meta["portfolio_id"],
            "delivery_date": meta["delivery_date"],
            "price_point": meta["price_point"],
            "interval_min": meta["interval_min"],
            "label": meta["label"],
            "model_id": meta["model_id"],
            "source_kind": meta["source_kind"],
            "error_count": counts["error"],
            "warning_count": counts["warning"],
            "info_count": counts["info"],
            "series": series,
            "allowed_operations": allowed,
        }

    def list_issues(
        self,
        dataset_id: str,
        *,
        code: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        if self.storage.get_dataset(dataset_id) is None:
            raise PowerNotFoundError("数据集不存在", code="NOT_FOUND", dataset_id=dataset_id)
        offset, cap = _pagination(offset, limit)
        issues = self.storage.list_issues(dataset_id)
        if code:
            issues = [item for item in issues if item["code"] == code]
        total = len(issues)
        return {"items": issues[offset : offset + cap], "total": total}

    def list_rows(
        self,
        dataset_id: str,
        *,
        series_id: str | None = None,
        slot: int | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        row = self.storage.get_dataset(dataset_id)
        if row is None:
            raise PowerNotFoundError("数据集不存在", code="NOT_FOUND", dataset_id=dataset_id)
        offset, cap = _pagination(offset, limit)
        meta = row["meta"]
        if series_id is not None and not isinstance(series_id, str):
            raise PowerInputError("series_id 必须是字符串", code="INVALID_PARAMS")
        if slot is not None:
            if isinstance(slot, bool) or not isinstance(slot, int):
                raise PowerInputError("slot 必须是整数", code="INVALID_PARAMS")
            total_slots = slot_count(meta["interval_min"])
            if not 1 <= slot <= total_slots:
                raise PowerInputError(
                    f"slot 必须在 1–{total_slots} 之间", code="INVALID_PARAMS"
                )
        items, total = self.storage.query_rows(
            dataset_id,
            series_id=series_id,
            slot=slot,
            offset=offset,
            limit=cap,
        )
        return {
            "items": items,
            "total": total,
            "quantity_unit": meta["quantity_unit"],
            "price_unit": meta["price_unit"],
            "interval_min": meta["interval_min"],
            "label": meta["label"],
        }

    def list_runs(self, dataset_id: str) -> dict[str, Any]:
        if self.storage.get_dataset(dataset_id) is None:
            raise PowerNotFoundError("数据集不存在", code="NOT_FOUND", dataset_id=dataset_id)
        items = self.storage.list_runs(dataset_id)
        return {"items": items, "total": len(items)}

    def get_run(self, run_id: str) -> dict[str, Any]:
        row = self.storage.get_run(run_id)
        if row is None:
            raise PowerNotFoundError("运行记录不存在", code="NOT_FOUND")
        return row["snapshot"]

    def run(
        self,
        dataset_id: str,
        operation: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = self.storage.get_dataset(dataset_id)
        if row is None:
            raise PowerNotFoundError(
                "数据集不存在", code="NOT_FOUND", dataset_id=dataset_id
            )
        meta = row["meta"]
        kind = meta["kind"]
        if row["status"] != "valid":
            counts = self.storage.get_issue_counts(dataset_id)
            raise PowerBlockedError(
                "数据集存在阻断问题，请先处理数据问题",
                code="INVALID_DATASET",
                dataset_id=dataset_id,
                details=[
                    {
                        "error_count": counts["error"],
                        "warning_count": counts["warning"],
                        "status": row["status"],
                    }
                ],
                hint="修复源文件后重新导入新批次；不会沿用旧结果或自动补零。",
            )
        if operation not in ("review", "compare", "check"):
            raise PowerInputError(
                f"未知操作：{operation}", code="INVALID_PARAMS"
            )
        try:
            spec = rules.assert_operation_allowed(meta["model_id"], kind, operation)
        except PowerError as exc:
            if exc.dataset_id is None:
                exc.dataset_id = dataset_id
            raise

        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise PowerInputError("params 必须是 JSON 对象", code="INVALID_PARAMS")

        if operation in ("review", "check"):
            if params:
                raise PowerInputError(
                    "该操作不接受参数，params 必须为空对象",
                    code="INVALID_PARAMS",
                    details=[{"unknown": sorted(params.keys())}],
                )
            canonical_params: dict[str, Any] = {}
            if operation == "check":
                result, assumptions = self._compute_check(dataset_id, meta, spec)
            else:
                result, assumptions = self._compute_review(dataset_id, meta, spec)
        else:
            scenario_specs, canonical_params = scenarios.validate_compare_params(
                params
            )
            result, assumptions = self._compute_compare(
                dataset_id, meta, spec, scenario_specs
            )

        params_json = canonical_json(canonical_params)
        run_fingerprint = hashlib.sha256(
            (
                f"{row['fingerprint']}\n{operation}\n{spec.model_id}\n"
                # Keep snapshots with rounded raw decimals out of the cache.
                f"{spec.engine_version}\nresult-v2\n{params_json}"
            ).encode("utf-8")
        ).hexdigest()
        run_id = f"run_{uuid.uuid4().hex}"
        created_at = utc_now_iso()
        snapshot: dict[str, Any] = {
            "run_id": run_id,
            "dataset_id": dataset_id,
            "operation": operation,
            "market": meta["market"],
            "portfolio_id": meta["portfolio_id"],
            "price_point": meta["price_point"],
            "delivery_date": meta["delivery_date"],
            "interval_min": meta["interval_min"],
            "model_id": spec.model_id,
            "engine_version": spec.engine_version,
            "source_kind": meta["source_kind"],
            "is_simulation": True,
            "params": canonical_params,
            "assumptions": assumptions,
            "created_at": created_at,
            "result": result.to_dict(),
        }
        final_run_id, reused = self.storage.save_run(
            run_id=run_id,
            fingerprint=run_fingerprint,
            dataset_id=dataset_id,
            operation=operation,
            model_id=spec.model_id,
            engine_version=spec.engine_version,
            params_json=params_json,
            snapshot=snapshot,
            created_at=created_at,
        )
        if reused:
            stored = self.storage.get_run(final_run_id)
            final_snapshot = stored["snapshot"]
        else:
            final_snapshot = snapshot
        return {**final_snapshot, "reused": reused}

    def _iter_observations(self, dataset_id: str) -> list[dict[str, Any]]:
        items_all: list[dict[str, Any]] = []
        offset = 0
        while True:
            items, total = self.storage.query_rows(
                dataset_id, offset=offset, limit=MAX_RECORDS
            )
            if not items:
                break
            items_all.extend(items)
            offset += len(items)
            if offset >= total:
                break
        return items_all

    def _compute_review(
        self,
        dataset_id: str,
        meta: dict[str, Any],
        spec: rules.ModelSpec,
    ) -> tuple[ReviewResult, dict[str, Any]]:
        result = settlement.review_day(self._review_rows(dataset_id, meta["interval_min"]))
        return result, result.assumptions

    def _review_rows(self, dataset_id: str, interval_min: int) -> list[ReviewRow]:
        rows: list[ReviewRow] = []
        for item in self._iter_observations(dataset_id):
            normalized = item.get("normalized")
            if normalized is None or item.get("slot") is None:
                raise PowerBlockedError(
                    "数据快照不完整，无法计算",
                    code="INVALID_DATASET",
                    dataset_id=dataset_id,
                )
            rows.append(
                ReviewRow(
                    slot=int(item["slot"]),
                    q_contract=Decimal(str(normalized["q_contract"])),
                    p_contract=Decimal(str(normalized["p_contract"])),
                    q_da=Decimal(str(normalized["q_da"])),
                    p_da=Decimal(str(normalized["p_da"])),
                    q_actual=Decimal(str(normalized["q_actual"])),
                    p_rt=Decimal(str(normalized["p_rt"])),
                    source_rows=(int(item["source_row"]),),
                )
            )
        rows.sort(key=lambda row: row.slot)
        if [r.slot for r in rows] != list(range(1, slot_count(interval_min) + 1)):
            raise PowerBlockedError(
                "数据快照时段不完整，无法计算",
                code="INVALID_DATASET",
                dataset_id=dataset_id,
            )
        return rows

    def forecast(self, **params):
        return self._forecast(False, params)

    def backtest(self, **params):
        return self._forecast(True, params)

    def _forecast(self, backtest, params):
        from powerkit.engine.forecast import calculate

        return calculate(self.storage.list_datasets,
                         lambda key: self._review_rows(key, params["interval_min"]),
                         backtest=backtest, **params)

    def resolve_rule(self, **query):
        return rules.resolve_rule(**query)

    def _compute_compare(
        self,
        dataset_id: str,
        meta: dict[str, Any],
        spec: rules.ModelSpec,
        scenario_specs: tuple[ScenarioSpec, ...],
    ) -> tuple[CompareResult, dict[str, Any]]:
        rows: list[PlanRow] = []
        for item in self._iter_observations(dataset_id):
            normalized = item.get("normalized")
            if normalized is None or item.get("slot") is None:
                raise PowerBlockedError(
                    "数据快照不完整，无法计算",
                    code="INVALID_DATASET",
                    dataset_id=dataset_id,
                )
            rows.append(
                PlanRow(
                    slot=int(item["slot"]),
                    q_contract=Decimal(str(normalized["q_contract"])),
                    p_contract=Decimal(str(normalized["p_contract"])),
                    q_forecast=Decimal(str(normalized["q_forecast"])),
                    q_da_a=Decimal(str(normalized["q_da_a"])),
                    q_da_b=Decimal(str(normalized["q_da_b"])),
                    p_da_est=Decimal(str(normalized["p_da_est"])),
                    p_rt_est=Decimal(str(normalized["p_rt_est"])),
                    source_rows=(int(item["source_row"]),),
                )
            )
        if len(rows) != slot_count(meta["interval_min"]):
            raise PowerBlockedError(
                "数据快照时段不完整，无法计算",
                code="INVALID_DATASET",
                dataset_id=dataset_id,
            )
        result = scenarios.compare_plans(rows, scenario_specs)
        return result, result.assumptions

    def _compute_check(
        self,
        dataset_id: str,
        meta: dict[str, Any],
        spec: rules.ModelSpec,
    ) -> tuple[CheckResult, dict[str, Any]]:
        series_order = self.storage.get_series_list(dataset_id)
        grouped: dict[str, list[Any]] = {series_id: [] for series_id in series_order}
        offset = 0
        while True:
            items, total = self.storage.query_rows(
                dataset_id, offset=offset, limit=MAX_RECORDS
            )
            if not items:
                break
            for item in items:
                normalized = item.get("normalized")
                series_id = item.get("series_id")
                if (
                    normalized is None
                    or series_id not in grouped
                    or item.get("slot") is None
                ):
                    raise PowerBlockedError(
                        "数据快照不完整，无法计算",
                        code="INVALID_DATASET",
                        dataset_id=dataset_id,
                    )
                grouped[series_id].append(
                    CheckRow(
                        series_id=series_id,
                        node=str(normalized["node"]),
                        slot=int(item["slot"]),
                        energy_mwh=Decimal(str(normalized["energy_mwh"])),
                        avg_load_mw=Decimal(str(normalized["avg_load_mw"])),
                        price=Decimal(str(normalized["price"])),
                        source_rows=(int(item["source_row"]),),
                    )
                )
            offset += len(items)
            if offset >= total:
                break
        series_input = [
            (series_id, series_id, grouped[series_id])
            for series_id in series_order
        ]
        payload = settlement.check_grid(series_input)
        assumptions = rules.assumptions_dict(
            spec,
            extra=(
                "仅进行单价金额检查，合约信息不足；不能生成合约结算、日前调整、实时偏差或利润。",
            ),
        )
        assumptions["check_notice"] = settlement.CHECK_NOTICE
        return payload, assumptions

    def demo_sample(self, name: str) -> dict[str, Any]:
        meta, csv_text, params = load_sample_files(name)
        summary = self.import_dataset(meta, csv_text)
        dataset_id = summary["dataset_id"]
        if summary["status"] != "valid":
            issues = self.storage.list_issues(dataset_id)
            return {
                "status": "invalid",
                "dataset_id": dataset_id,
                "reused": summary["reused"],
                "row_count": summary["row_count"],
                "error_count": summary["error_count"],
                "warning_count": summary["warning_count"],
                "issues": issues,
                "dataset": summary,
            }
        operation = KIND_OPERATION[summary["kind"]]
        outcome = self.run(dataset_id, operation, params or {})
        return outcome

    def aggregate_review(
        self, *, market=None, portfolio_id=None, price_point=None, start=None, end=None,
        run_ids=None, selection_policy="latest_by_created_at",
    ) -> dict[str, Any]:
        from powerkit.engine.aggregation import aggregate_reviews, parse_period

        first, last = parse_period(start, end)
        if not all(isinstance(v, str) and v.strip() for v in (market, portfolio_id, price_point)):
            raise PowerInputError("须指定市场、组合和价格点", code="INVALID_PARAMS")
        if market not in MARKETS:
            raise PowerInputError("market 无效", code="INVALID_PARAMS")
        if selection_policy != "latest_by_created_at":
            raise PowerInputError("未知快照选择策略", code="INVALID_PARAMS")
        if run_ids is None:
            runs = self.storage.latest_reviews(market, portfolio_id, price_point, start, end)
        else:
            if (not isinstance(run_ids, list) or not run_ids
                    or not all(isinstance(v, str) and v.strip() for v in run_ids)):
                raise PowerInputError("run_ids 须为非空字符串数组", code="INVALID_PARAMS")
            runs = (self.get_run(run_id) for run_id in run_ids)
        return aggregate_reviews(
            runs, market=market, portfolio_id=portfolio_id, price_point=price_point,
            first=first, last=last,
        )
