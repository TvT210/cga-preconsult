"""阈值快照审计（A-14）。

采集质量的判定标准（单题几秒算秒答、平均几秒算偏快）是可配置项。
配置在 `config.yaml` 或环境变量里，没有版本也没有时间——改一次，
全系统的判定口径就变了，事后无法回答「这份报告当时按哪套标准判的」。

这里验三件事：
1. 第一次启动会写一条快照；
2. 阈值没变时重复启动不再写（否则审计表被重启刷满）；
3. 阈值变了要写新的，且前后值都在记录里。
"""

from __future__ import annotations

from app.db.base import SessionLocal
from app.db.models import AuditLog
from app.services.audit import QUALITY_THRESHOLD_ACTION, record_threshold_snapshot
from app.services.collection_quality import Thresholds


def _clear(db) -> None:
    db.query(AuditLog).filter(AuditLog.action == QUALITY_THRESHOLD_ACTION).delete()
    db.commit()


def _count(db) -> int:
    return db.query(AuditLog).filter(AuditLog.action == QUALITY_THRESHOLD_ACTION).count()


def test_snapshot_written_once_and_not_repeated():
    db = SessionLocal()
    try:
        _clear(db)
        first = record_threshold_snapshot(db, Thresholds())
        assert first is not None
        assert first.detail["source"] == "default"

        # 同一套阈值再启动一次：不写
        assert record_threshold_snapshot(db, Thresholds()) is None
        assert _count(db) == 1
    finally:
        db.close()


def test_changed_threshold_writes_new_entry():
    db = SessionLocal()
    try:
        _clear(db)
        record_threshold_snapshot(db, Thresholds())
        changed = Thresholds(fast_item_seconds=10.0, source="config")
        entry = record_threshold_snapshot(db, changed)

        assert entry is not None
        assert entry.detail["fast_item_seconds"] == 10.0
        assert entry.detail["source"] == "config"
        assert _count(db) == 2
    finally:
        db.close()


def test_only_source_change_also_recorded():
    """数值没动但来源从默认值变成配置值，说明有人显式配了一遍，同样要留痕。"""
    db = SessionLocal()
    try:
        _clear(db)
        record_threshold_snapshot(db, Thresholds())
        entry = record_threshold_snapshot(db, Thresholds(source="config"))

        assert entry is not None
        assert _count(db) == 2
    finally:
        db.close()
