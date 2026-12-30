"""power-sim：独立教学与仿真子包门面。

包含双区域出清实验室与 P6 多节点 96 点三阶段电力交易教学仿真。
业务核心模块（power_intel / power_quant / power_settle）不得反向依赖本包。
"""

from powerkit.engine import clearing, simulation
from powerkit.sim_scenarios import get_scenario, list_scenarios
from powerkit.sim_service import SimulationService

__all__ = [
    "SimulationService",
    "clearing",
    "get_scenario",
    "list_scenarios",
    "simulation",
]
