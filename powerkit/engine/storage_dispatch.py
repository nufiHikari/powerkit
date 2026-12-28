"""离散内部能量调度。三种计划统一按实现价格结算现金流。"""

from decimal import Decimal, localcontext

from .lab import NOTICE, number, require, result

DEFAULTS = {
    "power_mw": 1,
    "energy_min_mwh": 0,
    "energy_max_mwh": 1,
    "initial_mwh": 0,
    "energy_step_mwh": "0.1",
    "eta_c": 1,
    "eta_d": 1,
    "dt_hours": 1,
    "wear_cost": 0,
}
FIELDS = (*DEFAULTS, "prices", "forecast_prices", "terminal_mwh")
ZERO = Decimal(0)


def _plan(prices, start, end, last, up, down, charge, discharge, wear, fixed=False):
    # 目标乘以 eta_c 后无除法。并列时选内部能量吞吐量更小的路径。
    scores = {start: (ZERO, 0)}
    parents = []
    window = max(1, len(prices) // 3)
    for t, price in enumerate(prices):
        if fixed:
            # 固定窗口内尽量充放，窗口外优先闲置，保留终态约束。
            buy = 1 if t < window else -2
            sell = 1 if t >= len(prices) - window else -2
        else:
            buy, sell = -price * charge, (price - wear) * discharge
        nxt, prev = {}, {}
        for i, (score, penalty) in scores.items():
            for j in range(max(0, i - down), min(last, i + up) + 1):
                k = abs(j - i)
                candidate = (score + k * (buy if j > i else sell), penalty - k)
                if j not in nxt or candidate > nxt[j]:
                    nxt[j], prev[j] = candidate, i
        parents.append(prev)
        scores = nxt
    require(end in scores, "无法到达指定终态", "INFEASIBLE_STORAGE")
    path = [end]
    for prev in reversed(parents):
        path.append(prev[path[-1]])
    return path[::-1]


def _evaluate(path, prices, p):
    dt, step = p["dt_hours"], p["energy_step_mwh"]
    rows = []
    for i, j, price in zip(path, path[1:], prices):
        delta = step * (j - i)
        buy = max(ZERO, delta) / p["eta_c"]
        sell = max(ZERO, -delta) * p["eta_d"]
        rows.append(
            {
                "price": price,
                "charge_mw": buy / dt,
                "discharge_mw": sell / dt,
                "soc_mwh": p["energy_min_mwh"] + j * step,
                "loss_mwh": buy - sell - delta,
                "cash_flow": (sell - buy) * price - sell * p["wear_cost"],
            }
        )
    return {
        "periods": rows,
        "net_revenue": sum(r["cash_flow"] for r in rows),
        "loss_mwh": sum(r["loss_mwh"] for r in rows),
    }


def simulate_storage(params):
    require(
        isinstance(params, dict) and not params.keys() - set(FIELDS), "储能参数无效"
    )
    raw = params.get("prices")
    require(
        isinstance(raw, list) and 1 <= len(raw) <= 1440, "prices 需要 1 至 1440 个电价"
    )
    forecast = params.get("forecast_prices", [0] * len(raw))
    require(
        isinstance(forecast, list) and len(forecast) == len(raw),
        "预测与实现价格长度必须相同",
    )
    prices = [number(x, "prices") for x in raw]
    forecast = [number(x, "forecast_prices") for x in forecast]
    p = {k: number(params.get(k, v), k) for k, v in DEFAULTS.items()}
    terminal = number(params.get("terminal_mwh", p["initial_mwh"]), "terminal_mwh")
    low, high, step = p["energy_min_mwh"], p["energy_max_mwh"], p["energy_step_mwh"]
    ec, ed = p["eta_c"], p["eta_d"]
    require(0 < ec <= 1 and 0 < ed <= 1, "充放效率必须在 (0, 1] 内")
    require(
        step > 0 and p["dt_hours"] > 0 and p["power_mw"] >= 0 and p["wear_cost"] >= 0,
        "步长与时长须为正，功率与磨损成本不得为负",
    )
    require(0 <= low <= p["initial_mwh"] <= high, "初始能量超出范围")
    with localcontext() as ctx:
        ctx.prec = 64
        require((p["initial_mwh"] - low) % step == 0, "初始能量必须在网格上")
        require(
            low <= terminal <= high and (terminal - low) % step == 0,
            "终态不在可行网格内",
            "INFEASIBLE_STORAGE",
        )
        last = int((high - low) // step)
        start = int((p["initial_mwh"] - low) // step)
        end = int((terminal - low) // step)
        limit = p["power_mw"] * p["dt_hours"]
        up = int((limit * ec) // step)
        down = int(limit // (step * ed))
        states = last + 1
        require(
            len(raw) * states <= 500000
            and len(raw) * states * min(states, up + down + 1) <= 3000000,
            "离散网格过大，请增大能量步长",
            "LIMIT_EXCEEDED",
        )
        args = (start, end, last, up, down, step, step * ed * ec, p["wear_cost"])
        plans = {
            "fixed_window": _plan(prices, *args, fixed=True),
            "ex_ante_plan": _plan(forecast, *args),
            "hindsight_upper_bound": _plan(prices, *args),
        }
        return result(
            {
                "notice": NOTICE,
                "energy_step_mwh": step,
                "params": dict(p, terminal_mwh=terminal),
                "forecast_prices": forecast,
                "strategies": {
                    k: _evaluate(path, prices, p) for k, path in plans.items()
                },
            }
        )
