"""本地自定义费用参数，只能用于未核验的试算。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from decimal import Decimal
from typing import Any

from powerkit.inputs import decimal_value, require_fields, text_value
from powerkit.models import PowerInputError

CUSTOM_RULE_NOTICE = (
    "当前使用本地自定义结算参数包（status=custom_unverified），未经官方规则与脱敏账单正式核验，"
    "仅用于内部试算与对账排查。"
)


@dataclass(frozen=True)
class CustomRulePack:
    pack_id: str
    market: str
    version: str
    td_tariff_cny_mwh: Decimal = Decimal(0)
    line_loss_rate: Decimal = Decimal(0)
    gov_funds_cny_mwh: Decimal = Decimal(0)
    ancillary_fee_cny_mwh: Decimal = Decimal(0)
    deviation_band_ratio: Decimal = Decimal("0.05")
    deviation_penalty_cny_mwh: Decimal = Decimal(0)
    status: str = "custom_unverified"
    description: str = ""
    deviation_basis: str = "aggregate"

    def __post_init__(self):
        if self.status != "custom_unverified":
            raise PowerInputError("自定义规则包只能使用 custom_unverified 状态", code="INVALID_PARAMS")
        for name in ("pack_id", "market", "version"):
            value = getattr(self, name)
            object.__setattr__(self, name, text_value(value, f"规则包 {name}", required=True))
        object.__setattr__(
            self, "description", text_value(self.description, "规则包 description", limit=4096)
        )
        for spec in fields(self):
            if isinstance(spec.default, Decimal):
                number = decimal_value(getattr(self, spec.name), spec.name)
                if number < 0:
                    raise PowerInputError(f"{spec.name} 不得为负", code="INVALID_PARAMS")
                object.__setattr__(self, spec.name, number)
        if self.line_loss_rate >= 1 or self.deviation_band_ratio > 1:
            raise PowerInputError("线损率须小于 1，偏差带比例不得超过 1", code="INVALID_PARAMS")
        if self.deviation_basis not in ("aggregate", "slot"):
            raise PowerInputError("deviation_basis 仅支持 aggregate 或 slot", code="INVALID_PARAMS")

    def pass_through_unit_fee(self) -> Decimal:
        return self.td_tariff_cny_mwh + self.gov_funds_cny_mwh + self.ancillary_fee_cny_mwh

    def to_dict(self) -> dict[str, Any]:
        return {
            k: (format(v, "f") if isinstance(v, Decimal) else v) for k, v in asdict(self).items()
        } | {"notice": CUSTOM_RULE_NOTICE}


def validate_rule_pack(raw: dict[str, Any] | CustomRulePack | None) -> CustomRulePack:
    if raw is None:
        return CustomRulePack(
            pack_id="default_energy_only",
            market="CUSTOM",
            version="0.1.0",
            description="仅电能量口径，无额外输配/线损/基金/辅助服务/偏差考核",
        )
    if isinstance(raw, CustomRulePack):
        return raw
    if not isinstance(raw, dict):
        raise PowerInputError("rule_pack 必须为 JSON 对象", code="INVALID_PARAMS")
    allowed = {spec.name for spec in fields(CustomRulePack)}
    require_fields(raw, allowed | {"notice"}, "规则包")
    if "pack_id" not in raw or "market" not in raw:
        raise PowerInputError("规则包缺少必填字段 pack_id 或 market", code="INVALID_PARAMS")
    data = {k: v for k, v in raw.items() if k in allowed}
    data.setdefault("version", "1.0.0")
    return CustomRulePack(**data)
