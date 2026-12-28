import csv
import io
import json
from collections import Counter
from decimal import DecimalException

from powerkit.ingest.validate import validate_import
from powerkit.models import PowerInputError
from powerkit.service import load_sample_files

from .presets import GRID, NAMES, Recipe
from .profiler import read
from .rules import clean


def encode(rows, report, fmt):
    if fmt == "csv":
        stream = io.StringIO(newline="")
        csv.writer(stream, lineterminator="\n").writerows(rows)
        return stream.getvalue().encode()
    if fmt != "xlsx":
        raise ValueError("仅支持 csv 或 xlsx")
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    book = Workbook(write_only=True)
    for title, data in [("清洗结果", rows), ("清洗审计报告", report)]:
        sheet = book.create_sheet(title)
        sheet.freeze_panes = "A2"
        for row in data:
            cells = []
            for v in row:
                cell = WriteOnlyCell(sheet, value=str(v))
                cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def perform(action, body, service):
    try:
        return process(action, body, service)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        DecimalException,
        OverflowError,
    ) as e:
        raise PowerInputError(
            str(e)[:400] or "请检查清洗参数", code="INVALID_CLEAN"
        ) from e


def process(action, body, service):
    if action == "presets":
        return {"items": NAMES, "defaults": Recipe().model_dump(mode="json")}
    source = body["source"]
    info, records, original = read(source, service)
    preset = info["preset"]
    slot = info["mapping"].get(preset, {}).get("时段" if preset == GRID else "slot")
    slots = {r[slot].strip() for _, r in records} if slot else set()
    interval = original.get("interval_min") or (
        60 if 20 <= len(slots) <= 24 and "96" not in slots else 15
    )
    info["interval"] = interval
    if action == "inspect":
        info["meta"] = original
        if preset in NAMES:
            try:
                _, _, events, info["gaps"] = clean(
                    info,
                    records,
                    Recipe(
                        preset=preset,
                        interval=interval,
                        label=original.get("label", "end"),
                    ),
                    original,
                )
                info["flags"] = Counter(item[0] for item in events)
            except ValueError as e:
                info["warning"] = str(e)
        return info
    opts = body.get("recipe", {})
    recipe = Recipe.model_validate(
        {"interval": interval, "label": original.get("label", "end"), **opts}
    )
    if recipe.preset == "gridcheck":
        recipe.preset = GRID
    kind = recipe.preset
    meta = body.get("meta") or original
    if kind != "general":
        if not meta:
            meta = load_sample_files(
                {"review_v1": "review24", "plan_v1": "plan24", GRID: "grid96"}[kind]
            )[0]
            meta.update(
                source_kind="user_file",
                source_label="本地表格",
                market="",
                portfolio_id="",
                delivery_date="",
                available_at="",
                price_point="by_node" if kind == GRID else "",
            )
            if "as_of" in meta:
                meta["as_of"] = ""
        meta = {
            **meta,
            "kind": kind,
            "label": "end" if kind == GRID else "index",
            "interval_min": recipe.interval,
        }
        meta["source_label"] = (
            str(meta.get("source_label", "")).removesuffix(" · 快速清洗")[:190]
            + " · 快速清洗"
        )
    cols, out, audit, gaps = clean(info, records, recipe, meta)
    if kind != "general":
        recipe.mapping = {**info["mapping"][kind], **recipe.mapping}
    rows = [cols] + [[r[k] for k in cols] for _, r in out]
    text = encode(rows, [], "csv").decode()
    issue = "通用表或带派生列的结果仅供下载"
    if kind != "general" and not recipe.derive:
        try:
            result = validate_import(meta, text)
            issue = (
                "；".join(x.message for x in result.issues if x.severity == "error")[
                    :300
                ]
                if result.status != "valid"
                else ""
            )
            if result.status != "valid" and not issue:
                issue = "数据仍未通过校验"
        except PowerInputError as e:
            issue = (
                "；".join(str(x.get("message", "")) for x in e.details)[:300]
                or e.message
            )
    if action == "import":
        if issue:
            raise ValueError(issue)
        return service.import_dataset(meta, text)
    recipe_json = recipe.model_dump(mode="json")
    report = [
        ["规则", "源行或时段", "字段", "原值", "新值"],
        *audit,
        ["方案", json.dumps(recipe_json, ensure_ascii=False)],
    ]
    if action == "export":
        fmt = body.get("format", "csv")
        return encode(rows, report, fmt)
    if action not in ("preview", "report"):
        raise ValueError("未知清洗操作")
    raw = dict(records)
    pairs = []
    for i, r in out[:200]:
        pairs.append([i, raw.get(i, {}), {k: r[k] for k in cols}])
    changed = sum(
        1
        for i, row in out
        for k in cols
        if row[k] != raw.get(i, {}).get(recipe.mapping.get(k, k), "")
    )
    return {
        "changed_cells": changed,
        "remaining": sum(v == "" for row in rows[1:] for v in row),
        "headers": cols,
        "rows": len(out),
        "original": len(records),
        "changes": len(audit),
        "counts": Counter(entry[0] for entry in audit),
        "gaps": gaps,
        "audit": audit if action == "report" else audit[:500],
        "pairs": pairs,
        "meta": meta,
        "recipe": recipe_json,
        "issue": issue,
    }
