"""数据源独立 SQLite 存储层（market_data.sqlite3），与教学库 power.sqlite3 隔离。"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from importlib import resources
import math
from pathlib import Path
import sqlite3
import threading
from typing import Any

import pandas as pd

from powerkit.datasource.news_identity import article_copy, article_url
from powerkit.datasource.profiles import normalize_news_scope, normalize_province
from powerkit.models import PowerStorageVersionError
from powerkit.settings import Settings

DATASOURCE_SCHEMA_VERSION = 2

NEWS_CATEGORIES = ("spot", "policy", "notice", "industry")

SPOT_COLUMNS = (
    "province",
    "trade_date",
    "point_id",
    "timestamp",
    "da_price",
    "rt_price",
    "price_gap",
    "total_load",
    "net_load",
    "is_negative",
    "source_id",
)

TOU_COLUMNS = (
    "province",
    "effective_month",
    "voltage_level",
    "user_type",
    "period_type",
    "price_kwh",
    "source_id",
)

WEATHER_COLUMNS = (
    "province",
    "station_tag",
    "timestamp",
    "temperature",
    "humidity",
    "precipitation",
    "wind_speed_100m",
    "shortwave_rad",
    "source_id",
)

CALENDAR_COLUMNS = (
    "trade_date",
    "day_type",
    "is_workday",
    "is_holiday",
    "holiday_name",
    "industrial_load_factor",
    "source_id",
)

FUEL_COLUMNS = (
    "trade_date",
    "index_code",
    "index_name",
    "price_cny_per_ton",
    "heat_kcal",
    "source_id",
)

NEWS_COLUMNS = (
    "news_id",
    "province",
    "publish_date",
    "published_at",
    "category",
    "title",
    "url",
    "source_id",
    "doc_number",
    "summary",
    "content",
    "content_hash",
    "fetched_at",
)

TASK_STATUSES = ("SUCCESS", "PARTIAL", "FAILED")

_TABLE_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "market_spot_prices": (SPOT_COLUMNS, ("province", "timestamp", "source_id")),
    "market_tou_tariffs": (
        TOU_COLUMNS,
        ("province", "effective_month", "voltage_level", "user_type", "period_type", "source_id"),
    ),
    "weather_boundary_features": (
        WEATHER_COLUMNS,
        ("province", "station_tag", "timestamp", "source_id"),
    ),
    "market_calendar": (CALENDAR_COLUMNS, ("trade_date",)),
    "macro_fuel_benchmarks": (FUEL_COLUMNS, ("trade_date", "index_code", "source_id")),
    "market_news": (NEWS_COLUMNS, ("source_id", "url")),
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _schema_sql() -> str:
    return resources.files("powerkit.datasource").joinpath("schema.sql").read_text(encoding="utf-8")


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.create_function("article_url", 1, article_url, deterministic=True)
    conn.create_function("article_copy", 3, article_copy, deterministic=True)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _rollback_quietly(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        result = pd.isna(value)
    except (TypeError, ValueError):
        return False
    return bool(result) if isinstance(result, (bool,)) or hasattr(result, "item") else False


def _sql_str(value: Any, *, allow_none: bool = False) -> str | None:
    if _is_missing(value):
        if allow_none:
            return None
        raise ValueError("必需文本字段为空")
    text = str(value).strip()
    if not text:
        if allow_none:
            return None
        raise ValueError("必需文本字段为空白")
    return text


def _sql_float(value: Any, *, allow_none: bool = True) -> float | None:
    if _is_missing(value):
        if allow_none:
            return None
        raise ValueError("必需数值字段为空")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"数值字段不是有限浮点数：{value!r}")
    return num


def _sql_int(value: Any, *, allow_none: bool = True) -> int | None:
    if _is_missing(value):
        if allow_none:
            return None
        raise ValueError("必需整数字段为空")
    if isinstance(value, bool):
        return int(value)
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"整数字段不是有限数值：{value!r}")
    return int(round(num)) if abs(num - round(num)) < 1e-9 else int(value)


def _upsert_sql(table: str, columns: tuple[str, ...], pk: tuple[str, ...]) -> str:
    cols = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    update_cols = [col for col in columns if col not in pk]
    conflict_cols = ", ".join(pk)
    updates = ", ".join(f"{col} = excluded.{col}" for col in update_cols)
    if table == "market_news":
        # 列表刷新或详情请求失败时保留完整快照，避免正文与摘要哈希不一致。
        updates = ", ".join(
            f"{col} = CASE WHEN excluded.content IS NULL AND market_news.content IS NOT NULL "
            f"THEN market_news.{col} ELSE excluded.{col} END"
            if col != "fetched_at" else "fetched_at = excluded.fetched_at"
            for col in update_cols
        )
    return (
        f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "
        f"ON CONFLICT({conflict_cols}) DO UPDATE SET {updates}"
    )


def _row_tuples(table_name: str, df: pd.DataFrame) -> list[tuple[Any, ...]]:
    columns, _ = _TABLE_SPECS[table_name]
    missing = [col for col in columns if col not in df.columns]
    if missing:
        raise ValueError(f"写入 {table_name} 缺少必要列：{missing}")
    rows: list[tuple[Any, ...]] = []
    if table_name == "market_spot_prices":
        for rec in df.loc[:, list(columns)].to_dict(orient="records"):
            rows.append((
                _sql_str(rec["province"]),
                _sql_str(rec["trade_date"]),
                _sql_int(rec["point_id"], allow_none=True),
                _sql_str(rec["timestamp"]),
                _sql_float(rec["da_price"], allow_none=True),
                _sql_float(rec["rt_price"], allow_none=True),
                _sql_float(rec["price_gap"], allow_none=True),
                _sql_float(rec["total_load"], allow_none=True),
                _sql_float(rec["net_load"], allow_none=True),
                _sql_int(rec["is_negative"], allow_none=False),
                _sql_str(rec["source_id"]),
            ))
    elif table_name == "market_tou_tariffs":
        for rec in df.loc[:, list(columns)].to_dict(orient="records"):
            rows.append((
                _sql_str(rec["province"]),
                _sql_str(rec["effective_month"]),
                _sql_str(rec["voltage_level"]),
                _sql_str(rec["user_type"]),
                _sql_str(rec["period_type"]),
                _sql_float(rec["price_kwh"], allow_none=False),
                _sql_str(rec["source_id"]),
            ))
    elif table_name == "weather_boundary_features":
        for rec in df.loc[:, list(columns)].to_dict(orient="records"):
            rows.append((
                _sql_str(rec["province"]),
                _sql_str(rec["station_tag"]),
                _sql_str(rec["timestamp"]),
                _sql_float(rec["temperature"], allow_none=True),
                _sql_float(rec["humidity"], allow_none=True),
                _sql_float(rec["precipitation"], allow_none=True),
                _sql_float(rec["wind_speed_100m"], allow_none=True),
                _sql_float(rec["shortwave_rad"], allow_none=True),
                _sql_str(rec["source_id"]),
            ))
    elif table_name == "market_calendar":
        for rec in df.loc[:, list(columns)].to_dict(orient="records"):
            rows.append((
                _sql_str(rec["trade_date"]),
                _sql_str(rec["day_type"]),
                _sql_int(rec["is_workday"], allow_none=False),
                _sql_int(rec["is_holiday"], allow_none=False),
                _sql_str(rec["holiday_name"], allow_none=True),
                _sql_float(rec["industrial_load_factor"], allow_none=False),
                _sql_str(rec["source_id"]),
            ))
    elif table_name == "macro_fuel_benchmarks":
        for rec in df.loc[:, list(columns)].to_dict(orient="records"):
            rows.append((
                _sql_str(rec["trade_date"]),
                _sql_str(rec["index_code"]),
                _sql_str(rec["index_name"]),
                _sql_float(rec["price_cny_per_ton"], allow_none=False),
                _sql_int(rec["heat_kcal"], allow_none=True),
                _sql_str(rec["source_id"]),
            ))
    elif table_name == "market_news":
        for rec in df.loc[:, list(columns)].to_dict(orient="records"):
            rows.append((
                _sql_str(rec["news_id"], allow_none=False),
                _sql_str(rec["province"], allow_none=False),
                _sql_str(rec["publish_date"], allow_none=False),
                _sql_str(rec["published_at"], allow_none=False),
                _sql_str(rec["category"], allow_none=False),
                _sql_str(rec["title"], allow_none=False),
                _sql_str(rec["url"], allow_none=False),
                _sql_str(rec["source_id"], allow_none=False),
                _sql_str(rec["doc_number"], allow_none=True),
                _sql_str(rec["summary"], allow_none=True),
                _sql_str(rec["content"], allow_none=True),
                _sql_str(rec["content_hash"], allow_none=False),
                _sql_str(rec["fetched_at"], allow_none=False),
            ))
    return rows


class MarketDataStore:
    """面向真实市场数据与采集账本的本地 SQLite 存储管理器（惰性初始化）。"""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is None:
            self.db_path = Settings.from_env().home / "market_data.sqlite3"
        else:
            self.db_path = Path(db_path)
        self._initialized = False
        self._init_lock = threading.Lock()

    def ensure_initialized(self) -> Path:
        if self._initialized:
            return self.db_path
        with self._init_lock:
            if self._initialized:
                return self.db_path
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            existed = self.db_path.exists()
            conn = _connect(self.db_path)
            try:
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if version > DATASOURCE_SCHEMA_VERSION:
                    raise PowerStorageVersionError(
                        f"数据源数据库版本 {version} 高于当前程序支持的 {DATASOURCE_SCHEMA_VERSION}",
                        code="STORAGE_VERSION_UNSUPPORTED",
                        hint="请使用更新版本的 powerkit，或指定新的数据源库路径。",
                    )
                if version < DATASOURCE_SCHEMA_VERSION:
                    existing_objects = int(
                        conn.execute(
                            "SELECT count(*) FROM sqlite_master "
                            "WHERE type IN ('table','index') AND name NOT LIKE 'sqlite_%'"
                        ).fetchone()[0]
                    )
                    if version > 0 and existed and existing_objects:
                        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                        backup_path = self.db_path.with_name(
                            f"{self.db_path.name}.bak-v{version}-{stamp}"
                        )
                        backup_path.touch(mode=0o600, exist_ok=False)
                        with closing(sqlite3.connect(backup_path)) as backup:
                            conn.backup(backup)
                    conn.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + _schema_sql()
                        + f"\nPRAGMA user_version = {DATASOURCE_SCHEMA_VERSION};\nCOMMIT;"
                    )
                self._initialized = True
                return self.db_path
            except Exception:
                _rollback_quietly(conn)
                raise
            finally:
                conn.close()

    def connect(self) -> sqlite3.Connection:
        self.ensure_initialized()
        return _connect(self.db_path)

    def upsert_table(self, table_name: str, df: pd.DataFrame) -> int:
        if table_name not in _TABLE_SPECS:
            raise ValueError(f"不支持写入的数据表：{table_name!r}")
        if df.empty:
            self.ensure_initialized()
            return 0
        columns, pk = _TABLE_SPECS[table_name]
        rows = _row_tuples(table_name, df)
        sql = _upsert_sql(table_name, columns, pk)
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(sql, rows)
            conn.execute("COMMIT")
            return len(rows)
        except Exception:
            _rollback_quietly(conn)
            raise
        finally:
            conn.close()

    def upsert_spot_prices(self, df: pd.DataFrame) -> int:
        return self.upsert_table("market_spot_prices", df)

    def upsert_tou_tariffs(self, df: pd.DataFrame) -> int:
        return self.upsert_table("market_tou_tariffs", df)

    def upsert_weather_features(self, df: pd.DataFrame) -> int:
        return self.upsert_table("weather_boundary_features", df)

    def upsert_calendar(self, df: pd.DataFrame) -> int:
        return self.upsert_table("market_calendar", df)

    def upsert_fuel_benchmarks(self, df: pd.DataFrame) -> int:
        return self.upsert_table("macro_fuel_benchmarks", df)

    def upsert_news(self, df: pd.DataFrame) -> int:
        return self.upsert_table("market_news", df)

    def _query_df(self, sql: str, params: tuple[Any, ...], columns: tuple[str, ...]) -> pd.DataFrame:
        with closing(self.connect()) as conn:
            rows = conn.execute(sql, params).fetchall()
        if not rows:
            return pd.DataFrame(columns=list(columns))
        return pd.DataFrame([tuple(row) for row in rows], columns=list(columns))

    def query_spot_prices(
        self,
        province: str,
        start_date: str | None = None,
        end_date: str | None = None,
        source_id: str | None = None,
    ) -> pd.DataFrame:
        code = normalize_province(province)
        clauses = ["province = ?"]
        params: list[Any] = [code]
        if start_date is not None:
            clauses.append("trade_date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("trade_date <= ?")
            params.append(end_date)
        if source_id is not None:
            clauses.append("source_id = ?")
            params.append(source_id)
        cols = ", ".join(SPOT_COLUMNS)
        sql = (
            f"SELECT {cols} FROM market_spot_prices "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY timestamp ASC, source_id ASC"
        )
        return self._query_df(sql, tuple(params), SPOT_COLUMNS)

    def query_tou_tariffs(
        self,
        province: str,
        effective_month: str | None = None,
        voltage_level: str | None = None,
        user_type: str | None = None,
        source_id: str | None = None,
    ) -> pd.DataFrame:
        code = normalize_province(province)
        clauses = ["province = ?"]
        params: list[Any] = [code]
        if effective_month is not None:
            clauses.append("effective_month = ?")
            params.append(effective_month)
        if voltage_level is not None:
            clauses.append("voltage_level = ?")
            params.append(voltage_level)
        if user_type is not None:
            clauses.append("user_type = ?")
            params.append(user_type)
        if source_id is not None:
            clauses.append("source_id = ?")
            params.append(source_id)
        cols = ", ".join(TOU_COLUMNS)
        sql = (
            f"SELECT {cols} FROM market_tou_tariffs "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY effective_month ASC, voltage_level ASC, user_type ASC, period_type ASC"
        )
        return self._query_df(sql, tuple(params), TOU_COLUMNS)

    def query_weather_features(
        self,
        province: str,
        start_date: str | None = None,
        end_date: str | None = None,
        station_tag: str | None = None,
        source_id: str | None = None,
    ) -> pd.DataFrame:
        code = normalize_province(province)
        clauses = ["province = ?"]
        params: list[Any] = [code]
        if start_date is not None:
            clauses.append("timestamp >= ?")
            params.append(f"{start_date} 00:00:00")
        if end_date is not None:
            clauses.append("timestamp <= ?")
            params.append(f"{end_date} 23:59:59")
        if station_tag is not None:
            clauses.append("station_tag = ?")
            params.append(station_tag)
        if source_id is not None:
            clauses.append("source_id = ?")
            params.append(source_id)
        cols = ", ".join(WEATHER_COLUMNS)
        sql = (
            f"SELECT {cols} FROM weather_boundary_features "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY timestamp ASC, station_tag ASC, source_id ASC"
        )
        return self._query_df(sql, tuple(params), WEATHER_COLUMNS)

    def query_calendar(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date is not None:
            clauses.append("trade_date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("trade_date <= ?")
            params.append(end_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cols = ", ".join(CALENDAR_COLUMNS)
        sql = f"SELECT {cols} FROM market_calendar {where} ORDER BY trade_date ASC"
        return self._query_df(sql, tuple(params), CALENDAR_COLUMNS)

    def query_fuel_benchmarks(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        index_code: str | None = None,
    ) -> pd.DataFrame:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date is not None:
            clauses.append("trade_date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("trade_date <= ?")
            params.append(end_date)
        if index_code is not None:
            clauses.append("index_code = ?")
            params.append(index_code)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cols = ", ".join(FUEL_COLUMNS)
        sql = (
            f"SELECT {cols} FROM macro_fuel_benchmarks {where} "
            "ORDER BY trade_date ASC, index_code ASC"
        )
        return self._query_df(sql, tuple(params), FUEL_COLUMNS)

    def query_news(
        self,
        province: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        category: str | None = None,
        keyword: str | None = None,
        source_id: str | None = None,
        include_national: bool = False,
        limit: int = 100,
    ) -> pd.DataFrame:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit 必须是正整数")
        clauses: list[str] = []
        params: list[Any] = []
        if province is not None:
            scope = normalize_news_scope(province)
            if scope == "NATIONAL":
                clauses.append("province = ?")
                params.append("NATIONAL")
            elif scope != "ALL":
                if include_national:
                    clauses.append("province IN (?, 'NATIONAL')")
                    params.append(scope)
                else:
                    clauses.append("province = ?")
                    params.append(scope)
        if start_date is not None:
            clauses.append("publish_date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("publish_date <= ?")
            params.append(end_date)
        if category is not None:
            cat = str(category).strip().lower()
            if cat not in NEWS_CATEGORIES:
                raise ValueError(f"非法资讯类别：{category!r}；可选：{NEWS_CATEGORIES}")
            clauses.append("category = ?")
            params.append(cat)
        if source_id is not None:
            clauses.append("source_id = ?")
            params.append(source_id)
        if keyword is not None and keyword.strip():
            clauses.append(
                "INSTR(LOWER(COALESCE(title,'') || ' ' || COALESCE(summary,'') || ' ' || "
                "COALESCE(doc_number,'') || ' ' || COALESCE(content,'')), ?) > 0"
            )
            params.append(keyword.strip().lower())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cols = ", ".join(NEWS_COLUMNS)
        # 先筛选再去重，最后分页。窗口排序只携带行号和键，避免复制长正文。
        sql = f"""
            WITH links AS (
                SELECT rowid AS rid, ROW_NUMBER() OVER (
                    PARTITION BY article_url(url)
                    ORDER BY length(coalesce(content, '')) DESC, doc_number IS NOT NULL DESC,
                             summary IS NOT NULL DESC, fetched_at DESC, news_id
                ) AS link_rank
                FROM market_news {where}
            ), copies AS (
                SELECT rid, ROW_NUMBER() OVER (
                    PARTITION BY coalesce(article_copy(publish_date, title, content), rid)
                    ORDER BY doc_number IS NOT NULL DESC, summary IS NOT NULL DESC, news_id
                ) AS copy_rank
                FROM market_news m JOIN links ON m.rowid = rid WHERE link_rank = 1
            )
            SELECT {cols} FROM market_news m JOIN copies ON m.rowid = rid
            WHERE copy_rank = 1
            ORDER BY publish_date DESC, published_at DESC, news_id ASC LIMIT ?
        """
        params.append(min(limit, 5000))
        return self._query_df(sql, tuple(params), NEWS_COLUMNS)

    def record_task(
        self,
        *,
        task_id: str,
        adapter_name: str,
        target_date: str,
        status: str,
        record_count: int,
        audit_notes: str = "",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        if status not in TASK_STATUSES:
            raise ValueError(f"非法任务状态：{status!r}；可选：{TASK_STATUSES}")
        if record_count < 0:
            raise ValueError("record_count 不能为负数")
        stamp = created_at or _utc_now_iso()
        record = {
            "task_id": task_id,
            "adapter_name": adapter_name,
            "target_date": target_date,
            "status": status,
            "record_count": int(record_count),
            "audit_notes": audit_notes,
            "created_at": stamp,
        }
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO task_ledger "
                "(task_id, adapter_name, target_date, status, record_count, audit_notes, created_at) "
                "VALUES (:task_id, :adapter_name, :target_date, :status, :record_count, :audit_notes, :created_at)",
                record,
            )
            conn.execute("COMMIT")
            return record
        except Exception:
            _rollback_quietly(conn)
            raise
        finally:
            conn.close()

    def list_tasks(
        self,
        *,
        adapter_name: str | None = None,
        target_date: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit 必须是正整数")
        clauses: list[str] = []
        params: list[Any] = []
        if adapter_name is not None:
            clauses.append("adapter_name = ?")
            params.append(adapter_name)
        if target_date is not None:
            clauses.append("target_date = ?")
            params.append(target_date)
        if status is not None:
            if status not in TASK_STATUSES:
                raise ValueError(f"非法任务状态：{status!r}")
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT task_id, adapter_name, target_date, status, record_count, audit_notes, created_at "
            f"FROM task_ledger {where} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        )
        params.append(min(limit, 1000))
        with closing(self.connect()) as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]
