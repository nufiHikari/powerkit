"""按户计价，分别核算售电收入、批发成本、附加费、线损与偏差考核。"""

from __future__ import annotations

from decimal import Decimal, localcontext
from typing import Any

from powerkit.inputs import decimal_value as _dec
from powerkit.inputs import require_fields, text_value
from powerkit.models import PowerInputError, PowerLimitError, decimal_text, money_text
from powerkit.settings import MAX_TABLE_ROWS
from powerkit.settle.rule_pack import CUSTOM_RULE_NOTICE, CustomRulePack, validate_rule_pack

ZERO = Decimal(0)
PORTFOLIO_FIELDS = (
    "wholesale_prices",
    "accounts",
    "slot_periods",
    "rule_pack",
    "high_deviation_alert_ratio",
    "include_periods",
)
_CONTRACT_FIELDS = {
    "fixed_price": ("price_cny_mwh",),
    "tou_fixed": ("tou_prices",),
    "spot_passthrough": ("service_fee_cny_mwh",),
    "capped_spread": ("service_fee_cny_mwh", "floor_price_cny_mwh", "cap_price_cny_mwh"),
}


def _rate_curve(contract, wholesale, periods, account):
    """每个套餐只解析一次费率。"""
    if not isinstance(contract, dict):
        raise PowerInputError(f"客户 {account} 缺少 contract 配置", code="INVALID_PARAMS")
    kind = contract.get("type")
    if not isinstance(kind, str) or kind not in _CONTRACT_FIELDS:
        raise PowerInputError(f"客户 {account} 套餐类型无效", code="INVALID_PARAMS")
    require_fields(contract, ("type", *_CONTRACT_FIELDS[kind]), f"客户 {account} 的 {kind} 套餐")
    if kind == "fixed_price":
        rate = _dec(contract.get("price_cny_mwh"), f"{account}.price_cny_mwh")
        return [rate] * len(wholesale), 0
    if kind == "tou_fixed":
        raw = contract.get("tou_prices")
        if not isinstance(raw, dict) or set(periods) - raw.keys():
            raise PowerInputError(f"客户 {account} 分时套餐缺少对应时段电价", code="INVALID_PARAMS")
        rates = {period: _dec(raw[period], f"{account}.tou_prices.{period}") for period in set(periods)}
        return [rates[period] for period in periods], 0

    fee = _dec(contract.get("service_fee_cny_mwh"), f"{account}.service_fee_cny_mwh", default=ZERO)
    linked = [price + fee for price in wholesale]
    if kind == "spot_passthrough":
        return linked, 0
    floor = _dec(contract.get("floor_price_cny_mwh"), f"{account}.floor_price_cny_mwh")
    cap = _dec(contract.get("cap_price_cny_mwh"), f"{account}.cap_price_cny_mwh")
    if floor > cap:
        raise PowerInputError(f"客户 {account} 保底价不得高于封顶价", code="INVALID_PARAMS")
    rates = [min(cap, max(floor, price)) for price in linked]
    return rates, sum(before != after for before, after in zip(linked, rates, strict=True))


def _load(raw, n, field):
    if not isinstance(raw, list) or len(raw) != n:
        raise PowerInputError(f"{field} 长度必须等于 {n}", code="INVALID_PARAMS")
    values = [_dec(value, f"{field}[{slot}]") for slot, value in enumerate(raw)]
    if min(values) < 0:
        raise PowerInputError(f"{field} 工商业用电量不得为负", code="INVALID_PARAMS")
    return values


def _slot_excess(difference, plan, pack):
    return max(ZERO, difference - plan * pack.deviation_band_ratio)


def _period_rows(wholesale, periods, rates, actual, declared, pack, assumed):
    """保留逐时段原值，整期考核不倒摊，未申报不虚构零偏差。"""
    fees = pack.pass_through_unit_fee()
    rows = []
    for i, (wp, label, rate, q, plan) in enumerate(
        zip(wholesale, periods, rates, actual, declared, strict=True), 1
    ):
        revenue, purchase = q * rate, q * wp
        loss, pass_through = purchase * pack.line_loss_rate, q * fees
        difference = q - plan
        before = revenue - purchase - loss
        excess = penalty = None
        if pack.deviation_basis == "slot" and not assumed:
            excess = _slot_excess(abs(difference), plan, pack)
            penalty = excess * pack.deviation_penalty_cny_mwh
        rows.append(
            {
                "slot": i,
                "period_type": label,
                "actual_mwh": decimal_text(q),
                "declared_mwh": None if assumed else decimal_text(plan),
                "deviation_mwh": None if assumed else decimal_text(difference),
                "retail_price_cny_mwh": decimal_text(rate),
                "wholesale_price_cny_mwh": decimal_text(wp),
                "retail_energy_revenue_cny": decimal_text(revenue),
                "wholesale_energy_cost_cny": decimal_text(purchase),
                "line_loss_cost_cny": decimal_text(loss),
                "passthrough_fee_cny": decimal_text(pass_through),
                "total_revenue_cny": decimal_text(revenue + pass_through),
                "margin_before_penalty_cny": decimal_text(before),
                "excess_deviation_mwh": decimal_text(excess) if excess is not None else None,
                "deviation_penalty_cny": decimal_text(penalty) if penalty is not None else None,
                "gross_margin_cny": decimal_text(before - penalty) if penalty is not None else None,
            }
        )
    return rows


def _settle_account(account, account_id, wholesale, periods, pack, alert_threshold, include_periods):
    rates, hits = _rate_curve(account.get("contract"), wholesale, periods, account_id)
    actual = _load(account.get("actual_mwh"), len(wholesale), f"{account_id}.actual_mwh")
    assumed = account.get("declared_mwh") is None
    declared = (
        actual if assumed else _load(account["declared_mwh"], len(actual), f"{account_id}.declared_mwh")
    )
    quantity, declaration = sum(actual, ZERO), sum(declared, ZERO)
    energy = sum((q * rate for q, rate in zip(actual, rates, strict=True)), ZERO)
    purchase = sum((q * wp for q, wp in zip(actual, wholesale, strict=True)), ZERO)
    loss = purchase * pack.line_loss_rate
    passthrough = quantity * pack.pass_through_unit_fee()

    deviations = [abs(q - plan) for q, plan in zip(actual, declared, strict=True)]
    absolute = sum(deviations, ZERO)
    if pack.deviation_basis == "slot":
        deviation = absolute
        excess = sum(
            (_slot_excess(d, plan, pack) for d, plan in zip(deviations, declared, strict=True)), ZERO
        )
    else:
        deviation = abs(quantity - declaration)
        excess = _slot_excess(deviation, declaration, pack)
    ratio = deviation / declaration if declaration else (ZERO if not deviation else None)
    penalty = excess * pack.deviation_penalty_cny_mwh
    revenue, cost = energy + passthrough, purchase + loss + passthrough + penalty
    margin = revenue - cost
    raw_name = account.get("name")
    name = (
        account_id if raw_name is None else text_value(raw_name, f"客户 {account_id} 名称") or account_id
    )
    alerts = []

    def alert(kind, message):
        alerts.append({"account_id": account_id, "name": name, "type": kind, "message": message})

    if assumed:
        alert("missing_declaration", "缺少申报曲线，暂按实际电量代入，偏差考核未核实")
    if margin < 0:
        alert("negative_margin", f"毛利为负（{money_text(margin)} 元），请核查套餐定价及封顶风险")
    if ratio is None:
        alert("high_deviation", "申报为零且存在实际用电，无法计算相对偏差率")
    elif ratio > alert_threshold:
        alert("high_deviation", f"偏差率 {money_text(ratio * 100)}% 超过预警阈值")
    if hits:
        alert("collar_hit", f"有 {hits} 个时段触及保底或封顶价格")

    amounts = {
        "retail_energy_revenue_cny": energy,
        "passthrough_fee_cny": passthrough,
        "wholesale_energy_cost_cny": purchase,
        "line_loss_cost_cny": loss,
        "deviation_penalty_cny": penalty,
        "total_revenue_cny": revenue,
        "total_cost_cny": cost,
        "gross_margin_cny": margin,
    }
    result = {
        "account_id": account_id,
        "name": name,
        "contract_type": account["contract"]["type"],
        "actual_mwh": decimal_text(quantity),
        "declared_mwh": decimal_text(declaration),
        "declaration_assumed": assumed,
        "deviation_ratio": decimal_text(Decimal(money_text(ratio, 6))) if ratio is not None else None,
        "absolute_slot_deviation_mwh": decimal_text(absolute),
        "excess_deviation_mwh": decimal_text(excess),
        "worst_deviation_slot": deviations.index(max(deviations)) + 1 if absolute else None,
        "unit_margin_cny_mwh": money_text(margin / quantity) if quantity else None,
        "collar_hit_slots": hits,
        "risk_flags": [a["type"] for a in alerts],
        **{key: money_text(amount) for key, amount in amounts.items()},
    }
    if include_periods:
        result["periods"] = _period_rows(wholesale, periods, rates, actual, declared, pack, assumed)
    return result, amounts, alerts


def settle_retail_portfolio(
    wholesale_prices: list[Any],
    accounts: list[dict[str, Any]],
    *,
    slot_periods: list[str] | None = None,
    rule_pack: dict[str, Any] | CustomRulePack | None = None,
    high_deviation_alert_ratio: str | Decimal = "0.10",
    include_periods: bool = False,
) -> dict[str, Any]:
    """按户计费，汇总时先累加未舍入费用，再统一四舍五入到分。"""
    if not isinstance(wholesale_prices, list) or not wholesale_prices:
        raise PowerInputError("wholesale_prices 必须为非空电价列表", code="INVALID_PARAMS")
    if not isinstance(accounts, list) or not accounts:
        raise PowerInputError("accounts 必须为非空客户列表", code="INVALID_PARAMS")
    n = len(wholesale_prices)
    if n * len(accounts) > 2_000_000:
        raise PowerLimitError("单次核算不超过 200 万个客户时段")
    if not isinstance(include_periods, bool):
        raise PowerInputError("include_periods 须为布尔值", code="INVALID_PARAMS")
    if include_periods and n * len(accounts) > MAX_TABLE_ROWS:
        raise PowerLimitError("逐时段明细最多 15 万行，请分批核算或关闭明细")
    wholesale = [_dec(v, f"wholesale_prices[{i}]") for i, v in enumerate(wholesale_prices)]
    if slot_periods is None:
        slot_periods = ["flat"] * n
    if (
        not isinstance(slot_periods, list)
        or len(slot_periods) != n
        or not all(isinstance(p, str) and p.strip() for p in slot_periods)
    ):
        raise PowerInputError("slot_periods 必须为与批发价等长的时段名称数组", code="INVALID_PARAMS")
    periods = [text_value(p, "时段名称", limit=256) for p in slot_periods]
    pack = validate_rule_pack(rule_pack)
    threshold = _dec(high_deviation_alert_ratio, "high_deviation_alert_ratio")
    if threshold < 0:
        raise PowerInputError("偏差预警阈值不得为负", code="INVALID_PARAMS")
    seen, results, alerts, totals = set(), [], [], {}
    with localcontext() as ctx:
        ctx.prec = 144
        for idx, account in enumerate(accounts, 1):
            if not isinstance(account, dict):
                raise PowerInputError(f"第 {idx} 个客户须为对象", code="INVALID_PARAMS")
            raw_id = account.get("account_id")
            if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
                raise PowerInputError(f"第 {idx} 个客户编号无效", code="INVALID_PARAMS")
            account_id = text_value(str(raw_id), f"第 {idx} 个客户编号")
            if not account_id or account_id in seen:
                raise PowerInputError(f"客户编号缺失或重复 {account_id!r}", code="INVALID_PARAMS")
            seen.add(account_id)
            row, amounts, messages = _settle_account(
                account,
                account_id,
                wholesale,
                periods,
                pack,
                threshold,
                include_periods,
            )
            results.append(row)
            alerts.extend(messages)
            for key, amount in amounts.items():
                totals[key] = totals.get(key, ZERO) + amount
        quantity = sum(Decimal(a["actual_mwh"]) for a in results)
        declaration = sum(Decimal(a["declared_mwh"]) for a in results)

        def average(key):
            return money_text(totals[key] / quantity) if quantity else None

        def count(kind):
            return sum(kind in a["risk_flags"] for a in results)

        billed = sum(Decimal(a["total_revenue_cny"]) for a in results)
        return {
            "notice": CUSTOM_RULE_NOTICE,
            "rule_pack": pack.to_dict(),
            "summary": {
                "account_count": len(results),
                "slot_count": n,
                "total_actual_mwh": decimal_text(quantity),
                "total_declared_mwh": decimal_text(declaration),
                "avg_wholesale_price_cny_mwh": average("wholesale_energy_cost_cny"),
                "avg_retail_price_cny_mwh": average("retail_energy_revenue_cny"),
                "unit_margin_cny_mwh": average("gross_margin_cny"),
                "negative_margin_accounts": count("negative_margin"),
                "high_deviation_accounts": count("high_deviation"),
                "missing_declaration_accounts": count("missing_declaration"),
                "collar_hit_accounts": count("collar_hit"),
                "high_deviation_alert_ratio": decimal_text(threshold),
                "billed_total_cny": money_text(billed),
                "billing_rounding_diff_cny": money_text(
                    billed - Decimal(money_text(totals["total_revenue_cny"]))
                ),
                **{key: money_text(value) for key, value in totals.items()},
            },
            "accounts": results,
            "alerts": alerts,
        }


def portfolio_to_items(report):
    """客户应收按户取到分。代收代付计入应收，售电侧线损和考核不转嫁给客户。"""
    return [
        {
            "account_id": row["account_id"],
            "item_code": "retail_bill",
            "item_name": row["name"],
            "quantity_mwh": row["actual_mwh"],
            "amount_cny": row["total_revenue_cny"],
        }
        for row in report["accounts"]
    ]


def export_portfolio_xlsx(report: dict[str, Any]) -> bytes:
    from powerkit.settle.exports import portfolio_xlsx

    return portfolio_xlsx(report)


def export_portfolio_markdown(report: dict[str, Any]) -> str:
    from powerkit.settle.exports import portfolio_markdown

    return portfolio_markdown(report)
