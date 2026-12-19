# -*- coding: utf-8 -*-
"""订单同步任务详细日志 (自定义 / 近1日 / 直接点击同步 共用)

每个同步任务通过 task_id 归集实时日志:
  POST /api/orders/sync/task/start   创建任务日志
  POST /api/orders/sync/task/log     追加一条前端日志 (如登录阶段)
  POST /api/orders/sync/task/end     写入任务结束标记
  GET  /api/orders/sync/task/logs    增量读取 (after_id) 供弹窗滚动展示
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime
from typing import Any, Dict, List

from server.database import get_db_connection

_LOCK = threading.Lock()
_ENSURED = False

_SCHEMA = """
CREATE TABLE IF NOT EXISTS order_sync_task_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    message     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_sync_task_logs_task
    ON order_sync_task_logs(task_id, id);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ensure(conn) -> None:
    global _ENSURED
    if _ENSURED:
        return
    with _LOCK:
        if not _ENSURED:
            conn.executescript(_SCHEMA)
            conn.commit()
            _ENSURED = True


def create_task(trigger: str = "") -> Dict[str, Any]:
    task_id = uuid.uuid4().hex[:16]
    started = _now()
    return {"task_id": task_id, "trigger": str(trigger or "manual")[:40],
            "started_at": started}


def add_log(task_id: str, message: str) -> int:
    tid = str(task_id or "").strip()[:64]
    text = str(message or "").strip()[:1500]
    if not tid or not text:
        return 0
    conn = get_db_connection()
    try:
        _ensure(conn)
        cur = conn.execute(
            "INSERT INTO order_sync_task_logs(task_id, created_at, message) "
            "VALUES(?,?,?)", (tid, _now(), text))
        conn.commit()
        return int(cur.lastrowid)
    except Exception:                   # noqa: BLE001
        return 0
    finally:
        conn.close()


def list_logs(task_id: str, after_id: int = 0, limit: int = 500) -> Dict[str, Any]:
    tid = str(task_id or "").strip()[:64]
    after = int(after_id or 0)
    limit = max(1, min(int(limit or 500), 1000))
    if not tid:
        return {"task_id": "", "items": [], "last_id": after, "total": 0}
    conn = get_db_connection()
    try:
        _ensure(conn)
        rows = conn.execute(
            "SELECT id, task_id, created_at, message FROM order_sync_task_logs "
            "WHERE task_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
            (tid, after, limit)).fetchall()
        items = [dict(r) for r in rows]
        last_id = int(items[-1]["id"]) if items else after
        total = conn.execute(
            "SELECT COUNT(1) AS c FROM order_sync_task_logs WHERE task_id = ?",
            (tid,)).fetchone()["c"]
        return {"task_id": tid, "items": items, "last_id": last_id,
                "total": int(total or 0)}
    except Exception:                   # noqa: BLE001
        return {"task_id": tid, "items": [], "last_id": after, "total": 0}
    finally:
        conn.close()
