"""本地邮件库 (网易邮箱大师 MailMaster) — LocalMailService

服务器 IMAP 只剩近一个月的邮件时, 更早的邮件通常只在本机客户端的缓存库里。
本服务只读 MailMaster 的 SQLite (mail.db) 提供同样的「列表 + 发件人过滤」能力。

默认自动定位: ~/Library/Containers/com.netease.macmail/Data/Library/Application Support/data/<账号>_<id>/mail.db
可在设置里用 mail_local_db 指定路径, mail_local_enabled 控制是否启用。
"""
import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from server.database import get_setting, set_setting

_DATA_DIR = os.path.expanduser(
    "~/Library/Containers/com.netease.macmail/Data/Library/Application Support/data")


def _to_dt(ms: Any) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(ms) / 1000)
    except Exception:
        return None


class LocalMailService:

    @staticmethod
    def get_config() -> Dict[str, Any]:
        return {
            "enabled": bool(get_setting("mail_local_enabled") if get_setting("mail_local_enabled") is not None else True),
            "db_path": str(get_setting("mail_local_db") or ""),
        }

    @staticmethod
    def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
        if "enabled" in (patch or {}):
            set_setting("mail_local_enabled", bool(patch["enabled"]))
        if "db_path" in (patch or {}):
            set_setting("mail_local_db", str(patch["db_path"] or "").strip())
        return LocalMailService.get_config()

    @staticmethod
    def detect_db_path(account: str = "") -> str:
        """按账号在 MailMaster 数据目录里找 <账号>_<id>/mail.db"""
        if not os.path.isdir(_DATA_DIR):
            return ""
        acct = (account or "").split("@")[0]
        cands = []
        for name in os.listdir(_DATA_DIR):
            p = os.path.join(_DATA_DIR, name, "mail.db")
            if os.path.isfile(p):
                cands.append((name, p))
        if not cands:
            return ""
        if acct:
            for name, p in cands:
                if name.startswith(acct):
                    return p
        return cands[0][1]

    @staticmethod
    def db_path(account: str = "") -> str:
        cfg = LocalMailService.get_config()
        if cfg["db_path"] and os.path.isfile(cfg["db_path"]):
            return cfg["db_path"]
        return LocalMailService.detect_db_path(account)

    @staticmethod
    def _connect(path: str):
        import sqlite3
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)

    @staticmethod
    def status(account: str = "") -> Dict[str, Any]:
        cfg = LocalMailService.get_config()
        path = LocalMailService.db_path(account)
        if not cfg["enabled"]:
            return {"ok": False, "enabled": False, "path": path, "error": "本地邮件库未启用"}
        if not path:
            return {"ok": False, "enabled": True, "path": "", "error": "未找到本地邮件库 (网易邮箱大师)"}
        try:
            con = LocalMailService._connect(path)
            try:
                total = con.execute(
                    "SELECT COUNT(1) FROM MailMeta WHERE IFNULL(Deleted,0)=0").fetchone()[0]
                boxes = [dict(zip(("id", "name", "type"), r)) for r in con.execute(
                    "SELECT Id, DisplayName, Type FROM Mailbox")]
            finally:
                con.close()
            return {"ok": True, "enabled": True, "path": path, "total": total,
                    "mailboxes": boxes}
        except Exception as exc:
            return {"ok": False, "enabled": True, "path": path,
                    "error": f"{exc.__class__.__name__}: {exc}"}

    @staticmethod
    def list_messages(limit: int = 20, mailbox: str = "收件箱", keyword: str = "",
                      senders: Optional[List[str]] = None, since: str = "",
                      account: str = "") -> Dict[str, Any]:
        cfg = LocalMailService.get_config()
        if not cfg["enabled"]:
            raise ValueError("本地邮件库未启用")
        path = LocalMailService.db_path(account)
        if not path:
            raise ValueError("未找到本地邮件库 (网易邮箱大师)")
        con = LocalMailService._connect(path)
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(MailMeta)")]
            has_summary = "Summary" in cols
            sql = ("SELECT m.LocalId, m.Subject, m.Froms, m.OrigDate, m.Unread, m.Mailbox, "
                   + ("m.Summary" if has_summary else "'' AS Summary")
                   + " FROM MailMeta m WHERE IFNULL(m.Deleted,0)=0")
            params: List[Any] = []
            if mailbox and mailbox.upper() != "ALL":
                sql += (" AND m.Mailbox IN (SELECT Id FROM Mailbox WHERE DisplayName = ?)")
                params.append(mailbox)
            if since:
                try:
                    ts = int(datetime.strptime(since[:10], "%Y-%m-%d").timestamp() * 1000)
                    sql += " AND m.OrigDate >= ?"
                    params.append(ts)
                except Exception:
                    pass
            sql += " ORDER BY m.OrigDate DESC"
            rows = con.execute(sql, params).fetchall()
        finally:
            con.close()

        want = [s.lower() for s in (senders or [])]
        kw = (keyword or "").strip().lower()
        hits: Dict[str, int] = {s: 0 for s in want}
        items: List[Dict[str, Any]] = []
        for r in rows:
            try:
                frm = json.loads(r[2] or "{}")
                mail = str(frm.get("mail") or "")
                name = str(frm.get("name") or "")
            except Exception:
                mail, name = str(r[2] or ""), ""
            from_text = f"{name} <{mail}>" if name else mail
            low = from_text.lower()
            if want:
                matched = False
                for s in want:
                    if s in low:
                        hits[s] += 1
                        matched = True
                if not matched:
                    continue
            if kw and kw not in str(r[1] or "").lower() and kw not in low:
                continue
            dt = _to_dt(r[3])
            items.append({
                "uid": str(r[0]),
                "subject": str(r[1] or ""),
                "from": from_text,
                "to": "",
                "date": dt.strftime("%a, %d %b %Y %H:%M:%S") if dt else "",
                "unread": bool(r[4]),
                "mailbox": str(r[5] or ""),
                "summary": str(r[6] or "")[:160],
                "source": "local",
            })
        matched = len(items)
        items = items[:max(1, int(limit))]
        return {"mailbox": mailbox or "ALL", "total": len(rows), "matched": matched,
                "sender_hits": hits, "source": "local", "items": items}
