"""按复盘快照与数据到达情况写入本地预览。"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from powerkit.models import canonical_json
from powerkit.storage import PowerStorage


def _utc(value):
    if value.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return value.astimezone(UTC)


def _record(
    db,
    *,
    rule_id,
    market,
    portfolio_id,
    delivery_date,
    run_id,
    metric,
    threshold,
    message,
    now,
    cooldown,
    kind,
):
    if cooldown <= timedelta(0):
        raise ValueError("冷却时间须大于零")
    scope = canonical_json([rule_id, market, portfolio_id, delivery_date, run_id, kind])
    # 以最近一次实际触发为起点，跨整点也不重复提醒。
    last = db.execute(
        """SELECT created_at FROM alerts
        WHERE rule_id=? AND market=? AND portfolio_id=? AND delivery_date=?
        AND run_id IS ? AND substr(dedup_key,1,length(?))=?
        ORDER BY created_at DESC LIMIT 1""",
        (rule_id, market, portfolio_id, delivery_date, run_id, scope, scope),
    ).fetchone()
    if last and now - datetime.fromisoformat(last[0]) < cooldown:
        return None
    stamp = now.isoformat(timespec="microseconds")
    row = {
        "id": uuid4().hex,
        "rule_id": rule_id,
        "dedup_key": scope + stamp,
        "market": market,
        "portfolio_id": portfolio_id,
        "delivery_date": delivery_date,
        "run_id": run_id,
        "severity": "warning",
        "metric_value": metric,
        "threshold_value": threshold,
        "message": message,
        "created_at": stamp,
    }
    db.execute(
        """INSERT INTO alerts
        (id,rule_id,dedup_key,market,portfolio_id,delivery_date,run_id,severity,
         metric_value,threshold_value,message,created_at)
        VALUES (:id,:rule_id,:dedup_key,:market,:portfolio_id,:delivery_date,:run_id,
        :severity,:metric_value,:threshold_value,:message,:created_at)""",
        row,
    )
    return row


def check_threshold(
    storage: PowerStorage,
    run_id: str,
    rule_id: str,
    threshold: Decimal | str,
    *,
    now=None,
    cooldown=timedelta(hours=1),
) -> dict | None:
    limit = Decimal(threshold)
    if not limit.is_finite() or isinstance(threshold, float):
        raise ValueError("阈值须为有限十进制数")
    with storage.preview_transaction() as db:
        row = db.execute(
            "SELECT result_json FROM runs WHERE id=? AND operation='review'", (run_id,)
        ).fetchone()
        if not row:
            raise ValueError("未找到复盘快照")
        snap = json.loads(row[0])
        summary = snap["result"]["summary"]
        if rule_id == "rt_deviation_mwh_abs_above":
            value = Decimal(summary["rt_deviation_mwh"]).copy_abs()
            label = "实时净偏差绝对值（MWh）"
        elif rule_id == "spread_effect_above":
            value = Decimal(summary["spread_effect"])
            label = "价差影响（元）"
        else:
            raise ValueError("未知阈值规则")
        if value <= limit:
            return None
        return _record(
            db,
            rule_id=rule_id,
            market=snap["market"],
            portfolio_id=snap["portfolio_id"],
            delivery_date=snap["delivery_date"],
            run_id=run_id,
            kind="review_v1",
            metric=str(value),
            threshold=str(limit),
            message=f"{label} {value} 超过阈值 {limit}",
            now=_utc(now or datetime.now(UTC)),
            cooldown=cooldown,
        )


def check_missing(
    storage: PowerStorage,
    *,
    market: str,
    portfolio_id: str,
    delivery_date: str,
    cutoff: datetime,
    kind="review_v1",
    now=None,
    cooldown=timedelta(hours=1),
) -> dict | None:
    current = _utc(now or datetime.now(UTC))
    if current <= _utc(cutoff):
        return None
    with storage.preview_transaction() as db:
        if db.execute(
            """SELECT 1 FROM datasets WHERE status='valid'
            AND json_extract(meta_json,'$.market')=?
            AND json_extract(meta_json,'$.portfolio_id')=?
            AND json_extract(meta_json,'$.delivery_date')=?
            AND json_extract(meta_json,'$.kind')=? LIMIT 1""",
            (market, portfolio_id, delivery_date, kind),
        ).fetchone():
            return None
        return _record(
            db,
            rule_id="data_missing_after_cutoff",
            market=market,
            portfolio_id=portfolio_id,
            delivery_date=delivery_date,
            run_id=None,
            kind=kind,
            metric=current.isoformat(),
            threshold=cutoff.isoformat(),
            message=f"{delivery_date} 的 {kind} 已过截止时间 {cutoff.isoformat()}，仍缺有效数据",
            now=current,
            cooldown=cooldown,
        )
