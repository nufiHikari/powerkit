from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from powerkit.ingest import gridcheck, standard
from powerkit.ingest.mapping import ALIASES

GRID = "gridcheck_v1"
SCHEMAS = {k: list(standard.columns_for(k)) for k in ("review_v1", "plan_v1")}
SCHEMAS[GRID] = list(gridcheck.GRIDCHECK_COLUMNS)
NAMES = {
    "general": "通用表格",
    "review_v1": "交易复盘",
    "plan_v1": "日前比较",
    GRID: "节点量价检查",
}
ALIASES_BY_FIELD = dict(zip(SCHEMAS[GRID], ALIASES.values()))
ALIASES_BY_FIELD.update(
    slot=(*ALIASES["slot"], "timestamp", "时间戳"),
    q_contract=["合约电量", "合同电量"],
    p_contract=["合约电价", "合同电价"],
    q_da=["日前电量"],
    p_da=["日前电价"],
    q_actual=["实际电量"],
    p_rt=["实时电价"],
    q_forecast=["预测电量"],
    q_da_a=["方案A"],
    q_da_b=["方案B"],
    p_da_est=["预测日前电价"],
    p_rt_est=["预测实时电价"],
)

Fill = Literal["keep", "linear", "ffill", "bfill", "mean", "median", "constant", "drop"]


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    preset: Literal["general", "review_v1", "plan_v1", "gridcheck_v1", "gridcheck"] = (
        "general"
    )
    interval: Literal[15, 60] = 15
    label: Literal["start", "end", "index"] = "end"
    mapping: dict[str, str] = {}
    trim: bool = True
    empty: bool = True
    totals: bool = True
    numbers: bool = True
    dedup: Literal["none", "exact", "first", "last", "mean", "median"] = "exact"
    reindex: bool = True
    fill: Fill = "keep"
    fills: dict[str, Fill] = {}
    constant: Decimal = Field(default=Decimal(0), max_digits=20, decimal_places=8)
    outlier: Literal["none", "iqr", "zscore", "bounds"] = "iqr"
    action: Literal["mark", "clip", "linear", "drop"] = "mark"
    lower: Decimal | None = Field(default=None, max_digits=20, decimal_places=8)
    upper: Decimal | None = Field(default=None, max_digits=20, decimal_places=8)
    units: dict[str, Literal["kWh", "kW", "MW", "元/kWh"]] = {}
    numeric: list[str] = []
    derive: bool = False
    keys: list[str] = []


def suggest(headers):
    return {
        kind: {
            key: next(
                (v for v in (key, *ALIASES_BY_FIELD.get(key, ())) if v in headers), ""
            )
            for key in cols
        }
        for kind, cols in SCHEMAS.items()
    }
