"""离散内部能量调度。三种计划统一按实现价格结算现金流。"""

from array import array
from collections import deque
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
    """每时段两次滑窗最大值。等收益时先取低吞吐量，再取较低前态。"""
    # 从 i 充至 j 的得分 = (score[i] - i * buy) + j * buy。
    # 括号内与 j 无关，充、放电各维护一个单调队列，避免枚举每对状态。
    scores = [(0, 0)]
    parents = []
    window = max(1, len(prices) // 3)
    if fixed:
        rates = [
            (1 if t < window else -2, 1 if t >= len(prices) - window else -2) for t in range(len(prices))
        ]
    else:
        # 统一十进制量纲后用整数比较路径得分，避免逐状态做小数乘法和累计舍入。
        values = [(-price * charge, (price - wear) * discharge) for price in prices]
        shift = -min(value.as_tuple().exponent for pair in values for value in pair)
        rates = [(int(buy.scaleb(shift)), int(sell.scaleb(shift))) for buy, sell in values]
    low = high = start
    for buy, sell in rates:
        left, right = max(0, low - down), min(last, high + up)
        nxt = []
        prev = array("I", [0]) * (right - left + 1)
        buys, sells = deque(), deque()
        next_sell = low
        for j in range(left, right + 1):
            if low <= j <= high:
                score, penalty = scores[j - low]
                entry = (score - j * buy, penalty + j, -j)
                while buys and buys[-1] < entry:
                    buys.pop()
                buys.append(entry)
            while buys and -buys[0][2] < j - up:
                buys.popleft()

            while next_sell <= min(high, j + down):
                i = next_sell
                score, penalty = scores[i - low]
                entry = (score + i * sell, penalty - i, -i)
                while sells and sells[-1] < entry:
                    sells.pop()
                sells.append(entry)
                next_sell += 1
            while sells and -sells[0][2] < j:
                sells.popleft()

            best = None
            if buys:
                score, penalty, neg_i = buys[0]
                best = (score + j * buy, penalty - j, neg_i)
            if sells:
                score, penalty, neg_i = sells[0]
                candidate = (score - j * sell, penalty + j, neg_i)
                if best is None or candidate > best:
                    best = candidate
            nxt.append(best[:2])
            prev[j - left] = -best[2]
        parents.append((left, prev))
        low, high, scores = left, right, nxt
    require(low <= end <= high, "无法到达指定终态", "INFEASIBLE_STORAGE")
    path = [end]
    for left, prev in reversed(parents):
        path.append(prev[path[-1] - left])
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


def dispatch_storage(prices, forecast, p, terminal, *, fixed_cache=None):
    """对已解析的 Decimal 序列调度。保留原始精度，供经济性测算直接使用。"""
    require(1 <= len(prices) <= 1440, "prices 需要 1 至 1440 个电价")
    require(len(forecast) == len(prices), "预测与实现价格长度必须相同")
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
        up = min(last, int((limit * ec) // step))
        down = min(last, int(limit // (step * ed)))
        require(
            len(prices) * (last + 1) <= 500000,
            "离散网格过大，请增大能量步长",
            "LIMIT_EXCEEDED",
        )
        require(
            start - len(prices) * down <= end <= start + len(prices) * up,
            "无法到达指定终态",
            "INFEASIBLE_STORAGE",
        )
        args = (start, end, last, up, down, step, step * ed * ec, p["wear_cost"])
        # 固定窗口计划与电价无关，只在同一次多日测算中复用。
        cache_key = (len(prices), start, end, last, up, down)
        fixed = fixed_cache.get(cache_key) if fixed_cache is not None else None
        if fixed is None:
            fixed = _plan(prices, *args, fixed=True)
            if fixed_cache is not None:
                fixed_cache[cache_key] = fixed
        hindsight = _plan(prices, *args)
        planned = hindsight if forecast == prices else _plan(forecast, *args)
        return {
            "fixed_window": _evaluate(fixed, prices, p),
            "ex_ante_plan": _evaluate(planned, prices, p),
            "hindsight_upper_bound": _evaluate(hindsight, prices, p),
        }


def simulate_storage(params):
    require(isinstance(params, dict) and not params.keys() - set(FIELDS), "储能参数无效")
    raw = params.get("prices")
    require(isinstance(raw, list) and 1 <= len(raw) <= 1440, "prices 需要 1 至 1440 个电价")
    forecast = params.get("forecast_prices", [0] * len(raw))
    require(
        isinstance(forecast, list) and len(forecast) == len(raw),
        "预测与实现价格长度必须相同",
    )
    prices = [number(x, "prices") for x in raw]
    forecast = [number(x, "forecast_prices") for x in forecast]
    p = {k: number(params.get(k, v), k) for k, v in DEFAULTS.items()}
    terminal = number(params.get("terminal_mwh", p["initial_mwh"]), "terminal_mwh")
    return result(
        {
            "notice": NOTICE,
            "energy_step_mwh": p["energy_step_mwh"],
            "params": dict(p, terminal_mwh=terminal),
            "forecast_prices": forecast,
            "strategies": dispatch_storage(prices, forecast, p, terminal),
        }
    )
