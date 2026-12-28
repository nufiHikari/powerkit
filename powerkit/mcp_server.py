"""只读 MCP 门面。禁止通过服务层初始化或升级数据库。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from powerkit.models import PowerInputError
from powerkit.storage import CURRENT_SCHEMA_VERSION

_CONTEXT = ("market", "portfolio_id", "delivery_date")


def _context(meta):
    return {key: meta[key] for key in _CONTEXT}


def _summary(snapshot):
    result = snapshot["result"]
    if snapshot["operation"] == "review":
        return result["summary"]
    group = "scenarios" if snapshot["operation"] == "compare" else "series"
    return {
        **{key: value for key, value in result.items() if key == "worst_by_plan"},
        group: [
            {k: v for k, v in row.items() if k != "slots"} for row in result[group]
        ],
    }


class ReadOnlyTools:
    def __init__(self, path: Path):
        self.uri = path.resolve().as_uri() + "?mode=ro"

    def _query(self, sql, params):
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA user_version").fetchone()[0] not in range(
                1,
                CURRENT_SCHEMA_VERSION + 1,
            ):
                raise ValueError("不支持的数据库版本")
            return db.execute(sql, params).fetchall()

    def power_list_datasets(
        self,
        market: str | None = None,
        delivery_date: str | None = None,
        portfolio_id: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """精确筛选本地数据批次，交付日不回退。"""
        if not 1 <= limit <= 500:
            raise ValueError("limit 须为 1–500")
        filters = {
            "market": market,
            "delivery_date": delivery_date,
            "portfolio_id": portfolio_id,
            "kind": kind,
        }
        clauses, params = [], []
        for key, value in filters.items():
            if value is not None:
                clauses.append(f"json_extract(meta_json,'$.{key}')=?")
                params.append(value)
        where = " AND ".join(clauses) or "1"
        rows = self._query(
            f"""SELECT id,meta_json,status FROM datasets WHERE {where}
                            ORDER BY created_at DESC,rowid DESC LIMIT ?""",
            (*params, limit),
        )
        datasets = []
        for row in rows:
            meta = json.loads(row["meta_json"])
            datasets.append(
                dict(
                    **_context(meta),
                    dataset_id=row["id"],
                    kind=meta["kind"],
                    status=row["status"],
                )
            )
        return datasets

    def power_list_runs(self, dataset_id: str) -> list[dict]:
        """仅列出指定批次的运行。"""
        rows = self._query(
            """SELECT r.id,r.operation,r.created_at,d.meta_json FROM runs r
            JOIN datasets d ON d.id=r.dataset_id WHERE d.id=? ORDER BY r.rowid DESC""",
            (dataset_id,),
        )
        return [
            dict(
                **_context(json.loads(r["meta_json"])),
                dataset_id=dataset_id,
                run_id=r["id"],
                operation=r["operation"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def _load(self, run_id):
        rows = self._query(
            """SELECT r.result_json,r.dataset_id,r.operation,d.meta_json FROM runs r
            JOIN datasets d ON d.id=r.dataset_id WHERE r.id=?""",
            (run_id,),
        )
        if not rows:
            raise ValueError("未找到运行")
        row = rows[0]
        ctx = dict(
            **_context(json.loads(row["meta_json"])),
            run_id=run_id,
            dataset_id=row["dataset_id"],
            operation=row["operation"],
        )
        snapshot = json.loads(row["result_json"])
        if any(snapshot.get(k) != v for k, v in ctx.items()):
            raise ValueError("快照上下文不匹配")
        return ctx, snapshot

    def power_get_run_summary(self, run_id: str) -> dict:
        """读取指定运行的教学测算汇总。"""
        ctx, snapshot = self._load(run_id)
        return {**ctx, "summary": _summary(snapshot)}

    def power_explain_slot(self, run_id: str, slot: int) -> dict:
        """解释指定复盘时段的价差影响与实时偏差。"""
        ctx, snapshot = self._load(run_id)
        if ctx["operation"] == "review":
            for row in snapshot["result"]["slots"]:
                if row["slot"] == slot:
                    return {
                        **ctx,
                        "slot": slot,
                        "evidence": f"EV-slot-{slot}",
                        "text": f"实时偏差 {row['rt_deviation_mwh']} MWh，价差影响 {row['spread_effect']} 元。",
                        "metrics": {k: v for k, v in row.items() if k != "source_rows"},
                    }
        raise ValueError("未找到指定复盘时段")

    def power_compare_scenarios(self, run_id: str) -> dict:
        """读取指定方案比较快照的情景汇总和最坏情景。"""
        ctx, snapshot = self._load(run_id)
        if ctx["operation"] != "compare":
            raise ValueError("需要方案比较快照")
        return {**ctx, **_summary(snapshot)}


def build_server(path: Path):
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.server.fastmcp.server import Settings as MCPSettings
        from mcp.types import ToolAnnotations
    except ImportError as exc:
        raise PowerInputError("请先安装 powerkit[mcp]", code="MCP_UNAVAILABLE") from exc
    # SDK 默认从工作目录加载 .env，构造期间显式关闭该来源。
    config = MCPSettings.model_config
    original = config.get("env_file")
    try:
        config["env_file"] = None
        server = FastMCP(
            "PowerDesk", host="127.0.0.1", stateless_http=True, json_response=True
        )
    finally:
        config["env_file"] = original
    tools = ReadOnlyTools(path)
    for fn in (
        tools.power_list_datasets,
        tools.power_list_runs,
        tools.power_get_run_summary,
        tools.power_explain_slot,
        tools.power_compare_scenarios,
    ):
        server.tool(
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
        )(fn)
    return server
