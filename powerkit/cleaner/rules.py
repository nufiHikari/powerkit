import re
from collections import defaultdict
from decimal import Decimal as D, localcontext
from statistics import mean, median, pstdev, quantiles

from powerkit.ingest.mapping import parse_date, parse_period
from powerkit.models import PowerLimitError, decimal_text

from .presets import GRID, SCHEMAS
from .profiler import norm

NULLS = {"-", "--", "N/A", "NA", "#N/A", "#REF!", "#DIV/0!", "#VALUE!", "[公式未计算]"}
NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


def num(v):
    if len(v) <= 32 and NUMBER.fullmatch(v):
        return D(v.replace(",", ""))


def fmt(v):
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, v.adjusted() + 8)
        return decimal_text(round(v, 6))


def limits(vals, c):
    if c.outlier == "bounds":
        if c.lower is None or c.upper is None or c.lower > c.upper:
            raise ValueError("请填写有效的上下限")
        return c.lower, c.upper
    if len(vals) < 4 or c.outlier == "none":
        return None
    if c.outlier == "iqr":
        a, _, b = quantiles(vals, method="inclusive")
        d = (b - a) * D("1.5")
        return a - d, b + d
    m = mean(vals)
    d = 3 * pstdev(vals)
    return m - d, m + d


def clean(info, records, c, meta):
    audit = []

    def log(rule, i, col="", before="", after=""):
        audit.append([rule, i, col, before, after])

    grid = c.preset == GRID
    power = c.preset != "general"
    cols = info["headers"][:]
    if power:
        cols = SCHEMAS[c.preset][:]
        mapping = {**info["mapping"][c.preset], **c.mapping}
        if (
            set(mapping) != set(cols)
            or len(set(mapping.values())) != len(cols)
            or not set(mapping.values()) <= set(info["headers"])
        ):
            raise ValueError("请逐列指定不重复的字段映射")
        for k, v in mapping.items():
            if k != v:
                log("映射", info["header"], k, v, k)
        for k in info["headers"]:
            if k not in mapping.values():
                log("未输出列", info["header"], k, k)
    else:
        mapping = {k: k for k in cols}
    slot = "时段" if grid else "slot"
    n = 1440 // c.interval
    groups = defaultdict(list)
    fields = (
        cols[3 if grid else 1 :]
        if power
        else list(dict.fromkeys([*c.numeric, *c.units, *c.fills]))
    )
    if not {*fields, *c.keys, *c.fills, *c.units} <= set(cols) or not set(
        c.units.keys() | c.fills.keys()
    ) <= set(fields):
        raise ValueError("规则引用了未知列或非数值字段")
    if not power and not fields:
        fields = [
            k
            for k in cols
            if any(num(norm(r[k])) is not None for _, r in records)
            and all(
                not norm(r[k]) or norm(r[k]) in NULLS or num(norm(r[k])) is not None
                for _, r in records
            )
        ]
    factors = {
        "kWh": D(".001"),
        "MW": D(c.interval) / 60,
        "kW": D(c.interval) / 60000,
        "元/kWh": D(1000),
    }
    dates = set()
    for i, raw in records:
        if c.empty and not any(map(norm, raw.values())):
            log("删除空行", i)
            continue
        if c.totals and norm(next(iter(raw.values()))) in ("合计", "总计", "小计"):
            log("删除汇总", i, "", str(raw))
            continue
        row = {}
        for k in cols:
            old = raw[mapping[k]]
            v = norm(old) if c.trim else old
            if c.numbers and v in NULLS:
                v = ""
            if k in fields and v:
                unit = c.units.get(k)
                if c.numbers:
                    v = re.sub(r"^[¥￥$]\s*", "", v)
                    if unit:
                        v = v.removesuffix(unit).strip()
                    elif power:
                        v = v.removesuffix(
                            "元/MWh"
                            if k.startswith("p_") or k == "结算价格"
                            else "MW"
                            if grid
                            else "MWh"
                        ).strip()
                    if num(v) is not None:
                        v = v.replace(",", "")
                if unit:
                    if grid or (power and (k.startswith("p_") != (unit == "元/kWh"))):
                        raise ValueError("换算单位与目标列不匹配")
                    if num(v) is None:
                        raise ValueError(f"第 {i} 行 {k} 无法换算")
                    with localcontext() as ctx:
                        ctx.prec = 40  # 32 input digits plus unit conversion
                        v = fmt(num(v) * factors[unit])
                if (
                    (k.startswith("p_") or "价" in k)
                    and num(v) is not None
                    and num(v) < 0
                ):
                    log("负电价提示", i, k, v, v)
            row[k] = v
            if old != v:
                log("格式或换算", i, k, old, v)
        group = ()
        if power:
            t = row[slot]
            if grid:
                day = parse_date(row["交易日期"].removesuffix(" 00:00:00")).isoformat()
                if day != row["交易日期"]:
                    log("日期", i, "交易日期", row["交易日期"], day)
                row["交易日期"] = day
                group = (day, row["节点"])
            else:
                for key in ("交易日期", "日期", "date", "delivery_date"):
                    if key in raw:
                        dates.add(
                            parse_date(
                                norm(raw[key]).removesuffix(" 00:00:00")
                            ).isoformat()
                        )
            if re.match(r"^\d{4}[-/]\d\d[-/]\d\d[T ]", t):
                day = parse_date(t[:10]).isoformat()
                if grid and day != group[0]:
                    raise ValueError("时间戳与交易日不一致")
                dates.add(day)
                t = t[11:]
            try:
                idx = parse_period(t, c.label, c.interval)
            except ValueError as e:
                raise ValueError(f"第 {i} 行时段错误，{e}") from e
            mins = idx * c.interval
            label = f"{mins // 60:02}:{mins % 60:02}" if grid else str(idx)
            if label != row[slot]:
                log("时段", i, slot, row[slot], label)
            row[slot] = label
        else:
            for k in ("日期", "交易日期", "delivery_date", "date"):
                if row.get(k):
                    try:
                        day = parse_date(row[k].removesuffix(" 00:00:00")).isoformat()
                    except ValueError:
                        log("日期格式异常", i, k, row[k], row[k])
                    else:
                        if day != row[k]:
                            log("日期", i, k, row[k], day)
                        row[k] = day
            group = tuple(
                row[k]
                for k in (
                    "日期",
                    "交易日期",
                    "delivery_date",
                    "date",
                    "节点",
                    "series_id",
                    "node",
                )
                if k in row
            )
            idx = i
            if not c.keys and c.dedup not in ("exact", "none"):
                raise ValueError("通用表按键去重需指定 keys")
        groups[group].append((idx, i, row))
    if not grid and (
        len(dates) > 1
        or dates
        and meta.get("delivery_date")
        and meta["delivery_date"] not in dates
    ):
        raise ValueError("请按单一交付日清洗并核对元数据")
    if power and len(groups) * n > 50000:
        raise PowerLimitError("补齐后的表格过大")
    output = []
    gaps = []
    for group, items in groups.items():
        buckets = defaultdict(list)
        for idx, i, row in items:
            key = idx if power else tuple(row[k] for k in c.keys)
            if c.dedup == "exact":
                key = tuple(row.values())
            if c.dedup == "none":
                key = i
            buckets[key].append((idx, i, row))
        rows = []
        for bucket in buckets.values():
            chosen = bucket[-1] if c.dedup == "last" else bucket[0]
            idx, i, row = chosen
            if len(bucket) > 1 and c.dedup in ("mean", "median"):
                for k in fields:
                    if k in c.keys:
                        continue
                    vals = [num(x[k]) for _, _, x in bucket if x[k]]
                    if None in vals:
                        raise ValueError(f"{k} 含非数值，无法聚合")
                    if vals:
                        new = fmt((mean if c.dedup == "mean" else median)(vals))
                        if new != row[k]:
                            log("聚合", i, k, row[k], new)
                        row[k] = new
            for item in bucket:
                if item is not chosen:
                    log("去重", item[1], "", str(item[2]), i)
            rows.append(chosen)
        if power:
            present = {x[0] for x in rows}
            if len(present) != len(rows):
                log("时段冲突", " / ".join(group) or "全日")
            for j in range(1, n + 1):
                if j in present:
                    continue
                gaps.append([*group, j])
                if not c.reindex:
                    continue
                m = j * c.interval
                r = dict.fromkeys(cols, "")
                if grid:
                    r.update(
                        交易日期=group[0],
                        节点=group[1],
                        时段=f"{m // 60:02}:{m % 60:02}",
                    )
                else:
                    r[slot] = str(j)
                ident = " / ".join((*group, f"时段 {j}"))
                log("补齐", ident)
                rows.append((j, ident, r))
            rows.sort(key=lambda x: x[0])
        dropped = set()
        interpolations = {}
        for k in fields:
            vals = [num(r[k]) for _, _, r in rows]
            bounds = limits([v for v in vals if v is not None], c)
            interpolate = set()
            for j, (_, i, r) in enumerate(rows):
                v = vals[j]
                if v is None or not bounds or bounds[0] <= v <= bounds[1]:
                    continue
                old = r[k]
                if c.action == "clip":
                    vals[j] = min(max(v, bounds[0]), bounds[1])
                    r[k] = fmt(vals[j])
                elif c.action == "linear":
                    interpolate.add(j)
                    vals[j] = None
                    r[k] = ""
                elif c.action == "drop":
                    dropped.add(j)
                log("异常值", i, k, old, r[k])
            interpolations[k] = interpolate
            if c.fills.get(k, c.fill) == "drop":
                dropped.update(
                    j for j, (_, _, r) in enumerate(rows)
                    if not r[k] and j not in interpolate
                )

        # Resolve deletions across all columns before selecting fill sources.
        for k in fields:
            interpolate = interpolations[k]
            vals = [
                None if j in dropped else num(r[k])
                for j, (_, _, r) in enumerate(rows)
            ]
            method = c.fills.get(k, c.fill)
            known = [v for v in vals if v is not None]
            aggregate = (
                (mean if method == "mean" else median)(known)
                if known and method in ("mean", "median")
                else None
            )
            right = None
            following = {}
            for j in reversed(range(len(rows))):
                following[j] = right
                if vals[j] is not None:
                    right = j
            left = None
            for j, (idx, i, r) in enumerate(rows):
                if vals[j] is not None:
                    left = j
                    continue
                if j in dropped or r[k]:
                    continue
                how = "linear" if j in interpolate else method
                right = following[j]
                v = None
                if how == "constant":
                    v = c.constant
                elif how == "ffill" and left is not None:
                    v = vals[left]
                elif how == "bfill" and right is not None:
                    v = vals[right]
                elif how in ("mean", "median"):
                    v = aggregate
                elif (
                    how == "linear"
                    and left is not None
                    and right is not None
                    and rows[right][0] > rows[left][0]
                ):
                    v = vals[left] + (vals[right] - vals[left]) * (
                        idx - rows[left][0]
                    ) / (rows[right][0] - rows[left][0])
                if v is not None:
                    r[k] = fmt(v)
                    log("填充 " + how, i, k, "", r[k])
                else:
                    log("仍缺失", i, k)
        for j, (_, i, r) in enumerate(rows):
            if j in dropped:
                log("删除", i, "", str(r))
            else:
                output.append((i, r))
    if not output:
        raise ValueError("没有可输出的数据行")
    if c.empty and not power:
        for k in cols[:]:
            if all(not r[k] for _, r in output):
                cols.remove(k)
                log("删除空列", "", k)
    if not power:
        output.sort(key=lambda pair: pair[0])
    if not cols:
        raise ValueError("清洗后没有剩余列")
    if c.derive:
        if not {"p_da", "p_rt"} <= set(cols) or {"price_gap", "is_negative"} & set(
            cols
        ):
            raise ValueError("派生列需要 p_da 和 p_rt，且不能覆盖已有列")
        cols += ["price_gap", "is_negative"]
        for i, r in output:
            a, b = num(r["p_da"]), num(r["p_rt"])
            r["price_gap"] = fmt(b - a) if None not in (a, b) else ""
            r["is_negative"] = str(int(b < 0)) if b is not None else ""
            log(
                "派生",
                i,
                "price_gap / is_negative",
                "",
                r["price_gap"] + " / " + r["is_negative"],
            )
    return cols, output, audit, gaps
