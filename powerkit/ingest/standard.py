"""review_v1 / plan_v1 标准 CSV 表头与字段分组。"""

from __future__ import annotations

REVIEW_COLUMNS = (
    "slot",
    "q_contract",
    "p_contract",
    "q_da",
    "p_da",
    "q_actual",
    "p_rt",
)
REVIEW_Q_FIELDS = ("q_contract", "q_da", "q_actual")
REVIEW_P_FIELDS = ("p_contract", "p_da", "p_rt")

PLAN_COLUMNS = (
    "slot",
    "q_contract",
    "p_contract",
    "q_forecast",
    "q_da_a",
    "q_da_b",
    "p_da_est",
    "p_rt_est",
)
PLAN_Q_FIELDS = ("q_contract", "q_forecast", "q_da_a", "q_da_b")
PLAN_P_FIELDS = ("p_contract", "p_da_est", "p_rt_est")


def columns_for(kind: str) -> tuple[str, ...]:
    if kind == "review_v1":
        return REVIEW_COLUMNS
    if kind == "plan_v1":
        return PLAN_COLUMNS
    raise ValueError(f"未知标准数据类型：{kind}")


def fields_for(kind: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if kind == "review_v1":
        return REVIEW_Q_FIELDS, REVIEW_P_FIELDS
    if kind == "plan_v1":
        return PLAN_Q_FIELDS, PLAN_P_FIELDS
    raise ValueError(f"未知标准数据类型：{kind}")
