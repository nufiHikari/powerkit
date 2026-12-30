"""CLI、浏览器和 HTTP 共用同一套对账来源选择与核算参数。"""

from __future__ import annotations

from powerkit.inputs import require_fields
from powerkit.models import PowerInputError
from powerkit.settle.portfolio import PORTFOLIO_FIELDS, portfolio_to_items, settle_retail_portfolio
from powerkit.settle.reconcile import reconcile_items, reconcile_run_with_statement

RECONCILE_OPTIONS = (
    "qty_tol",
    "price_tol",
    "amount_tol",
    "product_tol",
    "total_tol",
    "account_tol",
    "require_details",
    "top_n",
)
SOURCES = ("run_id", "expected_items", "portfolio")
RECONCILE_FIELDS = (*RECONCILE_OPTIONS, *SOURCES, "by_slot", "statement_items")


def calculate_portfolio(payload):
    if not isinstance(payload, dict):
        raise PowerInputError("组合输入须为对象", code="INVALID_PARAMS")
    require_fields(payload, PORTFOLIO_FIELDS, "组合参数")
    options = {"wholesale_prices": None, "accounts": None, **payload}
    return settle_retail_portfolio(**options)


def reconcile(service, payload):
    require_fields(payload, RECONCILE_FIELDS, "对账参数")
    statement = payload.get("statement_items")
    if not isinstance(statement, list):
        raise PowerInputError("statement_items 必须为数组", code="INVALID_PARAMS")
    if sum(k in payload for k in SOURCES) != 1:
        raise PowerInputError(
            "请提供且仅提供一种重算来源（run_id、expected_items、portfolio）", code="INVALID_PARAMS"
        )
    options = {k: payload[k] for k in RECONCILE_OPTIONS if k in payload}
    by_slot = payload.get("by_slot", False)
    if not isinstance(by_slot, bool) or (by_slot and "run_id" not in payload):
        raise PowerInputError("by_slot 须为布尔值，仅复盘快照支持按时段拆分", code="INVALID_PARAMS")
    if "run_id" in payload:
        run_id = payload["run_id"]
        if not isinstance(run_id, str) or not run_id.strip():
            raise PowerInputError("run_id 须为非空字符串", code="INVALID_PARAMS")
        return reconcile_run_with_statement(
            service.get_run(run_id.strip()),
            statement,
            by_slot=by_slot,
            **options,
        )
    if "portfolio" in payload:
        portfolio = calculate_portfolio(payload["portfolio"])
        result = reconcile_items(portfolio_to_items(portfolio), statement, **options)
        result["rule_pack"] = portfolio["rule_pack"]
        result["notice"] = "按户核对零售应收，包含代收代付费用。" + portfolio["notice"]
        result["portfolio_summary"] = portfolio["summary"]
        return result
    return reconcile_items(payload["expected_items"], statement, **options)
