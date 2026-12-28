"""电力业务的稳定常量、领域模型、异常与序列化约定。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
from typing import Any

SCHEMA_VERSION = 1
PARSER_VERSION = "powerkit-1.0.0"
ENGINE_VERSION = "1.0.0"

MARKETS = ("JS", "ZJ", "SH", "GD")
KINDS = ("review_v1", "plan_v1", "gridcheck_v1", "gridcheck_v2")
SOURCE_KINDS = ("synthetic", "user_file", "public_file")
LABELS = ("index", "start", "end")
QUANTITY_UNITS = ("MWh", "kWh", "MW", "kW")
PRICE_UNITS = ("CNY/MWh", "CNY/kWh")
OPERATIONS = ("review", "compare", "check")
MODEL_IDS = ("same_point_demo_v1", "energy_check_v1")
SEVERITIES = ("error", "warning", "info")

DEMO_MODEL_ID = "same_point_demo_v1"
CHECK_MODEL_ID = "energy_check_v1"
UNVERIFIED_NOTICE = "教学测算，未核验省级结算"

KIND_MODEL = {
    "review_v1": DEMO_MODEL_ID,
    "plan_v1": DEMO_MODEL_ID,
    "gridcheck_v1": CHECK_MODEL_ID,
    "gridcheck_v2": CHECK_MODEL_ID,
}
KIND_OPERATION = {
    "review_v1": "review",
    "plan_v1": "compare",
    "gridcheck_v2": "check",
    "gridcheck_v1": "check",
}
OPERATION_KIND = {v: k for k, v in KIND_OPERATION.items()}


def decimal_text(value: Decimal) -> str:
    if value == 0:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def money_text(value: Decimal, places: int = 2) -> str:
    quant = Decimal(1).scaleb(-places)
    with localcontext() as ctx:
        # Reserve one extra digit for a carry when rounding.
        ctx.prec = max(ctx.prec, value.adjusted() + places + 2)
        rounded = value.quantize(quant, rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = Decimal(0).quantize(quant)
    return format(rounded, "f")


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class PowerError(Exception):
    code = "POWER_ERROR"
    status_code = 500
    exit_code = 1

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: list[dict[str, Any]] | None = None,
        dataset_id: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details = list(details or [])
        self.dataset_id = dataset_id
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }
        if self.dataset_id:
            error["dataset_id"] = self.dataset_id
        if self.hint:
            error["hint"] = self.hint
        return {"error": error}


class PowerInputError(PowerError):
    code = "INVALID_INPUT"
    status_code = 422
    exit_code = 2


class PowerLimitError(PowerError):
    code = "LIMIT_EXCEEDED"
    status_code = 413
    exit_code = 2


class PowerBlockedError(PowerError):
    code = "INVALID_DATASET"
    status_code = 409
    exit_code = 3


class PowerRuleError(PowerError):
    code = "RULE_UNVERIFIED"
    status_code = 409
    exit_code = 3


class PowerNotFoundError(PowerError):
    code = "NOT_FOUND"
    status_code = 404
    exit_code = 2


class PowerStorageBusyError(PowerError):
    code = "DATABASE_BUSY"
    status_code = 503
    exit_code = 1


class PowerStorageVersionError(PowerError):
    code = "STORAGE_VERSION_UNSUPPORTED"
    status_code = 500
    exit_code = 1


@dataclass(frozen=True)
class DatasetMeta:
    schema_version: int
    kind: str
    source_kind: str
    source_label: str
    market: str
    portfolio_id: str
    price_point: str
    delivery_date: str
    timezone: str
    interval_min: int
    label: str
    quantity_unit: str
    price_unit: str
    model_id: str
    available_at: str
    as_of: str | None = None
    source_url: str | None = None
    source_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "kind": self.kind,
            "source_kind": self.source_kind,
            "source_label": self.source_label,
            "market": self.market,
            "portfolio_id": self.portfolio_id,
            "price_point": self.price_point,
            "delivery_date": self.delivery_date,
            "timezone": self.timezone,
            "interval_min": self.interval_min,
            "label": self.label,
            "quantity_unit": self.quantity_unit,
            "price_unit": self.price_unit,
            "model_id": self.model_id,
            "available_at": self.available_at,
            "as_of": self.as_of,
            "source_url": self.source_url,
            "source_version": self.source_version,
        }


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str
    series_id: str | None
    slot: int | None
    source_rows: tuple[int, ...]
    field: str | None
    message: str
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "series_id": self.series_id,
            "slot": self.slot,
            "source_rows": list(self.source_rows),
            "field": self.field,
            "message": self.message,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class Observation:
    source_row: int
    series_id: str | None
    slot: int | None
    raw: dict[str, Any]
    normalized: dict[str, Any] | None


@dataclass(frozen=True)
class ImportResult:
    meta: DatasetMeta
    source_digest: str
    fingerprint: str
    parser_version: str
    status: str
    row_count: int
    observations: tuple[Observation, ...]
    issues: tuple[Issue, ...]
    series_ids: tuple[str, ...]
    allowed_operations: tuple[str, ...]

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "info")


@dataclass(frozen=True)
class ReviewRow:
    slot: int
    q_contract: Decimal
    p_contract: Decimal
    q_da: Decimal
    p_da: Decimal
    q_actual: Decimal
    p_rt: Decimal
    source_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class PlanRow:
    slot: int
    q_contract: Decimal
    p_contract: Decimal
    q_forecast: Decimal
    q_da_a: Decimal
    q_da_b: Decimal
    p_da_est: Decimal
    p_rt_est: Decimal
    source_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class CheckRow:
    series_id: str
    node: str
    slot: int
    energy_mwh: Decimal
    avg_load_mw: Decimal
    price: Decimal
    source_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class SlotResult:
    slot: int
    q_contract: Decimal
    p_contract: Decimal
    q_da: Decimal
    p_da: Decimal
    q_actual: Decimal
    p_rt: Decimal
    contract_cost: Decimal
    da_adjust_mwh: Decimal
    da_adjust_cost: Decimal
    rt_deviation_mwh: Decimal
    rt_deviation_cost: Decimal
    total_cost: Decimal
    ref_cost: Decimal
    spread_effect: Decimal
    source_rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "q_contract": decimal_text(self.q_contract),
            "p_contract": decimal_text(self.p_contract),
            "q_da": decimal_text(self.q_da),
            "p_da": decimal_text(self.p_da),
            "q_actual": decimal_text(self.q_actual),
            "p_rt": decimal_text(self.p_rt),
            "contract_cost": decimal_text(self.contract_cost),
            "da_adjust_mwh": decimal_text(self.da_adjust_mwh),
            "da_adjust_cost": decimal_text(self.da_adjust_cost),
            "rt_deviation_mwh": decimal_text(self.rt_deviation_mwh),
            "rt_deviation_cost": decimal_text(self.rt_deviation_cost),
            "total_cost": decimal_text(self.total_cost),
            "ref_cost": decimal_text(self.ref_cost),
            "spread_effect": decimal_text(self.spread_effect),
            "display": {
                "contract_cost": money_text(self.contract_cost),
                "da_adjust_cost": money_text(self.da_adjust_cost),
                "rt_deviation_cost": money_text(self.rt_deviation_cost),
                "total_cost": money_text(self.total_cost),
                "ref_cost": money_text(self.ref_cost),
                "spread_effect": money_text(self.spread_effect),
            },
            "source_rows": list(self.source_rows),
        }


@dataclass(frozen=True)
class ReviewSummary:
    slot_count: int
    q_contract: Decimal
    q_da: Decimal
    q_actual: Decimal
    da_adjust_mwh: Decimal
    rt_deviation_mwh: Decimal
    contract_cost: Decimal
    da_adjust_cost: Decimal
    rt_deviation_cost: Decimal
    total_cost: Decimal
    ref_cost: Decimal
    spread_effect: Decimal
    avg_cost: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_count": self.slot_count,
            "q_contract": decimal_text(self.q_contract),
            "q_da": decimal_text(self.q_da),
            "q_actual": decimal_text(self.q_actual),
            "da_adjust_mwh": decimal_text(self.da_adjust_mwh),
            "rt_deviation_mwh": decimal_text(self.rt_deviation_mwh),
            "contract_cost": decimal_text(self.contract_cost),
            "da_adjust_cost": decimal_text(self.da_adjust_cost),
            "rt_deviation_cost": decimal_text(self.rt_deviation_cost),
            "total_cost": decimal_text(self.total_cost),
            "ref_cost": decimal_text(self.ref_cost),
            "spread_effect": decimal_text(self.spread_effect),
            "avg_cost": decimal_text(self.avg_cost) if self.avg_cost is not None else None,
            "display": {
                "contract_cost": money_text(self.contract_cost),
                "da_adjust_cost": money_text(self.da_adjust_cost),
                "rt_deviation_cost": money_text(self.rt_deviation_cost),
                "total_cost": money_text(self.total_cost),
                "ref_cost": money_text(self.ref_cost),
                "spread_effect": money_text(self.spread_effect),
                "avg_cost": money_text(self.avg_cost, 4) if self.avg_cost is not None else None,
            },
        }


@dataclass(frozen=True)
class ReviewResult:
    summary: ReviewSummary
    slots: tuple[SlotResult, ...]
    top_spread: tuple[dict[str, Any], ...]
    top_volume: tuple[dict[str, Any], ...]
    assumptions: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary.to_dict(),
            "slots": [slot.to_dict() for slot in self.slots],
            "top_spread": list(self.top_spread),
            "top_volume": list(self.top_volume),
            "assumptions": self.assumptions,
        }


@dataclass(frozen=True)
class ScenarioSpec:
    id: str
    load_factor: Decimal
    da_shift: Decimal
    rt_shift: Decimal


@dataclass(frozen=True)
class ScenarioSlotResult:
    slot: int
    q_forecast: Decimal
    q_actual: Decimal
    q_da_a: Decimal
    q_da_b: Decimal
    p_da: Decimal
    p_rt: Decimal
    cost_a: Decimal
    cost_b: Decimal
    delta_b_minus_a: Decimal
    net_a: Decimal
    net_b: Decimal
    source_rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "q_forecast": decimal_text(self.q_forecast),
            "q_actual": decimal_text(self.q_actual),
            "q_da_a": decimal_text(self.q_da_a),
            "q_da_b": decimal_text(self.q_da_b),
            "p_da": decimal_text(self.p_da),
            "p_rt": decimal_text(self.p_rt),
            "cost_a": decimal_text(self.cost_a),
            "cost_b": decimal_text(self.cost_b),
            "delta_b_minus_a": decimal_text(self.delta_b_minus_a),
            "net_a": decimal_text(self.net_a),
            "net_b": decimal_text(self.net_b),
            "display": {
                "cost_a": money_text(self.cost_a),
                "cost_b": money_text(self.cost_b),
                "delta_b_minus_a": money_text(self.delta_b_minus_a),
            },
            "source_rows": list(self.source_rows),
        }


@dataclass(frozen=True)
class ScenarioResult:
    id: str
    load_factor: Decimal
    da_shift: Decimal
    rt_shift: Decimal
    cost_a: Decimal
    cost_b: Decimal
    delta_b_minus_a: Decimal
    net_a: Decimal
    net_b: Decimal
    abs_a: Decimal
    abs_b: Decimal
    slots: tuple[ScenarioSlotResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "load_factor": decimal_text(self.load_factor),
            "da_shift": decimal_text(self.da_shift),
            "rt_shift": decimal_text(self.rt_shift),
            "cost_a": decimal_text(self.cost_a),
            "cost_b": decimal_text(self.cost_b),
            "delta_b_minus_a": decimal_text(self.delta_b_minus_a),
            "net_a": decimal_text(self.net_a),
            "net_b": decimal_text(self.net_b),
            "abs_a": decimal_text(self.abs_a),
            "abs_b": decimal_text(self.abs_b),
            "display": {
                "cost_a": money_text(self.cost_a),
                "cost_b": money_text(self.cost_b),
                "delta_b_minus_a": money_text(self.delta_b_minus_a),
            },
            "slots": [slot.to_dict() for slot in self.slots],
        }


@dataclass(frozen=True)
class WorstPlan:
    cost: Decimal
    scenario_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cost": decimal_text(self.cost),
            "scenario_id": self.scenario_id,
            "display_cost": money_text(self.cost),
        }


@dataclass(frozen=True)
class CompareResult:
    scenarios: tuple[ScenarioResult, ...]
    worst_by_plan: dict[str, WorstPlan]
    assumptions: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenarios": [scenario.to_dict() for scenario in self.scenarios],
            "worst_by_plan": {
                "a": self.worst_by_plan["a"].to_dict(),
                "b": self.worst_by_plan["b"].to_dict(),
            },
            "assumptions": self.assumptions,
        }


@dataclass(frozen=True)
class CheckSlotResult:
    slot: int
    energy_mwh: Decimal
    avg_load_mw: Decimal
    price: Decimal
    amount: Decimal
    source_rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "energy_mwh": decimal_text(self.energy_mwh),
            "avg_load_mw": decimal_text(self.avg_load_mw),
            "price": decimal_text(self.price),
            "amount": decimal_text(self.amount),
            "display": {"amount": money_text(self.amount)},
            "source_rows": list(self.source_rows),
        }


@dataclass(frozen=True)
class CheckSeriesResult:
    series_id: str
    node: str
    total_mwh: Decimal
    total_amount: Decimal
    slots: tuple[CheckSlotResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "series_id": self.series_id,
            "node": self.node,
            "total_mwh": decimal_text(self.total_mwh),
            "total_amount": decimal_text(self.total_amount),
            "display": {"total_amount": money_text(self.total_amount)},
            "slots": [slot.to_dict() for slot in self.slots],
        }


@dataclass(frozen=True)
class CheckResult:
    series: tuple[CheckSeriesResult, ...]
    notice: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "series": [series.to_dict() for series in self.series],
            "notice": self.notice,
        }
