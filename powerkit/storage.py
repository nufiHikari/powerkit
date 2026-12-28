"""SQLite 持久化：不可变批次、问题行和运行快照。"""

from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from importlib import resources
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from powerkit.models import (
    ImportResult,
    Issue,
    Observation,
    PowerStorageBusyError,
    PowerStorageVersionError,
    canonical_json,
)

CURRENT_SCHEMA_VERSION = 3


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _schema_sql() -> str:
    return resources.files("powerkit").joinpath("schema.sql").read_text(encoding="utf-8")


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _is_busy_error(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _busy_error() -> PowerStorageBusyError:
    return PowerStorageBusyError(
        "数据库正忙，请稍后重试",
        code="DATABASE_BUSY",
        hint="请等待其他计算完成后再试。",
    )


def _rollback_quietly(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def init_database(home: Path) -> Path:
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    db_path = home / "power.sqlite3"
    existed = db_path.exists()
    conn = _connect(db_path)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > CURRENT_SCHEMA_VERSION:
            raise PowerStorageVersionError(
                f"数据库版本 {version} 高于当前程序支持的 {CURRENT_SCHEMA_VERSION}",
                code="STORAGE_VERSION_UNSUPPORTED",
                hint="请使用更新版本的 powerkit，或备份后改用新的 POWER_HOME；不会自动清库。",
            )
        if version == CURRENT_SCHEMA_VERSION:
            return db_path

        existing_objects = int(
            conn.execute(
                "SELECT count(*) FROM sqlite_master "
                "WHERE type IN ('table','index') AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
        )
        if existed and existing_objects:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup_path = db_path.with_name(
                f"{db_path.name}.bak-v{version}-{stamp}"
            )
            # SQLite 的在线备份也包含已提交但尚未 checkpoint 的 WAL 页面。
            backup_path.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(backup_path)) as backup:
                conn.backup(backup)

        conn.executescript(
            "BEGIN IMMEDIATE;\n" + _schema_sql()
            + f"\nPRAGMA user_version = {CURRENT_SCHEMA_VERSION}; COMMIT;"
        )
        return db_path
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _insert_observations(
    conn: sqlite3.Connection,
    dataset_id: str,
    observations: tuple[Observation, ...],
) -> None:
    rows = [
        (
            dataset_id,
            obs.source_row,
            obs.series_id,
            obs.slot,
            canonical_json(obs.raw),
            canonical_json(obs.normalized) if obs.normalized is not None else None,
        )
        for obs in observations
    ]
    conn.executemany(
        "INSERT INTO observations"
        "(dataset_id, source_row, series_id, slot, raw_json, normalized_json) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )


def _insert_issues(
    conn: sqlite3.Connection,
    dataset_id: str,
    issues: tuple[Issue, ...],
) -> None:
    rows = [
        (
            dataset_id,
            seq,
            issue.code,
            issue.severity,
            issue.series_id,
            issue.slot,
            canonical_json(list(issue.source_rows)),
            issue.field,
            issue.message,
            issue.hint,
        )
        for seq, issue in enumerate(issues, start=1)
    ]
    conn.executemany(
        "INSERT INTO issues"
        "(dataset_id, seq, code, severity, series_id, slot, source_rows_json, "
        "field, message, hint) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


class PowerStorage:
    def __init__(self, home: Path | str) -> None:
        self.home = Path(home)
        self.db_path = self.home / "power.sqlite3"
        self._initialized = False
        self._init_lock = threading.Lock()

    def ensure_initialized(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if not self._initialized:
                init_database(self.home)
                self._initialized = True

    def connect(self) -> sqlite3.Connection:
        self.ensure_initialized()
        return _connect(self.db_path)

    @contextmanager
    def preview_transaction(self):
        """串行执行公告修订或告警冷却检查与写入。"""
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def save_dataset(
        self,
        result: ImportResult,
        dataset_id: str,
        created_at: str,
    ) -> tuple[str, bool]:
        return self.save_datasets([(result, dataset_id)], created_at)[0]

    def save_datasets(
        self, datasets: list[tuple[ImportResult, str]], created_at: str,
    ) -> list[tuple[str, bool]]:
        """在同一个写事务中去重并保存全部交割日。"""
        saved = []
        self.ensure_initialized()
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for result, dataset_id in datasets:
                existing = conn.execute(
                    "SELECT id FROM datasets WHERE fingerprint = ?",
                    (result.fingerprint,),
                ).fetchone()
                if existing is not None:
                    saved.append((str(existing["id"]), True))
                    continue
                conn.execute(
                    "INSERT INTO datasets"
                    "(id, fingerprint, meta_json, source_digest, parser_version, "
                    "status, created_at, row_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        dataset_id,
                        result.fingerprint,
                        canonical_json(result.meta.to_dict()),
                        result.source_digest,
                        result.parser_version,
                        result.status,
                        created_at,
                        result.row_count,
                    ),
                )
                _insert_observations(conn, dataset_id, result.observations)
                _insert_issues(conn, dataset_id, result.issues)
                saved.append((dataset_id, False))
            conn.execute("COMMIT")
            return saved
        except sqlite3.OperationalError as exc:
            _rollback_quietly(conn)
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        except Exception:
            _rollback_quietly(conn)
            raise
        finally:
            conn.close()

    def list_datasets(self) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute("""
                SELECT
                    d.id,
                    d.fingerprint,
                    d.meta_json,
                    d.status,
                    d.created_at,
                    d.row_count,
                    (SELECT COUNT(*) FROM issues WHERE dataset_id = d.id AND severity = 'error') AS error_count,
                    (SELECT COUNT(*) FROM issues WHERE dataset_id = d.id AND severity = 'warning') AS warning_count,
                    (SELECT COUNT(*) FROM issues WHERE dataset_id = d.id AND severity = 'info') AS info_count
                FROM datasets AS d
                ORDER BY d.created_at DESC, d.rowid DESC
            """)
            items = []
            for row in rows:
                item = dict(row)
                item["meta"] = json.loads(item.pop("meta_json"))
                items.append(item)
            return items
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        finally:
            conn.close()

    def get_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT id, fingerprint, meta_json, source_digest, parser_version, "
                "status, created_at, row_count FROM datasets WHERE id = ?",
                (dataset_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            "id": row["id"],
            "fingerprint": row["fingerprint"],
            "meta": json.loads(row["meta_json"]),
            "source_digest": row["source_digest"],
            "parser_version": row["parser_version"],
            "status": row["status"],
            "created_at": row["created_at"],
            "row_count": row["row_count"],
        }

    def get_issue_counts(self, dataset_id: str) -> dict[str, int]:
        counts = {"error": 0, "warning": 0, "info": 0}
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT severity, count(*) AS amount FROM issues "
                "WHERE dataset_id = ? GROUP BY severity",
                (dataset_id,),
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            if row["severity"] in counts:
                counts[row["severity"]] = int(row["amount"])
        return counts

    def list_issues(self, dataset_id: str) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT code, severity, series_id, slot, source_rows_json, field, "
                "message, hint FROM issues WHERE dataset_id = ? ORDER BY seq",
                (dataset_id,),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "code": row["code"],
                "severity": row["severity"],
                "series_id": row["series_id"],
                "slot": row["slot"],
                "source_rows": json.loads(row["source_rows_json"]),
                "field": row["field"],
                "message": row["message"],
                "hint": row["hint"],
            }
            for row in rows
        ]

    def get_series_list(self, dataset_id: str) -> list[str]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT series_id, MIN(source_row) AS first_row FROM observations "
                "WHERE dataset_id = ? AND series_id IS NOT NULL "
                "GROUP BY series_id ORDER BY first_row, series_id",
                (dataset_id,),
            ).fetchall()
        finally:
            conn.close()
        return [str(row["series_id"]) for row in rows]

    def query_rows(
        self,
        dataset_id: str,
        *,
        series_id: str | None = None,
        slot: int | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], int]:
        conn = self.connect()
        try:
            clauses = ["dataset_id = ?"]
            params: list[Any] = [dataset_id]
            if series_id is not None:
                clauses.append("series_id = ?")
                params.append(series_id)
            if slot is not None:
                clauses.append("slot = ?")
                params.append(slot)
            where = " AND ".join(clauses)
            total = int(
                conn.execute(
                    f"SELECT count(*) FROM observations WHERE {where}", params
                ).fetchone()[0]
            )
            rows = conn.execute(
                "SELECT source_row, series_id, slot, raw_json, normalized_json "
                f"FROM observations WHERE {where} ORDER BY source_row LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        finally:
            conn.close()
        items = []
        for row in rows:
            items.append(
                {
                    "source_row": row["source_row"],
                    "series_id": row["series_id"],
                    "slot": row["slot"],
                    "raw": json.loads(row["raw_json"]),
                    "normalized": (
                        json.loads(row["normalized_json"])
                        if row["normalized_json"] is not None
                        else None
                    ),
                }
            )
        return items, total

    def save_run(
        self,
        *,
        run_id: str,
        fingerprint: str,
        dataset_id: str,
        operation: str,
        model_id: str,
        engine_version: str,
        params_json: str,
        snapshot: dict[str, Any],
        created_at: str,
    ) -> tuple[str, bool]:
        self.ensure_initialized()
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM runs WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if existing is not None:
                conn.execute("ROLLBACK")
                return str(existing["id"]), True
            conn.execute(
                "INSERT INTO runs"
                "(id, fingerprint, dataset_id, operation, model_id, engine_version, "
                "params_json, result_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    fingerprint,
                    dataset_id,
                    operation,
                    model_id,
                    engine_version,
                    params_json,
                    canonical_json(snapshot),
                    created_at,
                ),
            )
            conn.execute("COMMIT")
            return run_id, False
        except sqlite3.IntegrityError:
            _rollback_quietly(conn)
            existing = conn.execute(
                "SELECT id FROM runs WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if existing is not None:
                return str(existing["id"]), True
            raise
        except sqlite3.OperationalError as exc:
            _rollback_quietly(conn)
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        except Exception:
            _rollback_quietly(conn)
            raise
        finally:
            conn.close()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT id, fingerprint, dataset_id, operation, model_id, "
                "engine_version, params_json, result_json, created_at "
                "FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            "id": row["id"],
            "fingerprint": row["fingerprint"],
            "dataset_id": row["dataset_id"],
            "operation": row["operation"],
            "model_id": row["model_id"],
            "engine_version": row["engine_version"],
            "params": json.loads(row["params_json"]),
            "created_at": row["created_at"],
            "snapshot": json.loads(row["result_json"]),
        }

    def list_runs(self, dataset_id: str) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT id, dataset_id, operation, model_id, engine_version, "
                "params_json, created_at FROM runs WHERE dataset_id = ? "
                "ORDER BY created_at DESC, rowid DESC",
                (dataset_id,),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "run_id": row["id"],
                "dataset_id": row["dataset_id"],
                "operation": row["operation"],
                "model_id": row["model_id"],
                "engine_version": row["engine_version"],
                "params": json.loads(row["params_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def latest_reviews(self, market, portfolio_id, price_point, start, end):
        """同一秒内的运行按写入顺序取最后一条，仅加载入选快照。"""
        conn = self.connect()
        try:
            rows = conn.execute("""
                WITH ranked AS (
                    SELECT r.id, ROW_NUMBER() OVER (
                        PARTITION BY json_extract(d.meta_json, '$.delivery_date')
                        ORDER BY r.created_at DESC, r.rowid DESC
                    ) AS position
                    FROM runs r JOIN datasets d ON d.id = r.dataset_id
                    WHERE r.operation = 'review'
                      AND json_extract(d.meta_json, '$.market') = ?
                      AND json_extract(d.meta_json, '$.portfolio_id') = ?
                      AND json_extract(d.meta_json, '$.price_point') = ?
                      AND json_extract(d.meta_json, '$.delivery_date') BETWEEN ? AND ?
                )
                SELECT result_json FROM ranked JOIN runs USING (id) WHERE position = 1
            """, (market, portfolio_id, price_point, start, end))
            return [json.loads(row["result_json"]) for row in rows]
        finally:
            conn.close()

    def create_sim_session(
        self,
        session_id: str,
        scenario_id: str,
        role: str,
        status: str,
        state: dict[str, Any],
        created_at: str,
        updated_at: str,
    ) -> int:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            attempt_no = int(
                conn.execute(
                    "SELECT COALESCE(MAX(attempt_no), 0) + 1 "
                    "FROM sim_sessions WHERE scenario_id = ?",
                    (scenario_id,),
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO sim_sessions"
                "(id, scenario_id, role, attempt_no, status, state_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    scenario_id,
                    role,
                    attempt_no,
                    status,
                    canonical_json(state),
                    created_at,
                    updated_at,
                ),
            )
            conn.execute("COMMIT")
            return attempt_no
        except sqlite3.OperationalError as exc:
            _rollback_quietly(conn)
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        except Exception:
            _rollback_quietly(conn)
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_sim_session(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["id"],
            "scenario_id": row["scenario_id"],
            "role": row["role"],
            "attempt_no": int(row["attempt_no"]),
            "status": row["status"],
            "state": json.loads(row["state_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_sim_session(self, session_id: str) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT id, scenario_id, role, attempt_no, status, state_json, "
                "created_at, updated_at FROM sim_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        finally:
            conn.close()
        if row is None:
            return None
        return self._row_to_sim_session(row)

    def list_sim_sessions(self) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT id, scenario_id, role, attempt_no, status, state_json, "
                "created_at, updated_at FROM sim_sessions "
                "ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        finally:
            conn.close()
        return [self._row_to_sim_session(row) for row in rows]

    def update_sim_session(
        self,
        session_id: str,
        status: str,
        state: dict[str, Any],
        updated_at: str,
    ) -> bool:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE sim_sessions SET status = ?, state_json = ?, updated_at = ? "
                "WHERE id = ?",
                (status, canonical_json(state), updated_at, session_id),
            )
            updated = cursor.rowcount == 1
            conn.execute("COMMIT")
            return updated
        except sqlite3.OperationalError as exc:
            _rollback_quietly(conn)
            if _is_busy_error(exc):
                raise _busy_error() from exc
            raise
        except Exception:
            _rollback_quietly(conn)
            raise
        finally:
            conn.close()
