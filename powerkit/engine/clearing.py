"""单小时双区域无损 NTC 教学出清。"""

from decimal import Decimal, localcontext

from .lab import NOTICE, number, require, result

BASE = {
    "load_a": 80,
    "load_b": 100,
    "wind_cap": 60,
    "line_cap": 30,
    "wind_bid": 0,
    "gas_bid": 600,
}
PRESETS = {
    "base": BASE,
    "open": dict(BASE, line_cap=120),
    "negative": dict(
        BASE, load_a=40, load_b=40, wind_cap=180, line_cap=120, wind_bid=-50
    ),
    "shortage": dict(BASE, load_b=220, line_cap=10),
}
FIELDS = (*BASE, "preset")
EPS = Decimal("0.001")


def _params(params):
    require(
        isinstance(params, dict) and not params.keys() - set(FIELDS), "出清参数无效"
    )
    name = params.get("preset", "base")
    require(isinstance(name, str) and name in PRESETS, "未知出清预设")
    p = {}
    for key, default in PRESETS[name].items():
        x = number(params.get(key, default), key)
        if key.endswith("_bid"):
            require(-1000 <= x < 10000, f"{key} 必须在 [-1000, 10000) 内")
        else:
            require(0 <= x <= 10000, f"{key} 必须在 [0, 10000] 内")
        p[key] = x
    return p


def _region(units, demand):
    cost = Decimal(0)
    dispatch = {}
    for name, cap, bid in units:
        dispatch[name] = output = min(demand, cap)
        cost += output * bid
        demand -= output
    return {"dispatch": dispatch, "shed": demand, "cost": cost + demand * 10000}


def _dispatch(p, a, b):
    fleet_a = sorted(
        [
            ("wind", p["wind_cap"], p["wind_bid"]),
            ("thermal", Decimal(120), Decimal(300)),
        ],
        key=lambda u: u[2],
    )
    fleet_b = [("gas", Decimal(160), p["gas_bid"])]
    lo, hi = max(-p["line_cap"], -a), min(p["line_cap"], b)
    # 两侧报价曲线的所有转折点，加上平坦最优区间可能包含的零潮流。
    flows = [lo, hi, Decimal(0), fleet_a[0][1] - a, p["wind_cap"] + 120 - a, b - 160]

    def evaluate(f):
        left, right = _region(fleet_a, a + f), _region(fleet_b, b - f)
        return {"A": left, "B": right, "flow": f, "cost": left["cost"] + right["cost"]}

    return min(
        (evaluate(f) for f in flows if lo <= f <= hi),
        key=lambda r: (r["cost"], abs(r["flow"])),
    )


def solve_market(params):
    p = _params(params)
    with localcontext() as ctx:
        ctx.prec = 64
        a, b = p["load_a"], p["load_b"]
        r = _dispatch(p, a, b)
        r["price_a"] = (_dispatch(p, a + EPS, b)["cost"] - r["cost"]) / EPS
        r["price_b"] = (_dispatch(p, a, b + EPS)["cost"] - r["cost"]) / EPS
        r["generation_cost"] = r["cost"] - 10000 * (r["A"]["shed"] + r["B"]["shed"])
        return result(dict(r, params=p, notice=NOTICE))


def export_pypsa_script(params) -> str:
    p = result(_params(params))
    return f"""# {NOTICE}。请在独立环境安装 pypsa 和 highspy。
import pypsa

n = pypsa.Network()
n.set_snapshots([0])
for zone in ("A", "B"):
    n.add("Bus", zone)
    n.add("Generator", zone + " shortage", bus=zone, p_nom=30000, marginal_cost=10000)
n.add("Load", "A load", bus="A", p_set={p["load_a"]})
n.add("Load", "B load", bus="B", p_set={p["load_b"]})
n.add("Generator", "wind", bus="A", p_nom={p["wind_cap"]}, marginal_cost={p["wind_bid"]})
n.add("Generator", "thermal", bus="A", p_nom=120, marginal_cost=300)
n.add("Generator", "gas", bus="B", p_nom=160, marginal_cost={p["gas_bid"]})
n.add("Link", "A-B", bus0="A", bus1="B", p_nom={p["line_cap"]}, p_min_pu=-1, efficiency=1)
status, condition = n.optimize(solver_name="highs")
if condition != "optimal":
    raise RuntimeError((status, condition))
print(n.generators_t.p, n.links_t.p0, n.buses_t.marginal_price, n.objective, sep="\\n")
# 拐点处对偶价可能不同于右侧增量价。
"""
