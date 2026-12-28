"""业务规则：教学模型注册、适用性与未核验提示。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from urllib.parse import urlsplit

from powerkit.timegrid import parse_aware_datetime
from . import js
from typing import Any

from powerkit.models import (
    CHECK_MODEL_ID,
    DEMO_MODEL_ID,
    KIND_OPERATION,
    UNVERIFIED_NOTICE,
    PowerBlockedError,
    PowerRuleError,
)

REQUIRED_RULE_FIELDS = (
    "market",
    "participant_role",
    "product",
    "point_type",
    "granularity",
    "valid_from",
    "valid_to",
    "document_url",
    "clause",
    "verified_at",
    "rule_version",
)


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    engine_version: str
    kinds: tuple[str, ...]
    operations: dict[str, str]
    title: str
    description: tuple[str, ...]
    not_covered: tuple[str, ...]
    is_simulation: bool = True


MODEL_SPECS: dict[str, ModelSpec] = {
    DEMO_MODEL_ID: ModelSpec(
        model_id=DEMO_MODEL_ID,
        engine_version="1.0.0",
        kinds=("review_v1", "plan_v1"),
        operations={"review_v1": "review", "plan_v1": "compare"},
        title="同结算点复盘教学模型",
        description=(
            "售电侧购入为正；电量与价格统一换算到同一时段、同一结算点和 CNY/MWh。",
            "仅计算电能量购电成本：合约费用、日前调整费用、实时偏差费用。",
            "参考成本假设实际用电在日前全部覆盖，且价格不受自身行为影响。",
            "价差效应为正表示相对参考多花，为负表示少花；实时偏差费用是带符号交易金额，不是偏差罚款。",
        ),
        not_covered=(
            "零售收入",
            "输配电价",
            "税费",
            "辅助服务",
            "分摊与考核",
            "追退补",
            "复杂差价合约",
        ),
    ),
    CHECK_MODEL_ID: ModelSpec(
        model_id=CHECK_MODEL_ID,
        engine_version="1.0.0",
        kinds=("gridcheck_v1", "gridcheck_v2"),
        operations={"gridcheck_v1": "check", "gridcheck_v2": "check"},
        title="GridCheck 单价金额检查",
        description=(
            "仅检查每个合法时段的平均负荷 × 时长 × 结算价格。",
            "按节点分别汇总电量与单价金额，不推断省市价区或结算规则。",
        ),
        not_covered=(
            "合约费用",
            "日前调整",
            "实时偏差",
            "省级结算公式",
        ),
    ),
}


@dataclass(frozen=True)
class ProvincialRule:
    market: str
    participant_role: str
    product: str
    point_type: str
    granularity: str
    valid_from: str
    valid_to: str
    document_url: str
    clause: str
    verified_at: str
    rule_version: str

    def applies_on(self, delivery_date: str) -> bool:
        return self.valid_from <= delivery_date < self.valid_to


def get_model_spec(model_id: Any) -> ModelSpec:
    if not isinstance(model_id, str) or model_id not in MODEL_SPECS:
        raise PowerRuleError(
            "未知或未核验的结算模型",
            code="RULE_UNVERIFIED",
            details=[{"model_id": model_id if isinstance(model_id, str) else None}],
            hint="首版仅允许 same_point_demo_v1 与 energy_check_v1；禁止静默切换省份或规则。",
        )
    return MODEL_SPECS[model_id]


def assert_operation_allowed(model_id: str, kind: str, operation: str) -> ModelSpec:
    spec = get_model_spec(model_id)
    if (
        kind not in spec.kinds
        or KIND_OPERATION.get(kind) != operation
        or spec.operations.get(kind) != operation
    ):
        raise PowerBlockedError(
            f"数据集类型 {kind} 不支持操作 {operation}",
            code="WRONG_KIND",
            details=[
                {
                    "kind": kind,
                    "operation": operation,
                    "model_id": model_id,
                    "allowed_operations": list(dict.fromkeys(spec.operations.values())),
                }
            ],
            hint="请选择与数据类型匹配的操作；GridCheck 不能直接复盘或比较。",
        )
    return spec


def assumptions_dict(spec: ModelSpec, extra: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "model_id": spec.model_id,
        "engine_version": spec.engine_version,
        "is_simulation": spec.is_simulation,
        "notice": UNVERIFIED_NOTICE,
        "description": [*spec.description, *extra],
        "not_covered": list(spec.not_covered),
        "rule_scope": "教学演示模型，未绑定省级官方规则；不得据此宣称官方结算结果。",
    }


def validate_provincial_rule(raw: dict[str, Any]) -> ProvincialRule:
    missing = [field for field in REQUIRED_RULE_FIELDS
               if not isinstance(raw.get(field), str) or not raw[field].strip()]
    if missing:
        raise PowerRuleError(
            "省级规则缺少必要核验字段",
            code="RULE_UNVERIFIED",
            details=[{"missing": missing}],
            hint="每条省级规则须包含原文适用范围、公式依据、核对样例与完整版本字段。",
        )
    rule = ProvincialRule(**{field: raw[field].strip() for field in REQUIRED_RULE_FIELDS})
    try:
        if _date(rule.valid_from) >= _date(rule.valid_to):
            raise ValueError
        parse_aware_datetime(rule.verified_at)
        url = urlsplit(rule.document_url)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError
    except ValueError as exc:
        raise PowerRuleError("省级规则生效区间、核验时间或原文链接无效") from exc
    return rule


def _date(value):
    if not isinstance(value, str):
        raise ValueError
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError
    return parsed


def select_applicable_rule(
    rules: list[ProvincialRule],
    *,
    market: str,
    participant_role: str,
    product: str,
    point_type: str,
    granularity: str,
    delivery_date: str,
) -> ProvincialRule:
    try:
        _date(delivery_date)
    except ValueError as exc:
        raise PowerRuleError("交付日无效，无法确认适用规则") from exc
    matches = [
        rule
        for rule in (validate_provincial_rule(asdict(item)) for item in rules)
        if rule.market == market
        and rule.participant_role == participant_role
        and rule.product == product
        and rule.point_type == point_type
        and rule.granularity == granularity
        and rule.applies_on(delivery_date)
    ]
    if not matches:
        raise PowerRuleError(
            "没有适用于该交付日和口径的已核验省级规则",
            code="RULE_UNVERIFIED",
            details=[
                {
                    "market": market,
                    "participant_role": participant_role,
                    "product": product,
                    "point_type": point_type,
                    "granularity": granularity,
                    "delivery_date": delivery_date,
                }
            ],
            hint="首版仅提供教学演示模型；未核验规则不得计算。",
        )
    if len(matches) > 1:
        raise PowerRuleError(
            "省级规则生效区间存在重叠，已停止计算",
            code="RULE_UNVERIFIED",
            details=[{"rule_versions": sorted(rule.rule_version for rule in matches)}],
            hint="请核对规则起止日和版本，按交付日只保留唯一生效规则。",
        )
    return matches[0]


PLUGINS = {js.MARKET: js}
QUERY_FIELDS = ("market", "participant_role", "product", "point_type", "granularity", "delivery_date")


def resolve_rule(**query):
    """只读本地注册表，不接受请求方自报的核验状态或条款。"""
    if any(not isinstance(query.get(k), str) or not query[k].strip() for k in QUERY_FIELDS):
        raise PowerRuleError("省级规则适用口径不完整")
    plugin = PLUGINS.get(query["market"])
    if plugin is None or plugin.STATUS != "verified":
        raise PowerRuleError("该市场尚无已核验的省级规则",
                             details=[{"market": query["market"],
                                       "status": plugin.STATUS if plugin else "unregistered"}])
    rules = [validate_provincial_rule(raw) for raw in plugin.VERIFIED_RULES]
    return asdict(select_applicable_rule(rules, **query))
