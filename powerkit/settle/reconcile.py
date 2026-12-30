"""结算单对账。金额按账单减系统取差，以未舍入的十进制差异判断容差。"""

from __future__ import annotations

from decimal import Decimal, localcontext
from heapq import nlargest
from itertools import groupby
from typing import Any

from powerkit.inputs import decimal_value, integer_value
from powerkit.models import PowerInputError, decimal_text, money_text
from powerkit.settle.statement import Line, index_items, load_statement_records

ZERO = Decimal(0)
NOTICE = "仅核对所提供的科目和字段，匹配结果不代表省级结算规则已经核验。"
REVIEW_ITEMS = (
    ("contract_energy", "中长期合约电能量费用", "q_contract", "p_contract", "contract_cost"),
    ("da_adjust_energy", "日前偏差调整电能量费用", "da_adjust_mwh", "p_da", "da_adjust_cost"),
    ("rt_deviation_energy", "实时偏差结算电能量费用", "rt_deviation_mwh", "p_rt", "rt_deviation_cost"),
)


def _text(value):
    return decimal_text(value) if value is not None else None


def _diff(a, b):
    return a - b if a is not None and b is not None else None


def _diagnose(exp, act, amount, qty_bad, price_bad):
    if exp.amount and act.amount == -exp.amount:
        return "sign_flip", "金额正负号完全反转，请核对购售方向或收付口径"
    if act.amount and exp.amount:
        ratio = abs(exp.amount / act.amount)
        if Decimal("990") <= ratio <= Decimal("1010"):
            return "scale_1000x", "系统值约为账单的 1000 倍，请核对 kWh 与 MWh 单位"
        if Decimal("0.00099") <= ratio <= Decimal("0.00101"):
            return "scale_0.001x", "账单值约为系统的 1000 倍，请核对 kWh 与 MWh 单位"
    if qty_bad and price_bad:
        return "mixed_qty_price", "电量和单价均超差，请分别核对计量数据和定价口径"
    if qty_bad:
        return "qty_driven", "电量超差，请核对计量数据和单位"
    if price_bad:
        return "price_driven", "单价超差，请核对价格点和定价口径"
    direction = "高于" if amount > 0 else "低于"
    return "amount_diff", f"账单{direction}系统 {decimal_text(abs(amount))} 元，请核对舍入或其他费用"


def _compare(exp: Line | None, act: Line | None, q_tol, p_tol, a_tol, require_details, product_tol):
    item = exp or act
    expected = exp.amount if exp else ZERO
    statement = act.amount if act else ZERO
    amount = statement - expected
    qty = _diff(act.qty, exp.qty) if exp and act else None
    price = _diff(act.price, exp.price) if exp and act else None
    qty_effect = price_effect = residual = None
    unchecked = []
    if act is None:
        status, diagnosis, hint = "missing_in_statement", "missing_item", "外部结算单缺少该科目"
    elif exp is None:
        status, diagnosis, hint = (
            "missing_in_expected",
            "extra_statement_item",
            "系统缺少该科目，请核查追退补或分摊费用",
        )
    else:
        if qty is None:
            unchecked.append("quantity_mwh")
        if price is None:
            unchecked.append("price_cny_mwh")
        if not unchecked:
            qty_effect = qty * exp.price
            price_effect = price * act.qty
            residual = amount - qty_effect - price_effect
        qty_bad = qty is not None and abs(qty) > q_tol
        price_bad = price is not None and abs(price) > p_tol
        if abs(amount) > a_tol or qty_bad or price_bad:
            status = "mismatch"
            diagnosis, hint = _diagnose(exp, act, amount, qty_bad, price_bad)
        elif require_details and unchecked:
            status, diagnosis, hint = (
                "mismatch",
                "incomplete_details",
                "严格核对要求双方均提供电量与单价",
            )
        elif amount == 0 and not qty and not price:
            status, diagnosis, hint = "matched", "exact", "已核字段一致"
        else:
            status, diagnosis, hint = "within_tolerance", "rounding", "差异在逐项容差范围内"
        if unchecked:
            names = "、".join("电量" if k == "quantity_mwh" else "单价" for k in unchecked)
            hint += f"，未核对{names}"
    # 跨表差额可能为零，但两张表可能带着同一个计算错误。附加费用不适用此检查。
    product_diffs = {}
    problems = []
    derived = []
    for key, label, line in (("expected", "系统", exp), ("statement", "账单", act)):
        if line and line.amount_derived:
            derived.append(label)
        if product_tol is not None:
            diff = line.product_diff if line else None
            product_diffs[f"{key}_product_diff_cny"] = _text(diff)
            if diff is not None and abs(diff) > product_tol:
                problems.append(f"{label}金额减量价乘积为 {decimal_text(diff)} 元")
    if problems:
        if status in ("matched", "within_tolerance"):
            status, diagnosis, hint = "mismatch", "product_mismatch", "量价验算超差"
        hint += "，" + "，".join(problems)
    if derived:
        hint += "，" + "和".join(derived) + "金额由量价计算"
    return {
        "item_code": item.code,
        "item_name": item.name,
        "account_id": item.account_id,
        "trade_date": item.trade_date,
        "slot": item.slot,
        "expected_row": exp.source_row if exp else None,
        "statement_row": act.source_row if act else None,
        "status": status,
        "diagnosis": diagnosis,
        "hint": hint,
        "unchecked_fields": unchecked,
        "product_mismatch": bool(problems),
        **product_diffs,
        "expected_qty": _text(exp.qty) if exp else None,
        "statement_qty": _text(act.qty) if act else None,
        "qty_diff": _text(qty),
        "expected_price": _text(exp.price) if exp else None,
        "statement_price": _text(act.price) if act else None,
        "price_diff": _text(price),
        "expected_amount": money_text(expected) if exp else None,
        "statement_amount": money_text(statement) if act else None,
        "expected_amount_raw": decimal_text(expected) if exp else None,
        "statement_amount_raw": decimal_text(statement) if act else None,
        "amount_diff": money_text(amount),
        "amount_diff_raw": decimal_text(amount),
        "qty_effect_cny": _text(qty_effect),
        "price_effect_cny": _text(price_effect),
        "residual_cny": _text(residual),
    }


def _account_totals(details, tolerance):
    """明细已按客户排序。分户合计使用源金额，避免先逐行舍入或跨户抵销。"""
    if tolerance is not None and any(not row["account_id"] for row in details):
        raise PowerInputError("设置分户容差时，双方每行均须提供客户编号", code="INVALID_PARAMS")
    if not any(row["account_id"] for row in details):
        return []
    totals = []
    for account, rows in groupby(details, key=lambda row: row["account_id"]):
        expected = statement = absolute = ZERO
        count = failures = partial = 0
        for row in rows:
            count += 1
            failures += row["status"] not in ("matched", "within_tolerance")
            partial += bool(row["unchecked_fields"])
            expected += Decimal(row["expected_amount_raw"] or 0)
            statement += Decimal(row["statement_amount_raw"] or 0)
            absolute += abs(Decimal(row["amount_diff_raw"]))
        net = statement - expected
        within = abs(net) <= tolerance if tolerance is not None else None
        totals.append(
            {
                "account_id": account,
                "total_items": count,
                "failed_items": failures,
                "partial_checks": partial,
                "within_tolerance": within,
                "passed": not failures and within is not False,
                "expected_total_cny": money_text(expected),
                "statement_total_cny": money_text(statement),
                "net_diff_raw": decimal_text(net),
                "abs_diff_total_raw": decimal_text(absolute),
            }
        )
    return totals


def reconcile_items(
    expected_items: list[dict[str, Any]],
    statement_items: list[dict[str, Any]],
    *,
    qty_tol: str | Decimal = "0.001",
    price_tol: str | Decimal = "0.01",
    amount_tol: str | Decimal = "0.01",
    product_tol: str | Decimal | None = None,
    total_tol: str | Decimal | None = None,
    account_tol: str | Decimal | None = None,
    require_details: bool = False,
    top_n: int = 20,
) -> dict[str, Any]:
    """按客户、交易日、时段及科目核对。仅有金额时明确列出未核字段。"""
    q_tol = decimal_value(qty_tol, "qty_tol")
    p_tol = decimal_value(price_tol, "price_tol")
    a_tol = decimal_value(amount_tol, "amount_tol")
    product_limit = decimal_value(product_tol, "product_tol") if product_tol is not None else None
    net_tol = decimal_value(total_tol, "total_tol") if total_tol is not None else None
    account_limit = decimal_value(account_tol, "account_tol") if account_tol is not None else None
    if min(q_tol, p_tol, a_tol, net_tol or ZERO, account_limit or ZERO, product_limit or ZERO) < 0:
        raise PowerInputError("容差不得为负数", code="INVALID_PARAMS")
    integer_value(top_n, "top_n")
    if not isinstance(require_details, bool):
        raise PowerInputError("require_details 须为布尔值", code="INVALID_PARAMS")
    with localcontext() as ctx:
        ctx.prec = 112
        expected = index_items(expected_items, "系统")
        statement = index_items(statement_items, "账单")
        if not expected and not statement:
            raise PowerInputError("两侧账单均为空，无法判定对账通过", code="INVALID_PARAMS")
        details = []
        counts = dict.fromkeys(
            ("matched", "within_tolerance", "mismatch", "missing_in_statement", "missing_in_expected"),
            0,
        )
        for key in sorted(expected.keys() | statement.keys()):
            row = _compare(
                expected.get(key),
                statement.get(key),
                q_tol,
                p_tol,
                a_tol,
                require_details,
                product_limit,
            )
            details.append(row)
            counts[row["status"]] += 1
        exp_total = sum((row.amount for row in expected.values()), ZERO)
        act_total = sum((row.amount for row in statement.values()), ZERO)
        net = act_total - exp_total
        absolute = sum((abs(Decimal(r["amount_diff_raw"])) for r in details), ZERO)
        passed_count = counts["matched"] + counts["within_tolerance"]
        total_ok = net_tol is None or abs(net) <= net_tol
        accounts = _account_totals(details, account_limit)
        failed_accounts = sum(r["within_tolerance"] is False for r in accounts)
        top = nlargest(
            top_n,
            (d for d in details if d["status"] != "matched"),
            key=lambda d: (d["status"] != "within_tolerance", abs(Decimal(d["amount_diff_raw"]))),
        )
        return {
            "notice": NOTICE,
            "summary": {
                "total_items": len(details),
                **counts,
                "match_rate": money_text(Decimal(passed_count) / len(details), 4),
                "expected_total_cny": money_text(exp_total),
                "statement_total_cny": money_text(act_total),
                "net_diff_cny": money_text(net),
                "abs_diff_total_cny": money_text(absolute),
                "net_diff_raw": decimal_text(net),
                "abs_diff_total_raw": decimal_text(absolute),
                "partial_checks": sum(bool(d["unchecked_fields"]) for d in details),
                "product_checked_lines": sum(
                    int(d["expected_product_diff_cny"] is not None)
                    + int(d["statement_product_diff_cny"] is not None)
                    for d in details
                )
                if product_limit is not None
                else 0,
                "product_mismatch_items": sum(d["product_mismatch"] for d in details),
                "require_details": require_details,
                "total_within_tolerance": total_ok if net_tol is not None else None,
                "accounts_over_tolerance": failed_accounts,
                "passed": passed_count == len(details) and total_ok and not failed_accounts,
                "tolerances": {
                    "qty_tol": _text(q_tol),
                    "price_tol": _text(p_tol),
                    "amount_tol": _text(a_tol),
                    "product_tol": _text(product_limit),
                    "total_tol": _text(net_tol),
                    "account_tol": _text(account_limit),
                },
            },
            "top_diffs": top,
            "items": details,
            "by_account": accounts,
        }


def run_snapshot_to_items(snapshot: dict[str, Any], *, by_slot: bool = False) -> list[dict[str, Any]]:
    """复盘快照可按日汇总，或拆成每时段的合约、日前及实时费用。"""
    if not isinstance(snapshot, dict) or snapshot.get("operation") != "review":
        raise PowerInputError("仅支持 review 复盘快照", code="WRONG_KIND")
    if not isinstance(by_slot, bool):
        raise PowerInputError("by_slot 须为布尔值", code="INVALID_PARAMS")
    try:
        result = snapshot["result"]
        source = result["slots"] if by_slot else [result["summary"]]
        return [
            {
                "item_code": code,
                "item_name": name,
                "quantity_mwh": row[qty],
                "amount_cny": row[amount],
                "price_cny_mwh": row[price] if by_slot else None,
                "slot": row["slot"] if by_slot else None,
                **({"_source_row": row["source_rows"][0]} if by_slot and row.get("source_rows") else {}),
            }
            for row in source
            for code, name, qty, price, amount in REVIEW_ITEMS
        ]
    except (KeyError, TypeError, IndexError) as exc:
        raise PowerInputError("复盘快照缺少结算明细字段", code="INVALID_PARAMS") from exc


def reconcile_run_with_statement(
    snapshot: dict[str, Any],
    statement_items: list[dict[str, Any]],
    *,
    by_slot: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    expected = run_snapshot_to_items(snapshot, by_slot=by_slot)
    if not isinstance(statement_items, list):
        raise PowerInputError("账单必须为数组", code="INVALID_PARAMS")
    if any(
        isinstance(r, dict)
        and any(r.get(k) for k in ("trade_date", "delivery_date", "交易日", "交割日", "日期"))
        for r in statement_items
    ):
        for row in expected:
            row["trade_date"] = snapshot.get("delivery_date")
    result = reconcile_items(expected, statement_items, **kwargs)
    for key in ("run_id", "market", "delivery_date", "model_id", "is_simulation", "source_kind"):
        result[key] = snapshot.get(key)
    result["by_slot"] = by_slot
    result["notice"] = f"使用教学复盘快照，未核验省级结算。{NOTICE}"
    return result


def export_reconciliation_xlsx(report: dict[str, Any]) -> bytes:
    from powerkit.settle.exports import reconciliation_xlsx

    return reconciliation_xlsx(report)


def export_reconciliation_markdown(report: dict[str, Any]) -> str:
    from powerkit.settle.exports import reconciliation_markdown

    return reconciliation_markdown(report)


__all__ = [
    "export_reconciliation_markdown",
    "export_reconciliation_xlsx",
    "load_statement_records",
    "reconcile_items",
    "reconcile_run_with_statement",
    "run_snapshot_to_items",
]
