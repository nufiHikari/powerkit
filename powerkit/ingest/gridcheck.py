"""GridCheck 兼容 CSV 表头与字段约定。"""

from __future__ import annotations

GRIDCHECK_COLUMNS = ("交易日期", "时段", "节点", "平均负荷", "结算价格")
GRIDCHECK_DATE_FIELD = "交易日期"
GRIDCHECK_SLOT_FIELD = "时段"
GRIDCHECK_NODE_FIELD = "节点"
GRIDCHECK_Q_FIELD = "平均负荷"
GRIDCHECK_P_FIELD = "结算价格"
GRIDCHECK_PRICE_POINT = "by_node"
GRIDCHECK_MODEL_ID = "energy_check_v1"
