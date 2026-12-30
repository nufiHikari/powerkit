"""Export immutable PowerDesk snapshots without running settlement."""

import os
import tempfile
from decimal import Decimal, localcontext
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.styles import Font, PatternFill

from powerkit.models import PowerInputError

MONEY = "#,##0.00"
PRICE = "#,##0.0000"
METRICS = {
    "q_actual": "实际用电 (MWh)",
    "contract_cost": "合约费用 (元)",
    "da_adjust_cost": "日前调整 (元)",
    "rt_deviation_cost": "实时偏差费用 (元)",
    "total_cost": "总成本 (元)",
    "ref_cost": "参考成本 (元)",
    "spread_effect": "价差效应 (元)",
    "avg_cost": "均价 (元/MWh)",
}


def _append(ws, values):
    cells = []
    for value in values:
        cell = Cell(ws, value=value)
        cells.append(cell)
        if isinstance(value, str):
            if value.lstrip().startswith(("=", "+", "-", "@")) or value.lstrip(
                " "
            ).startswith(("\t", "\r")):
                cell.value = "'" + value
            cell.data_type = "s"
    ws.append(cells)


def _sheet(book, name, header):
    ws = book.create_sheet(name)
    _append(ws, header)
    ws.freeze_panes = "B2"
    ws.row_dimensions[1].height = 24
    for c in ws[1]:
        c.font = Font(color="FFFFFF", bold=True)
        c.fill = PatternFill("solid", fgColor="154B60")
        ws.column_dimensions[c.column_letter].width = max(18, len(c.value) * 2 + 3)
    return ws


def _table(book, name, fields, rows):
    keys = fields.split()
    ws = _sheet(book, name, keys)
    for row in rows:
        _append(
            ws,
            (
                Decimal(row[k])
                if k not in ("id", "series_id", "node", "slot")
                else row[k]
                for k in keys
            ),
        )
    return ws


def _review(book, result, issues):
    ws = _sheet(
        book,
        "逐时复算",
        [
            "时段",
            "合约电量 (MWh)",
            "合约价格 (元/MWh)",
            "日前总量 (MWh)",
            "日前价格 (元/MWh)",
            "实际用电 (MWh)",
            "实时价格 (元/MWh)",
            "合约费用 (元)",
            "日前调整 (元)",
            "实时偏差费用 (元)",
            "总成本 (元)",
            "参考成本 (元)",
            "价差效应 (元)",
            "引擎总成本 (元)",
            "引擎价差效应 (元)",
            "对账差 (元)",
        ],
    )
    for i, r in enumerate(result["slots"], 2):
        inputs = [
            Decimal(r[k])
            for k in ["q_contract", "p_contract", "q_da", "p_da", "q_actual", "p_rt"]
        ]
        ws.append(
            [
                r["slot"],
                *inputs,
                f"=B{i}*C{i}",
                f"=(D{i}-B{i})*E{i}",
                f"=(F{i}-D{i})*G{i}",
                f"=SUM(H{i}:J{i})",
                f"=B{i}*C{i}+(F{i}-B{i})*E{i}",
                f"=K{i}-L{i}",
                Decimal(r["total_cost"]),
                Decimal(r["spread_effect"]),
                f"=K{i}-N{i}",
            ]
        )
        for c in ws[i][7:]:
            c.number_format = MONEY
    n = ws.max_row + 1
    ws[f"A{n}"] = "合计"
    for col in "BDFHIJKLMNOP":
        ws[f"{col}{n}"] = f"=SUM({col}2:{col}{n - 1})"
        ws[f"{col}{n}"].number_format = MONEY
    ws[f"A{n + 1}"] = "均价 (元/MWh)"
    ws[f"B{n + 1}"] = f'=IF(F{n}=0,"",K{n}/F{n})'
    ws[f"B{n + 1}"].number_format = PRICE
    daily = _sheet(book, "日报", ["引擎指标", "静态值"])
    daily.column_dimensions["A"].width = 30
    for key, label in {
        "q_contract": "合约电量 (MWh)",
        "q_da": "日前总量 (MWh)",
        **METRICS,
    }.items():
        v = result["summary"][key]
        daily.append([label, Decimal(v) if v is not None else None])
        daily[f"B{daily.max_row}"].number_format = PRICE if key == "avg_cost" else MONEY
    _issues(book, "数据问题", issues)


def _issues(book, name, issues):
    keys = [
        "code",
        "severity",
        "series_id",
        "slot",
        "source_rows",
        "field",
        "message",
        "hint",
    ]
    ws = _sheet(book, name, keys)
    for item in issues:
        _append(
            ws,
            [
                str(v) if isinstance(v, (list, dict)) else v
                for v in (item.get(k) for k in keys)
            ],
        )
    return ws


def _compare(book, result):
    scenarios = result["scenarios"]
    _table(book, "情景参数", "id load_factor da_shift rt_shift", scenarios)
    _table(
        book,
        "逐时对比",
        "id slot q_forecast q_actual q_da_a q_da_b p_da p_rt cost_a cost_b delta_b_minus_a net_a net_b",
        (dict(row, id=s["id"]) for s in scenarios for row in s["slots"]),
    )
    ws = _table(
        book,
        "情景汇总",
        "id cost_a cost_b delta_b_minus_a net_a net_b abs_a abs_b",
        scenarios,
    )
    ws.append(["worst_by_plan", "scenario_id", "cost"])
    for plan, w in result["worst_by_plan"].items():
        _append(ws, [plan, w["scenario_id"], Decimal(w["cost"])])


def _workbook(run, dataset, rows, issues):
    book = Workbook()
    book.remove(book.active)
    result = run["result"]
    op = run["operation"]
    source = _sheet(book, "口径与来源", ["字段", "值"])
    source.column_dimensions["A"].width = 26
    source.column_dimensions["B"].width = 90
    for k, v in {
        **dataset["meta"],
        "source_digest": dataset["source_digest"],
        **run,
    }.items():
        if not isinstance(v, (dict, list)):
            _append(source, [k, v])
    _append(source, ["说明", run["assumptions"]["notice"]])
    if op == "check":
        _append(source, ["范围", result["notice"]])
        ws = _issues(book, "质量统计", issues)
        ws.append(
            [
                "原始行数",
                len(rows),
                "问题数",
                len(issues),
                "节点数",
                len(result["series"]),
            ]
        )
        series = result["series"]
        _table(book, "单价金额", "series_id node total_mwh total_amount", series)
        raw = {r["source_row"]: r["raw"] for r in rows}
        keys = list(rows[0]["raw"])
        ws = _sheet(
            book,
            "逐行明细",
            ["源行", *keys, "标准时段", "电量 (MWh)", "价格 (元/MWh)", "金额 (元)"],
        )
        for group in series:
            for slot in group["slots"]:
                line = slot["source_rows"][0]
                _append(
                    ws,
                    [
                        line,
                        *(raw[line][k] for k in keys),
                        slot["slot"],
                        Decimal(slot["energy_mwh"]),
                        Decimal(slot["price"]),
                        Decimal(slot["amount"]),
                    ],
                )
    else:
        _append(source, ["未覆盖", "、".join(run["assumptions"]["not_covered"])])
        keys = list(rows[0]["raw"])
        ws = _sheet(book, "原始数据" if op == "review" else "计划输入", ["源行", *keys])
        for row in rows:
            _append(ws, [row["source_row"], *(row["raw"][k] for k in keys)])
        if op == "review":
            _review(book, result, issues)
        else:
            _compare(book, result)
            _append(source, ["数据问题数", len(issues)])
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def _md_text(value):
    import html

    return (
        html.escape(str(value))
        .replace("|", "&#124;")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def _markdown(run, issues):
    r = run["result"]
    a = run["assumptions"]
    lines = [f"# PowerDesk 日报 · {run['delivery_date']}", "", a["notice"], ""]
    if run["operation"] == "review":
        summary = r["summary"]
        values = {**summary, **summary["display"]}
        lines += [
            "| 指标 | 结果 |",
            "|---|---:|",
            *(f"| {label} | {values[key] or '—'} |" for key, label in METRICS.items()),
            "",
            "## 异常时段与待核查项",
            "",
        ]
        slots = {v["slot"]: v for v in r["slots"]}
        seen = set()
        for top in r["top_spread"] + r["top_volume"]:
            i = top["slot"]
            v = slots[i]
            q = Decimal(v["rt_deviation_mwh"])
            if not q or i in seen:
                continue
            seen.add(i)
            diff = Decimal(v["p_rt"]) - Decimal(v["p_da"])
            effect = Decimal(v["spread_effect"])
            lines.append(
                f"- 第 {i} 时段{'多' if q > 0 else '少'}用 {abs(q)} MWh，实时价比日前价{'高' if diff >= 0 else '低'} {abs(diff)} 元/MWh，相对日前全覆盖{'增加' if effect >= 0 else '减少'}成本 {abs(effect):.2f} 元。建议核对该时段负荷预测版本与计量记录。"
            )
            if len(seen) == 5:
                break
        if not seen:
            lines.append("未发现用电偏差。")
    elif run["operation"] == "compare":
        lines += ["| 情景 | A (元) | B (元) | B−A (元) |", "|---|---:|---:|---:|"]
        for s in r["scenarios"]:
            d = s["display"]
            lines.append(
                f"| {_md_text(s['id'])} | {d['cost_a']} | {d['cost_b']} | {d['delta_b_minus_a']} |"
            )
        lines += ["", "建议核对负荷系数与价格假设。"]
    else:
        lines += [
            r["notice"],
            "",
            "| 节点 | 电量 (MWh) | 金额 (元) |",
            "|---|---:|---:|",
        ]
        for s in r["series"]:
            lines.append(
                f"| {_md_text(s['node'])} | {s['total_mwh']} | {s['display']['total_amount']} |"
            )
        lines += ["", "建议核对计量时段与结算价格。"]
    lines += ["", f"## 来源与范围（数据问题 {len(issues)} 条）", ""]
    lines.extend(
        f"- {k} `{run[k]}`" for k in ("model_id", "source_kind", "dataset_id", "run_id")
    )
    lines.append("- 未覆盖费用含 " + "、".join(a["not_covered"]))
    return ("\n".join(lines) + "\n").encode()


def render_report(service, run_id, fmt):
    if fmt not in ("md", "xlsx"):
        raise PowerInputError("format 必须为 xlsx 或 md", code="INVALID_PARAMS")
    run = service.get_run(run_id)
    key = run["dataset_id"]
    storage = service.storage
    issues = storage.list_issues(key)
    with localcontext() as ctx:
        ctx.prec = 64
        if fmt == "md":
            data = _markdown(run, issues)
        else:
            dataset = storage.get_dataset(key)
            rows, _ = storage.query_rows(key, limit=dataset["row_count"])
            data = _workbook(run, dataset, rows, issues)
    return run["operation"] + "." + fmt, data


def write_business_report(path, render, *, formats, sources, overwrite=False):
    """在渲染前检查格式和源文件，沿用原子写入和默认不覆盖的策略。"""
    dest = Path(path)
    fmt = dest.suffix.lower().lstrip(".")
    if fmt not in formats:
        raise PowerInputError("导出文件仅支持 " + " 或 ".join("." + f for f in formats), code="INVALID_PARAMS")
    try:
        output = dest.resolve()
        for source in sources:
            if source and Path(source).resolve() == output:
                raise PowerInputError("不得覆盖输入文件", code="INVALID_FILE")
        if not overwrite and dest.exists():
            raise PowerInputError("目标文件已存在，请指定 --overwrite")
        dest.parent.mkdir(parents=True, exist_ok=True)
    except (OSError, RuntimeError) as exc:
        raise PowerInputError(f"无法打开报告路径 {dest}", code="INVALID_FILE") from exc
    write_report(dest, render(fmt), overwrite)
    return str(dest)


def write_report(path: Path, data: bytes, overwrite=False):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if overwrite:
            os.replace(temp, path)
        else:
            # Atomic no-clobber publication even with concurrent writers.
            os.link(temp, path)
    except FileExistsError as exc:
        raise PowerInputError("目标文件已存在，请指定 --overwrite") from exc
    except OSError as exc:
        raise PowerInputError(f"无法写入报告 {exc}") from exc
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def render_summary(result):
    """导出已选定的组合复盘，缺日单列，保持每日数据可追溯。"""
    from powerkit.engine.aggregation import SUM_FIELDS

    book = Workbook()
    book.remove(book.active)
    overview = _sheet(book, "月度汇总", ["指标", "数值"])
    overview.column_dimensions["A"].width = 26
    overview.column_dimensions["B"].width = 45
    for field, label in (
        ("notice", "适用范围"), ("market", "市场"), ("portfolio_id", "组合"),
        ("price_point", "价格点"), ("interval_min", "间隔 (分钟)"), ("model_id", "模型"),
        ("start", "开始日期"), ("end", "结束日期"), ("days_expected", "应有天数"),
        ("days_covered", "覆盖天数"),
    ):
        _append(overview, [label, result[field]])
    _append(overview, ["覆盖率", Decimal(result["coverage_ratio"])])
    overview.cell(overview.max_row, 2).number_format = "0.00%"
    labels = {
        **METRICS, "q_contract": "合约电量 (MWh)", "q_da": "日前电量 (MWh)",
        "da_adjust_mwh": "日前调整电量 (MWh)", "rt_deviation_mwh": "实时偏差电量 (MWh)",
        "weighted_avg_cost": "加权均价 (元/MWh)",
    }
    for field in (*SUM_FIELDS, "weighted_avg_cost"):
        value = result[field]
        _append(overview, [labels[field], Decimal(value) if value is not None else None])

    missing = _sheet(book, "缺失日期", ["交割日"])
    for day in result["missing_dates"]:
        _append(missing, [day])
    columns = (*SUM_FIELDS, "avg_cost")
    for key, name in (("daily", "每日复盘"), ("top_cost_days", "成本最高日"),
                      ("top_spread_days", "价差影响最大日")):
        ws = _sheet(book, name, ["交割日", "运行 ID", *(labels[k] for k in columns)])
        ws.column_dimensions["B"].width = 44
        for day in result[key]:
            _append(ws, [day["delivery_date"], day["run_id"],
                         *(Decimal(day[k]) if day[k] is not None else None for k in columns)])
    ws = _sheet(book, "异常时段", ["交割日", "运行 ID", "时段", "价差效应 (元)", "源行"])
    ws.column_dimensions["B"].width = 44
    for slot in result["top_anomaly_slots"]:
        _append(ws, [slot["delivery_date"], slot["run_id"], slot["slot"],
                     Decimal(slot["spread_effect"]), ", ".join(map(str, slot["source_rows"]))])
    output = BytesIO()
    book.save(output)
    return "summary.xlsx", output.getvalue()
