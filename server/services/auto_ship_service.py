"""
每日自动发货定时任务 (AutoShipService)
- 每天 20:30 (auto_ship_time) 自动执行一次: 筛选待发货且剩余发货时间 <= 5 小时
  (auto_ship_hours, 含已超时) 的订单, 逐单调用店小秘 shipGoods 发货。
- 每单成功后更新本地订单/包裹/妙手状态为已发货并清除发货倒计时 (ship_order_via_dxm 内完成,
  本服务再做一次 fm_orders 状态兜底更新)。
- 每次执行及每一单结果都落库 auto_ship_runs / auto_ship_logs, 并打印日志。
- 系统设置键: auto_ship_enabled (默认开启, 0/false 关闭), auto_ship_time (默认 20:30),
  auto_ship_hours (默认 5), auto_ship_last_run (最近一次执行摘要)。
"""
import math
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List

from server.database import get_db_connection, get_setting, set_setting

K_ENABLED = "auto_ship_enabled"
K_TIME = "auto_ship_time"
K_HOURS = "auto_ship_hours"
K_LAST_RUN = "auto_ship_last_run"

DEFAULTS = {
    "enabled": True,
    "time": "20:30",
    "hours": 5.0,
}

_RUN_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {"running": False, "last_run": None, "last_result": None}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _truthy(v: Any, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


class AutoShipService:

    @staticmethod
    def get_config() -> Dict[str, Any]:
        raw_enabled = get_setting(K_ENABLED)
        enabled = DEFAULTS["enabled"] if raw_enabled in (None, "") else _truthy(raw_enabled, True)
        raw_time = str(get_setting(K_TIME) or DEFAULTS["time"]).strip()
        if len(raw_time.split(":")) != 2:
            raw_time = DEFAULTS["time"]
        try:
            hours = float(get_setting(K_HOURS) or DEFAULTS["hours"])
        except (TypeError, ValueError):
            hours = DEFAULTS["hours"]
        if hours <= 0:
            hours = DEFAULTS["hours"]
        return {"enabled": bool(enabled), "time": raw_time, "hours": hours}

    @staticmethod
    def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
        """人工保存配置: enabled(bool) / time(HH:MM) / hours(0.1~240)"""
        patch = patch or {}
        if "enabled" in patch:
            set_setting(K_ENABLED, "1" if _truthy(patch.get("enabled"), False) else "0")
        if "time" in patch:
            t = str(patch.get("time") or "").strip()
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", t):
                raise ValueError("执行时间格式应为 HH:MM")
            hh, mm = t.split(":")
            set_setting(K_TIME, f"{int(hh):02d}:{mm}")
        if "hours" in patch:
            try:
                hours = float(patch.get("hours"))
            except (TypeError, ValueError):
                raise ValueError("剩余小时数需为数字")
            if not math.isfinite(hours) or hours <= 0 or hours > 240:
                raise ValueError("剩余小时数需在 0~240 之间")
            set_setting(K_HOURS, str(hours))
        return AutoShipService.get_config()

    @staticmethod
    def candidate_orders(hours: float) -> List[Dict[str, Any]]:
        """待发货且剩余发货时间 <= hours 小时 (含已超时) 的订单, 按截止时间升序"""
        now = datetime.now()
        threshold = now + timedelta(hours=float(hours))
        conn = get_db_connection()
        try:
            rows = conn.execute("""
                SELECT o.id AS order_id, o.order_sn, o.order_status,
                       o.order_status_text, d.deadline_at
                  FROM fm_orders o
                  JOIN dxm_order_deadlines d ON d.order_no = o.order_sn
                 WHERE o.order_status = 'wait_seller_send'
                   AND IFNULL(o.order_sn, '') <> ''
                   AND IFNULL(d.deadline_at, '') <> ''
                 ORDER BY d.deadline_at ASC
            """).fetchall()
        finally:
            conn.close()
        out: List[Dict[str, Any]] = []
        for r in rows:
            raw_dl = str(r["deadline_at"] or "").strip()
            try:
                dl = datetime.strptime(raw_dl[:19], "%Y-%m-%d %H:%M:%S")
            except (TypeError, ValueError):
                continue
            if dl > threshold:
                continue
            remain = int((dl - now).total_seconds() // 60)
            out.append({
                "order_id": int(r["order_id"]),
                "order_sn": str(r["order_sn"] or ""),
                "order_status": str(r["order_status"] or ""),
                "order_status_text": str(r["order_status_text"] or ""),
                "deadline_at": raw_dl[:19],
                "remaining_minutes": remain,
            })
        return out

    @staticmethod
    def _create_run(trigger: str, hours: float) -> int:
        conn = get_db_connection()
        try:
            cur = conn.execute(
                "INSERT INTO auto_ship_runs (trigger_type, hours, started_at, status) "
                "VALUES (?,?,?,?)",
                (trigger, hours, _now(), "running"))
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    @staticmethod
    def _finish_run(run_id: int, started_dt: datetime, total: int, success: int,
                    failed: int, status: str, message: str = "") -> None:
        finished = _now()
        duration = max(0, int((datetime.now() - started_dt).total_seconds()))
        conn = get_db_connection()
        try:
            conn.execute(
                "UPDATE auto_ship_runs SET finished_at=?, duration_s=?, total=?, success=?, "
                "failed=?, status=?, message=? WHERE id=?",
                (finished, duration, total, success, failed, status, message[:1000], run_id))
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _insert_order_log(run_id: int, trigger: str, order: Dict[str, Any],
                          status: str, message: str,
                          tracking_no: str = "", shipped_at: str = "") -> None:
        conn = get_db_connection()
        try:
            conn.execute(
                "INSERT INTO auto_ship_logs (run_id, trigger_type, order_id, order_sn, "
                "deadline_at, remaining_minutes, status, message, tracking_no, shipped_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (run_id, trigger, int(order.get("order_id") or 0),
                 str(order.get("order_sn") or ""), str(order.get("deadline_at") or ""),
                 int(order.get("remaining_minutes") or 0), status, message[:1000],
                 tracking_no or "", shipped_at or ""))
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _ensure_shipped_status(order_id: int, order_sn: str) -> None:
        """兜底确认本地订单状态已更新为已发货 (ship_order_via_dxm 内已主更新)"""
        conn = get_db_connection()
        try:
            conn.execute(
                "UPDATE fm_orders SET order_status='wait_receiver_confirm', "
                "order_status_text='已发货', updated_at=? "
                "WHERE id=? AND order_status='wait_seller_send'",
                (_now(), int(order_id)))
            conn.execute(
                "UPDATE fm_packages SET package_status='wait_receiver_confirm', "
                "package_status_text='已发货', updated_at=? "
                "WHERE order_sn=? AND package_status='wait_seller_send'",
                (_now(), order_sn))
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def run_once(trigger: str = "scheduled") -> Dict[str, Any]:
        """执行一次自动发货: 逐单发货并记录日志 (串行, 单失败不影响后续订单)"""
        if not _RUN_LOCK.acquire(blocking=False):
            return {"ok": False, "skipped": True, "msg": "上一次自动发货仍在执行"}
        _STATE["running"] = True
        started_dt = datetime.now()
        started_at = started_dt.strftime("%Y-%m-%d %H:%M:%S")
        cfg = AutoShipService.get_config()
        hours = float(cfg["hours"])
        run_id = 0
        candidates: List[Dict[str, Any]] = []
        success = 0
        failed = 0
        status = "failed"
        message = ""
        order_logs: List[Dict[str, Any]] = []
        try:
            candidates = AutoShipService.candidate_orders(hours)
            run_id = AutoShipService._create_run(trigger, hours)
            print(f"[AutoShip] 开始自动发货 [{trigger}] 共 {len(candidates)} 单 (剩余 <= {hours:g} 小时)")
            if not candidates:
                status = "success"
                message = "无符合条件的待发货订单"
            else:
                from server.services.dxm_submit_service import ship_order_via_dxm
                for o in candidates:
                    oid = int(o["order_id"])
                    sn = o["order_sn"]
                    try:
                        res = ship_order_via_dxm(oid) or {}
                        AutoShipService._ensure_shipped_status(oid, sn)
                        success += 1
                        tracking = str(res.get("tracking_no") or "")
                        shipped_at = str(res.get("shipped_at") or "")
                        msg = "发货成功" + (f"，运单号 {tracking}" if tracking else "")
                        AutoShipService._insert_order_log(
                            run_id, trigger, o, "success", msg, tracking, shipped_at)
                        order_logs.append({"order_id": oid, "order_sn": sn,
                                           "status": "success", "message": msg})
                        print(f"[AutoShip] ✅ {sn} {msg}")
                    except Exception as exc:      # noqa: BLE001
                        failed += 1
                        msg = str(exc)[:500] or "发货失败"
                        AutoShipService._insert_order_log(
                            run_id, trigger, o, "failed", msg)
                        order_logs.append({"order_id": oid, "order_sn": sn,
                                           "status": "failed", "message": msg})
                        print(f"[AutoShip] ❌ {sn} 发货失败: {msg}")
                status = "success" if failed == 0 else ("partial" if success else "failed")
                message = f"共 {len(candidates)} 单：成功 {success}，失败 {failed}"
        except Exception as exc:                  # noqa: BLE001
            status = "failed"
            message = f"执行异常: {str(exc)[:500]}"
            print(f"[AutoShip] ❌ 执行异常: {message}")
        finally:
            finished_at = _now()
            if run_id:
                try:
                    AutoShipService._finish_run(
                        run_id, started_dt, len(candidates), success, failed, status, message)
                except Exception as exc:          # noqa: BLE001
                    print(f"[AutoShip] ⚠️ 写入执行汇总失败: {exc}")
            last_payload = {
                "date": started_dt.strftime("%Y-%m-%d"),
                "started_at": started_at, "finished_at": finished_at,
                "trigger": trigger, "hours": hours,
                "total": len(candidates), "success": success, "failed": failed,
                "status": status, "message": message,
            }
            try:
                set_setting(K_LAST_RUN, last_payload)
            except Exception as exc:              # noqa: BLE001
                print(f"[AutoShip] ⚠️ 写入最近执行状态失败: {exc}")
            _STATE["running"] = False
            _STATE["last_run"] = last_payload
            _STATE["last_result"] = last_payload
            _RUN_LOCK.release()
        return {"ok": status in ("success", "partial"), "run_id": run_id,
                "trigger": trigger, "hours": hours, "total": len(candidates),
                "success": success, "failed": failed, "status": status,
                "message": message, "orders": order_logs}

    @staticmethod
    def maybe_trigger_scheduled() -> bool:
        """调度心跳 (每60s): 开关开启 + 到达每日时间 + 今天未执行 → 后台线程执行"""
        if _RUN_LOCK.locked() or _STATE["running"]:
            return False
        cfg = AutoShipService.get_config()
        if not cfg["enabled"]:
            return False
        now = datetime.now()
        try:
            hh, mm = str(cfg["time"] or "20:30").split(":")[:2]
            due = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        except Exception:
            due = now.replace(hour=20, minute=30, second=0, microsecond=0)
        if now < due:
            return False
        last = get_setting(K_LAST_RUN)
        if isinstance(last, dict) and str(last.get("date") or "") == now.strftime("%Y-%m-%d"):
            return False
        threading.Thread(target=AutoShipService.run_once,
                         kwargs={"trigger": "scheduled"}, daemon=True).start()
        return True

    @staticmethod
    def recent_logs(limit: int = 100) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 100), 500))
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM auto_ship_logs ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    @staticmethod
    def recent_runs(limit: int = 30) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 30), 200))
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM auto_ship_runs ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    @staticmethod
    def get_status() -> Dict[str, Any]:
        cfg = AutoShipService.get_config()
        try:
            matched = len(AutoShipService.candidate_orders(cfg["hours"]))
        except Exception:
            matched = 0
        return {
            "config": cfg,
            "running": bool(_STATE["running"]),
            "last_run": _STATE["last_run"] or get_setting(K_LAST_RUN),
            "matched_now": matched,
        }
