# -*- coding: utf-8 -*-
"""同步前置登录会话: 参考 adsAutoAna「系统管理 → 登陆账号配置」自动化任务

简易/自定义同步 (以及每日自动同步) 执行前先走同一套账号登录流程:
  1. 读取 adsAutoAna 登陆账号配置中「第一套启用账号」(赛狐 + 店小秘, 按 id 升序)
  2. 强制全新登录: 清旧 Cookie/缓存/站点存储 + 关闭两站旧标签, 用全新标签打开登录页
     (校验浏览器无残留旧会话 Cookie, 不接受"已是登录态"直接放行) → 模拟登录两站
  3. 同步态: 调用 adsAutoAna 的「同步登录态」实现, 把两站登录 Cookie 落盘并设为默认账号
     - 赛狐   → adsAutoAna/data/cookies.json
     - 店小秘 → ERP system_settings.dxm_http_accounts / dxm_http_cookie 等
  4. 执行业务同步 (妙手同步 / 履约落库 / 轨迹 / 发货文档 / 邮件等)
  5. 同步完成后保留当前登录态 (不再自动调用退出接口/清理 Cookie)，供下次同步直接复用

实现方式: 通过子进程运行 server/tools/ads_auth_bridge.py (cwd = adsAutoAna),
复用其 backend.auth_flow / backend.cookies 的现成逻辑, 避免两个项目顶层
`config` 模块同名冲突。

会话生命周期由本模块串行管理: begin_sync_login() 成功后保持登录态直到
end_sync_login() 调用; 若前端异常未调用 end, 超时 (默认 10 分钟) 后下一次
begin 会先清理旧的残留登录态再重新登录。
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import Any, Dict, Optional

from server.config import BASE_DIR
from server.services.online_product_service import OnlineProductService
from server.database import get_setting

BRIDGE_SCRIPT = os.path.join(BASE_DIR, "server", "tools", "ads_auth_bridge.py")
BRIDGE_LOGIN_TIMEOUT = 300          # 秒: 两站登录 + OCR 重试预留充足时间
BRIDGE_LOGOUT_TIMEOUT = 60
SESSION_STALE_SEC = 600             # 秒: 前端异常未退出时, 超时视为残留会话
SITE_LABELS = {"sellfox": "赛狐", "dianxiaomi": "店小秘"}

_BUSY = threading.Lock()            # 登录态会话互斥 (begin 成功占用, end 释放)
_SESSION_LOCK = threading.Lock()
_ACTIVITY_LOCK = threading.Lock()
_ACTIVE_REQUESTS = 0                # 正在执行的同步步骤 HTTP 请求数


def mark_sync_request(delta: int) -> None:
    """同步步骤请求进入/离开计数 (HTTP 请求仍在执行时不允许复用登录态并发跑同步)"""
    global _ACTIVE_REQUESTS
    with _ACTIVITY_LOCK:
        _ACTIVE_REQUESTS = max(0, _ACTIVE_REQUESTS + int(delta))


def active_sync_requests() -> int:
    with _ACTIVITY_LOCK:
        return _ACTIVE_REQUESTS


def sync_activity_dep():
    """FastAPI 依赖: 标记一个同步步骤请求正在执行"""
    mark_sync_request(1)
    try:
        yield
    finally:
        mark_sync_request(-1)
_SESSION: Dict[str, Any] = {
    "active": False,       # 会话进行中 (含正在登录)
    "ready": False,        # 登录 + 同步登录态已完成, 可供同步使用
    "owner": "",           # 会话属主: frontend (页面发起) / daily (每日自动同步)
    "need_logout": False,  # 本次会话是否由系统重新登录产生 (True 结束时需退出登录)
    "started_at": 0.0,
    "started_text": "",
    "account": {},
    "message": "",
}


def _reset_session(message: str = "") -> None:
    """重置会话状态 (不动互斥锁)"""
    with _SESSION_LOCK:
        _SESSION.update(active=False, ready=False, owner="", need_logout=False,
                        started_at=0.0, started_text="", account={}, message=message)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ───────────────────────── 账号配置来源 ─────────────────────────

def ads_autoana_dir() -> str:
    """定位 adsAutoAna 项目目录 (含 backend/auth_flow.py)"""
    candidates = []
    env_dir = (os.environ.get("ADS_AUTOANA_DIR") or "").strip()
    if env_dir:
        candidates.append(env_dir)
    try:
        custom_db = (get_setting("ads_autoana_db") or "").strip()
        if custom_db:
            candidates.append(os.path.dirname(os.path.dirname(os.path.expanduser(custom_db))))
    except Exception:
        pass
    try:
        db_path = OnlineProductService.db_path()
        if db_path:
            candidates.append(os.path.dirname(os.path.dirname(os.path.abspath(db_path))))
    except Exception:
        pass
    candidates += [
        os.path.join(BASE_DIR, "..", "adsAutoAna"),
        os.path.join(BASE_DIR, "adsauto"),
        os.path.expanduser("~/Desktop/mypro/adsAutoAna"),
    ]
    for d in candidates:
        d = os.path.abspath(os.path.expanduser(d or ""))
        if d and os.path.isfile(os.path.join(d, "backend", "auth_flow.py")):
            return d
    raise RuntimeError(
        "未找到 adsAutoAna 项目目录（可通过环境变量 ADS_AUTOANA_DIR 指定）")


def _login_accounts_db() -> str:
    try:
        return OnlineProductService.db_path()
    except Exception:
        return os.path.expanduser("~/Desktop/mypro/adsAutoAna/data/ads.db")


def first_login_account() -> Optional[Dict[str, Any]]:
    """读取登陆账号配置中的第一套启用账号 (按 id 升序)"""
    path = _login_accounts_db()
    if not path or not os.path.exists(path):
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, name, sellfox_user, sellfox_pass, dxm_user, dxm_pass, enabled "
            "FROM login_account_sets WHERE enabled=1 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return {k: row[k] for k in ("id", "name", "sellfox_user", "sellfox_pass",
                                    "dxm_user", "dxm_pass")}
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()


def _public_account(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """脱敏后的账号信息 (不含密码)"""
    return {
        "id": cfg.get("id"),
        "name": cfg.get("name") or f"账号套{cfg.get('id') or ''}",
        "sellfox_user": cfg.get("sellfox_user") or "",
        "dxm_user": cfg.get("dxm_user") or "",
    }


# ───────────────────────── 子进程桥接 ─────────────────────────

def _parse_bridge_output(stdout: str) -> Optional[Dict[str, Any]]:
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return None


def _run_bridge(action: str, payload: Optional[Dict[str, Any]] = None,
                timeout: float = BRIDGE_LOGIN_TIMEOUT,
                on_progress=None) -> Dict[str, Any]:
    ads_dir = ads_autoana_dir()
    if not os.path.isfile(BRIDGE_SCRIPT):
        raise RuntimeError(f"缺少桥接脚本: {BRIDGE_SCRIPT}")
    env = os.environ.copy()
    env["ADS_AUTOANA_DIR"] = ads_dir
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    old_pp = env.get("PYTHONPATH") or ""
    env["PYTHONPATH"] = ads_dir + (os.pathsep + old_pp if old_pp else "")
    # 用独立进程组 + 逐行读取 stderr: 可实时回传阶段进度, 超时时整组强杀 (含残留子进程)
    proc = subprocess.Popen(
        [sys.executable, BRIDGE_SCRIPT, action],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=ads_dir, env=env, start_new_session=True,
    )
    out_lines: list = []
    err_lines: list = []

    def _read_out():
        try:
            for line in proc.stdout:
                out_lines.append(line)
        except Exception:      # noqa: BLE001
            pass

    def _read_err():
        try:
            for line in proc.stderr:
                if line.startswith("@@PROGRESS "):
                    if on_progress:
                        try:
                            on_progress(line[len("@@PROGRESS "):].strip())
                        except Exception:      # noqa: BLE001
                            pass
                else:
                    err_lines.append(line)
                    if len(err_lines) > 400:
                        del err_lines[:200]
        except Exception:      # noqa: BLE001
            pass

    t_out = threading.Thread(target=_read_out, daemon=True)
    t_err = threading.Thread(target=_read_err, daemon=True)
    t_out.start()
    t_err.start()
    try:
        try:
            proc.stdin.write(json.dumps(payload or {}, ensure_ascii=False))
            proc.stdin.close()
        except Exception:      # noqa: BLE001
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:      # noqa: BLE001
                try:
                    proc.kill()
                except Exception:      # noqa: BLE001
                    pass
            try:
                proc.wait(timeout=5)
            except Exception:      # noqa: BLE001
                pass
            raise RuntimeError(
                f"桥接脚本 {action} 超时（{timeout}s）已终止；若日志停在某个阶段，说明该阶段卡住")
        t_out.join(timeout=3)
        t_err.join(timeout=3)
        stdout = "".join(out_lines)
        stderr = "".join(err_lines)
        data = _parse_bridge_output(stdout)
        if data is None:
            tail = (stderr + "\n" + stdout).strip()[-400:]
            raise RuntimeError(f"登录桥接脚本无有效输出 (exit={proc.returncode}): {tail}")
        return data
    finally:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:      # noqa: BLE001
                pass


# ───────────────────────── 结果整理 ─────────────────────────

def _summarize_login(raw: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    steps = raw.get("steps") or {}
    open_res = steps.get("open") or {}
    login = steps.get("login") or {}
    sync = steps.get("sync") or {}
    sync_map = {str(s.get("key") or ""): s for s in (sync.get("sites") or [])}

    details: Dict[str, Any] = {}
    parts = []
    ok = True
    reason = ""
    for site in ("sellfox", "dianxiaomi"):
        label = SITE_LABELS[site]
        lr = login.get(site) or {}
        sr = sync_map.get(site) or {}
        login_ok = bool(lr.get("ok"))
        sync_ok = bool(sr.get("saved"))
        if login_ok:
            if lr.get("already"):
                lmsg = "已登录"
            else:
                lmsg = f"第 {lr.get('attempts') or 1} 次登录成功"
        else:
            lmsg = str(lr.get("error") or "登录失败")
        if sync_ok:
            acc = sr.get("account") or {}
            smsg = f"{acc.get('label') or '-'} {sr.get('count') or 0} 项"
        else:
            smsg = str(sr.get("error") or "未保存登录态")
        site_ok = login_ok and sync_ok
        if not site_ok:
            ok = False
            reason = reason or f"{label}: {lmsg if not login_ok else smsg}"
        details[site] = {"label": label, "login_ok": login_ok,
                         "login_msg": lmsg, "sync_ok": sync_ok, "sync_msg": smsg,
                         "ok": site_ok}
        parts.append(f"{label} {lmsg}/{smsg}")

    open_info = {
        "fresh": bool(open_res.get("fresh")),
        "cookies_cleared": int(open_res.get("cookies_cleared") or 0),
        "tabs_closed": int(open_res.get("tabs_closed") or 0),
        "old_session_retry": bool(steps.get("old_session_retry")),
    }

    if not open_res.get("ok") and not open_res.get("sites"):
        ok = False
        reason = reason or str(raw.get("error") or "打开登录页失败")
    if not open_info["fresh"]:
        ok = False
        reason = reason or "未强制全新登录(fresh)"
    raw_error = str(raw.get("error") or "").strip()
    if raw_error:
        ok = False
        reason = raw_error + (f"；{reason}" if reason else "")
    name = cfg.get("name") or f"账号套{cfg.get('id') or ''}"
    clear_text = ""
    if open_info["fresh"]:
        clear_text = (f"（已清旧 Cookie {open_info['cookies_cleared']} 项 / "
                      f"关闭旧标签 {open_info['tabs_closed']} 个"
                      + ("，并已二次清理残留旧登录态" if open_info["old_session_retry"]
                         else "") + "）")
    message = (f"第一套账号「{name}」强制全新登录并同步登录态"
               f"{'成功' if ok else '失败'}：{clear_text}" + "；".join(parts))
    if reason:
        message += f"（{reason}）"
    return {
        "ok": ok,
        "message": message[:600],
        "account": _public_account(cfg),
        "open": open_info,
        "details": details,
    }


def _summarize_logout(raw: Dict[str, Any]) -> Dict[str, Any]:
    sites = raw.get("sites") or {}
    detailed: Dict[str, Any] = {}
    parts = []
    ok = True
    for site in ("sellfox", "dianxiaomi"):
        label = SITE_LABELS[site]
        r = sites.get(site) or {}
        site_ok = bool(r.get("ok"))
        if not site_ok:
            ok = False
        msg = str(r.get("message") or r.get("error") or
                  ("已退出" if site_ok else "退出失败"))
        if r.get("skipped"):
            msg = str(r.get("message") or "无已保存登录态，跳过退出")
        detailed[site] = {"label": label, "ok": site_ok, "message": msg[:300]}
        parts.append(f"{label} {msg}")
    return {
        "ok": bool(ok and raw.get("ok", True)),
        "message": ("退出登录完成：" if ok else "退出登录存在异常：") + "；".join(parts),
        "details": detailed,
    }


# ───────────────────────── 会话生命周期 ─────────────────────────

def _force_cleanup_stale(message_note: str = "") -> Optional[Dict[str, Any]]:
    """清理残留会话 (仅当超时判定为残留时调用)"""
    try:
        raw = _run_bridge("logout", timeout=BRIDGE_LOGOUT_TIMEOUT)
        res = _summarize_logout(raw)
    except Exception as exc:        # noqa: BLE001
        res = {"ok": False, "message": f"清理残留登录态失败: {exc}"[:300]}
    if message_note:
        res["note"] = message_note
    return res


def _summarize_check(raw: Dict[str, Any]) -> Dict[str, Any]:
    """整理「登录态检查」结果"""
    sites = raw.get("sites") or {}
    details: Dict[str, Any] = {}
    parts: List[str] = []
    ok = True
    for site in ("sellfox", "dianxiaomi"):
        label = SITE_LABELS[site]
        r = sites.get(site) or {}
        site_ok = bool(r.get("ok"))
        account = str(r.get("account") or "")
        if not site_ok:
            ok = False
        msg = (f"{r.get('account_label') or label} {account}".strip() if site_ok
               else str(r.get("error") or "未登录"))
        details[site] = {"label": label, "ok": site_ok, "account": account,
                         "account_label": str(r.get("account_label") or ""),
                         "source": str(r.get("source") or "saved"),
                         "message": msg}
        parts.append(f"{label} {account or '未登录'}")
    if ok:
        message = "检测到已登录态（" + " / ".join(parts) + "），无需重新登录"
    else:
        message = "当前未登录或登录态已失效：" + "；".join(parts)
    return {"ok": ok, "message": message[:400], "details": details, "sites": sites}


def _check_existing_login() -> Dict[str, Any]:
    """先用子进程 check 动作检查当前是否已登录 (不启动浏览器/不清 Cookie)"""
    try:
        raw = _run_bridge("check", timeout=30)
    except Exception as exc:        # noqa: BLE001
        return {"ok": False,
                "message": f"检查登录态失败: {type(exc).__name__}: {exc}"[:300],
                "details": {}, "sites": {}, "error": str(exc)[:200]}
    return _summarize_check(raw)


def begin_sync_login(owner: str = "frontend", reuse: bool = True,
                     on_progress=None) -> Dict[str, Any]:
    """同步前: 用第一套启用账号登录两站并同步登录态

    - 先检查当前保存/浏览器中的两站登录态: 已登录则直接复用, 不启动 9222、
      不重新登录; 未登录或失效时才启动 9222 用第一套启用账号登录并同步登录态。
    - 页面发起的同步 (owner="frontend") 若发现上一次同步已登录就绪但未正常
      收尾 (典型: 同步中刷新/关闭页面导致 end 未调用), 直接复用当前登录态。
    - 每日自动同步 (owner="daily", reuse=False) 不复用页面会话, 遇到占用直接失败。

    返回 {ok, message, account, details, reused?, already_logged_in?}
    成功时会占用会话锁, 调用方同步结束后必须调用 end_sync_login() 释放锁;
    end_sync_login() 不再退出登录, 保留当前登录态。
    """
    owner = str(owner or "frontend")
    # 1) 会话互斥: 已有进行中的同步
    if _BUSY.locked():
        with _SESSION_LOCK:
            started = float(_SESSION.get("started_at") or 0)
            active = bool(_SESSION.get("active"))
            ready = bool(_SESSION.get("ready"))
            cur_owner = str(_SESSION.get("owner") or "")
            account = dict(_SESSION.get("account") or {})
            need_logout_cur = bool(_SESSION.get("need_logout"))
        if started and (time.time() - started) > SESSION_STALE_SEC:
            # 超时残留 (如页签被强关未调用 end): 保留当前登录态, 仅释放会话锁
            try:
                _BUSY.release()
            except RuntimeError:
                pass
            _reset_session("上次同步会话超时，已释放会话锁并保留现有登录态")
        elif (reuse and active and ready and cur_owner == owner
              and active_sync_requests() == 0):
            # 上一次同步已登录就绪但未收尾(页面刷新/中断): 复用当前登录态继续本次同步
            name = account.get("name") or f"账号套{account.get('id') or ''}"
            return {"ok": True, "reused": True,
                    "already_logged_in": not need_logout_cur,
                    "skipped_login": True,
                    "message": f"已复用进行中的同步登录态（账号「{name}」）",
                    "account": account, "details": {},
                    "open": {"fresh": False, "cookies_cleared": 0, "tabs_closed": 0,
                             "old_session_retry": False, "reused": True}}
        else:
            hint = "（上一步同步仍在执行）" if active_sync_requests() else ""
            return {"ok": False,
                    "message": f"已有同步任务正在登录/执行中，请稍后再试{hint}",
                    "account": {}, "details": {}}
    if not _BUSY.acquire(blocking=False):
        return {"ok": False, "message": "已有同步任务正在登录/执行中，请稍后再试",
                "account": {}, "details": {}}

    try:
        # 2) 先检查当前登录态: 已登录则直接复用, 不启动 9222 / 不重新登录
        if on_progress:
            try:
                on_progress("正在验证赛狐 / 店小秘当前登录态（只读探测，约几秒）…")
            except Exception:      # noqa: BLE001
                pass
        check = _check_existing_login()
        if check.get("ok"):
            started_text = _now()
            sites_info = check.get("details") or {}
            sf_account = str((sites_info.get("sellfox") or {}).get("account") or "")
            dxm_account = str((sites_info.get("dianxiaomi") or {}).get("account") or "")
            account = {
                "name": f"已登录（{sf_account or '-'} / {dxm_account or '-'}）",
                "sellfox_user": sf_account,
                "dxm_user": dxm_account,
            }
            with _SESSION_LOCK:
                _SESSION.update(active=True, ready=True, owner=owner,
                                started_at=time.time(), started_text=started_text,
                                account=account, message=check.get("message") or "",
                                need_logout=False)
            return {"ok": True, "already_logged_in": True, "skipped_login": True,
                    "reused": False, "message": check.get("message") or "",
                    "account": account, "details": check.get("details") or {},
                    "open": {"fresh": False, "cookies_cleared": 0, "tabs_closed": 0,
                             "old_session_retry": False, "reused": False,
                             "checked": True}}

        # 3) 未登录: 读取第一套启用账号, 再启动 9222 完成登录+同步登录态
        cfg = first_login_account()
        if not cfg:
            _BUSY.release()
            return {"ok": False,
                    "message": "没有启用的登陆账号配置（系统管理 → 登陆账号配置）",
                    "account": {}, "details": {}}
        if not (cfg.get("sellfox_user") and cfg.get("sellfox_pass")
                and cfg.get("dxm_user") and cfg.get("dxm_pass")):
            _BUSY.release()
            return {"ok": False,
                    "message": "第一套账号配置不完整（赛狐/店小秘的账号与密码均需填写）",
                    "account": _public_account(cfg), "details": {}}

        started_text = _now()
        with _SESSION_LOCK:
            _SESSION.update(active=True, ready=False, owner=owner,
                            started_at=time.time(), started_text=started_text,
                            account=_public_account(cfg),
                            message=f"{check.get('message') or '未登录'}，正在启动 9222 登录并同步登录态…",
                            need_logout=True)

        # 3) 子进程完成: 打开登录页 → 登录 → 同步登录态 → 设默认账号
        payload = {
            "sellfox_user": cfg.get("sellfox_user") or "",
            "sellfox_pass": cfg.get("sellfox_pass") or "",
            "dxm_user": cfg.get("dxm_user") or "",
            "dxm_pass": cfg.get("dxm_pass") or "",
        }
        raw = _run_bridge("login", payload, timeout=BRIDGE_LOGIN_TIMEOUT,
                          on_progress=on_progress)
        summary = _summarize_login(raw, cfg)
        if not summary.get("ok"):
            # 登录/同步态失败: 桥接脚本已清理本次产生的部分登录态, 这里只释放会话锁
            summary["cleanup"] = raw.get("cleanup") or {}
            _BUSY.release()
            _reset_session(summary.get("message") or "")
        else:
            with _SESSION_LOCK:
                _SESSION["ready"] = True
                _SESSION["need_logout"] = True
                _SESSION["message"] = summary.get("message") or ""
            summary["already_logged_in"] = False
            summary["skipped_login"] = False
            summary["login_check"] = check.get("message") or ""
        return summary
    except Exception as exc:        # noqa: BLE001
        # 子进程超时/异常中断: 不确定登录到哪一步, 只清浏览器侧登录态,
        # 不调用退出接口 (避免误删原有已保存的账号)
        try:
            _run_bridge("clear", timeout=BRIDGE_LOGOUT_TIMEOUT)
        except Exception:
            pass
        try:
            if _BUSY.locked():
                _BUSY.release()
        except RuntimeError:
            pass
        msg = f"登录第一套账号异常: {type(exc).__name__}: {exc}"[:400]
        _reset_session(msg)
        return {"ok": False, "message": msg, "account": {}, "details": {}}


def end_sync_login() -> Dict[str, Any]:
    """同步完成后: 释放同步登录会话锁并保留当前登录态 (不退出登录, 幂等)"""
    with _SESSION_LOCK:
        active = bool(_SESSION.get("active"))
        started = float(_SESSION.get("started_at") or 0)
        started_text = str(_SESSION.get("started_text") or "")
        account = dict(_SESSION.get("account") or {})
    if not active and not _BUSY.locked():
        return {"ok": True, "skipped_logout": True,
                "message": "当前没有进行中的同步登录态，无需处理",
                "details": {}}
    try:
        if _BUSY.locked():
            _BUSY.release()
    except RuntimeError:
        pass
    finished = _now()
    duration = int(max(0.0, time.time() - started)) if started else 0
    res: Dict[str, Any] = {
        "ok": True, "skipped_logout": True,
        "message": "同步完成，保留当前登录态（不退出登录）",
        "details": {},
    }
    _reset_session(res["message"])
    res["account"] = account
    res["started_at"] = started_text
    res["duration_s"] = duration
    res["finished_at"] = finished
    return res


def sync_login_status() -> Dict[str, Any]:
    """当前同步登录会话状态"""
    with _SESSION_LOCK:
        active = bool(_SESSION.get("active"))
        return {
            "active": active,
            "ready": bool(_SESSION.get("ready")),
            "need_logout": bool(_SESSION.get("need_logout")),
            "owner": _SESSION.get("owner") or "",
            "started_at": _SESSION.get("started_text") or "",
            "account": dict(_SESSION.get("account") or {}),
            "message": _SESSION.get("message") or "",
        }
