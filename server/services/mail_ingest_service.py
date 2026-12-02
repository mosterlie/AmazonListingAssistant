"""邮件订单落库 — MailIngestService

把「指定发件人」的邮件抓下来, 解析成结构化字段存进 mail_messages, 供页面查询:
  source/uid/收件时间/发件人/主题/订单号/SKU/商品标题/数量/金额/正文/原始字段

数据来源:
  1) IMAP 服务器 (近邮件)
  2) 网易邮箱大师本地缓存 (服务器已清理的历史邮件)
重复抓取按 (source, uid) 去重。
"""
import json
import re
import threading
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional

from server.database import get_db_connection, get_setting, set_setting
from server.services.local_mail_service import LocalMailService
from server.services.mail_fetch_service import MailFetchService

_SYNC_DEFAULTS = {"enabled": True, "time": "02:30", "days": 20}
_SYNC_LOCK = threading.Lock()
_SYNC_STATE: Dict[str, Any] = {"running": False, "trigger": "", "started_at": ""}

_UNI_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_ORDER_RE = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
_SUBJECT_RE = re.compile(r"^[^：:]{0,16}[：:]\s*(.+)$")
_QTY_RE = re.compile(r"(?:数量|個数)\s*[:：]?\s*(\d+)\s*(?:個|点)?")
_AMOUNT_RE = re.compile(
    r"(?:合計|小計|お支払い金額|价格|商品金额|价格合计)[^0-9￥¥]{0,12}[￥¥]?\s*([\d][\d,]*)")
_COND_RE = re.compile(r"(?:商品状况|商品の状態|商品状態)\s*[:：]\s*([^\s]+)")
_SKU_BODY_RE = re.compile(r"\bSKU\s*[:：]\s*([^\s]+)")
_PRICE_RE = re.compile(r"(?:价格|価格|商品価格)\s*[:：]\s*[￥¥]?\s*([\d,]+)")
_TAX_RE = re.compile(r"(?:税费|税金|消費税|税)\s*[:：]\s*[￥¥]?\s*([\d,]+)")
_POINTS_RE = re.compile(r"(?:授予的亚马逊积分|亚马逊积分|ポイント)\s*[:：]\s*([\d,]+)")
_FEE_RE = re.compile(r"(?:亚马逊所收费用|亚马逊费用|手数料)\s*[:：]\s*[(（]?\s*[￥¥]?\s*([\d,]+)")
_PROFIT_RE = re.compile(r"(?:您的收益|收益|利益)\s*[:：]\s*[￥¥]?\s*([\d,]+)")


def _num(v: Any) -> str:
    """只保留数字 (去掉 ￥/¥/逗号/空格/括号)"""
    t = re.sub(r"[^\d.-]", "", str(v or ""))
    return t.strip(".-") if t.strip(".-") == "" else t


def _norm_mid(s: Any) -> str:
    """Message-ID 归一化: 去尖括号/空白/大小写 (IMAP 带 <>, 本地库不带)"""
    return str(s or "").strip().strip("<>").strip().lower()


def _unescape(s: Any) -> str:
    """Amazon 主题/正文里的 \\uXXXX 转成真字符"""
    return _UNI_RE.sub(lambda m: chr(int(m.group(1), 16)), str(s or ""))


def _search_first(rx, text: str, unescape: bool = False) -> str:
    m = rx.search(text or "")
    if not m:
        return ""
    return (_unescape(m.group(1)) if unescape else m.group(1)).strip()


def _sender_parts(text: str) -> tuple:
    s = str(text or "").strip()
    m = re.match(r'^\s*"?([^"<]*)"?\s*<([^>]+)>\s*$', s)
    if m:
        return m.group(1).strip(), m.group(2).strip().lower()
    if "@" in s:
        return "", s.strip().lower()
    return s, ""


def _parse_date(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone()          # 统一成本地时区, 避免与本地缓存差 8 小时
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        pass
    try:
        return datetime.strptime(s[:25], "%a, %d %b %Y %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return s[:19]


def parse_mail(subject: str, body: str) -> Dict[str, Any]:
    """从主题/正文里抽取 SKU、商品名、订单号、数量、金额"""
    subj = _unescape(subject).strip()
    text = _unescape(body or "")
    tail = subj
    m = _SUBJECT_RE.match(subj)
    if m:
        tail = m.group(1).strip()
    sku, title = "", ""
    parts = tail.split(None, 1)
    if parts and len(parts[0]) >= 4:
        sku = parts[0].strip()
        title = parts[1].strip() if len(parts) > 1 else ""
    if not title:
        title = tail if tail != sku else ""
    order = ""
    mo = _ORDER_RE.search(text) or _ORDER_RE.search(subj)
    if mo:
        order = mo.group(0)
    qty = 0
    mq = _QTY_RE.search(text)
    if mq:
        qty = int(mq.group(1))
    # 正文里的 SKU 更准 (主题可能被截断), 且带 \uXXXX 转义需解码
    sku_body = _search_first(_SKU_BODY_RE, text, unescape=True)
    if sku_body:
        sku = sku_body
    cond = _search_first(_COND_RE, text)
    price = _num(_search_first(_PRICE_RE, text)) or _num(_search_first(_AMOUNT_RE, text))
    tax = _num(_search_first(_TAX_RE, text))
    amazon_fee = _num(_search_first(_FEE_RE, text))
    net_profit = _num(_search_first(_PROFIT_RE, text))
    try:
        points = int(_num(_search_first(_POINTS_RE, text)) or 0)
    except ValueError:
        points = 0
    return {"subject": subj, "sku": sku, "product_title": title[:300],
            "order_sn": order, "qty": qty, "amount": price,
            "item_condition": cond, "tax": tax, "points": points,
            "amazon_fee": amazon_fee, "net_profit": net_profit}


class MailIngestService:

    # ───────────── 写入 ─────────────
    @staticmethod
    def _exists(conn, source: str, uid: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM mail_messages WHERE source = ? AND uid = ? LIMIT 1",
            (source, str(uid))).fetchone()
        return bool(row)

    @staticmethod
    def _exists_msg(conn, message_id: str, source: str, uid: str) -> bool:
        mid = _norm_mid(message_id)
        if mid:
            if conn.execute("SELECT 1 FROM mail_messages WHERE message_id = ? LIMIT 1",
                            (mid,)).fetchone():
                return True
        return MailIngestService._exists(conn, source, uid)

    _COLS = ("source, uid, message_id, mailbox, sender_name, sender_email, subject, received_at, "
             "order_sn, sku, product_title, qty, amount, item_condition, tax, points, amazon_fee, "
             "net_profit, body, raw_json, fetched_at")

    @staticmethod
    def _vals(rec: Dict[str, Any]) -> tuple:
        return (rec["source"], str(rec["uid"]), (rec.get("message_id") or "").strip()[:400],
                rec.get("mailbox", ""), rec.get("sender_name", ""), rec.get("sender_email", ""),
                rec.get("subject", "")[:400], rec.get("received_at", ""), rec.get("order_sn", ""),
                rec.get("sku", "")[:200], rec.get("product_title", "")[:300],
                int(rec.get("qty") or 0), rec.get("amount", ""), rec.get("item_condition", ""),
                rec.get("tax", ""), int(rec.get("points") or 0), rec.get("amazon_fee", ""),
                rec.get("net_profit", ""), rec.get("body", "")[:20000],
                json.dumps(rec.get("raw") or {}, ensure_ascii=False)[:2000],
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    @staticmethod
    def _apply_order(conn, rec: Dict[str, Any]) -> None:
        """税费/积分/佣金/收益 → 订单层 (fm_orders, 按订单号)"""
        sn = (rec.get("order_sn") or "").strip()
        if not sn:
            return
        if not (rec.get("tax") or rec.get("points") or rec.get("amazon_fee")
                or rec.get("net_profit")):
            return
        conn.execute(
            "UPDATE fm_orders SET mail_tax = ?, mail_points = ?, mail_commission = ?, "
            "mail_profit = ? WHERE order_sn = ?",
            (rec.get("tax", ""), int(rec.get("points") or 0), rec.get("amazon_fee", ""),
             rec.get("net_profit", ""), sn))

    @staticmethod
    def _insert(conn, rec: Dict[str, Any], update: bool = False) -> str:
        mid = _norm_mid(rec.get("message_id"))
        # 同一封邮件可能同时出现在 IMAP 与本地缓存: 按 Message-ID 归并
        if update and mid:
            row = conn.execute("SELECT id FROM mail_messages WHERE message_id = ? LIMIT 1",
                               (mid,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE mail_messages SET message_id=?, mailbox=?, sender_name=?, "
                    "sender_email=?, subject=?, received_at=?, order_sn=?, sku=?, "
                    "product_title=?, qty=?, amount=?, item_condition=?, tax=?, points=?, "
                    "amazon_fee=?, net_profit=?, body=?, raw_json=?, fetched_at=? WHERE id=?",
                    (_norm_mid(rec.get("message_id"))[:400], rec.get("mailbox", ""),
                     rec.get("sender_name", ""), rec.get("sender_email", ""),
                     rec.get("subject", "")[:400], rec.get("received_at", ""),
                     rec.get("order_sn", ""), rec.get("sku", "")[:200],
                     rec.get("product_title", "")[:300], int(rec.get("qty") or 0),
                     rec.get("amount", ""), rec.get("item_condition", ""), rec.get("tax", ""),
                     int(rec.get("points") or 0), rec.get("amazon_fee", ""),
                     rec.get("net_profit", ""), rec.get("body", "")[:20000],
                     json.dumps(rec.get("raw") or {}, ensure_ascii=False)[:2000],
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S"), row[0]))
                MailIngestService._apply_order(conn, rec)
                return "updated"
        sql = (f"INSERT OR IGNORE INTO mail_messages ({MailIngestService._COLS}) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
        cur = conn.execute(sql, MailIngestService._vals(rec))
        if cur.rowcount:
            MailIngestService._apply_order(conn, rec)
            return "inserted"
        return "skipped"
        # 订单层级落库: 税费/积分/佣金/收益 写回 fm_orders (按订单号)
        sn = (rec.get("order_sn") or "").strip()
        if sn and (rec.get("tax") or rec.get("points") or rec.get("amazon_fee")
                   or rec.get("net_profit")):
            conn.execute(
                "UPDATE fm_orders SET mail_tax = ?, mail_points = ?, mail_commission = ?, "
                "mail_profit = ? WHERE order_sn = ?",
                (rec.get("tax", ""), int(rec.get("points") or 0),
                 rec.get("amazon_fee", ""), rec.get("net_profit", ""), sn))

    # ───────────── 抓取 ─────────────
    @staticmethod
    def run(limit: int = 200, with_local: bool = True, force: bool = False,
            days: int = 0, trigger: str = "manual",
            on_progress=None) -> Dict[str, Any]:
        """带锁执行: 同一时间只允许一个同步任务; 结果写入 mail_sync_last"""
        if not _SYNC_LOCK.acquire(blocking=False):
            return {"ok": False, "error": "已有邮件同步任务在运行", "inserted": 0, "skipped": 0}
        _SYNC_STATE.update(running=True, trigger=trigger,
                           started_at=datetime.now().isoformat(timespec="seconds"))
        try:
            data = MailIngestService._run_impl(limit=limit, with_local=with_local,
                                               force=force, days=days, trigger=trigger,
                                               on_progress=on_progress)
        except Exception as exc:
            data = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}",
                    "inserted": 0, "skipped": 0, "trigger": trigger}
        finally:
            _SYNC_STATE.update(running=False, trigger="", started_at="")
            _SYNC_LOCK.release()
        data["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            set_setting("mail_sync_last", data)
        except Exception:
            pass
        return data

    @staticmethod
    def _run_impl(limit: int = 200, with_local: bool = True, force: bool = False,
                  days: int = 0, trigger: str = "manual",
                  on_progress=None) -> Dict[str, Any]:
        cfg = MailFetchService.get_config()
        senders = cfg.get("senders") or []
        started = datetime.now()
        if not days:
            days = int(MailIngestService.get_sync_config().get("days") or 0)
        since = ((started - timedelta(days=days)).strftime("%Y-%m-%d")
                 if days and days > 0 else "")
        stats: Dict[str, Any] = {"ok": True, "senders": senders, "imap": {}, "local": {},
                                 "inserted": 0, "skipped": 0, "error": "",
                                 "trigger": trigger, "days": days, "since": since,
                                 "started_at": started.strftime("%Y-%m-%d %H:%M:%S")}
        if not senders:
            return {"ok": False, "senders": [], "error": "未配置「仅获取指定发件人」，请先在系统管理配置"}

        def log(msg: str) -> None:
            if on_progress:
                try:
                    on_progress(msg)
                except Exception:
                    pass

        conn = get_db_connection()
        try:
            # ① IMAP
            log("① 读取服务器 IMAP 邮件…")
            try:
                data = MailFetchService.list_messages(limit=limit)
                imap_items = data.get("items") or []
                got = 0
                for m in imap_items:
                    if since and _parse_date(m.get("date", ""))[:10] < since:
                        stats["skipped"] += 1
                        continue
                    if not force and MailIngestService._exists(conn, "imap", m["uid"]):
                        stats["skipped"] += 1
                        continue
                    full = {}
                    try:
                        full = MailFetchService.get_message(m["uid"], mailbox=data["mailbox"])
                    except Exception:
                        pass
                    mid = _norm_mid(full.get("message_id"))
                    if not force and MailIngestService._exists_msg(conn, mid, "imap", m["uid"]):
                        stats["skipped"] += 1
                        continue
                    body = full.get("body") or ""
                    name, email = _sender_parts(m.get("from", ""))
                    rec = {"source": "imap", "uid": m["uid"], "message_id": mid,
                           "mailbox": data["mailbox"],
                           "sender_name": name, "sender_email": email,
                           "received_at": _parse_date(m.get("date", "")),
                           "body": body, "raw": {"from": m.get("from"), "to": m.get("to")}}
                    rec.update(parse_mail(m.get("subject", ""), body))
                    act = MailIngestService._insert(conn, rec, update=force)
                    if act == "inserted":
                        got += 1
                    elif act == "skipped":
                        stats["skipped"] += 1
                conn.commit()
                stats["imap"] = {"checked": len(imap_items), "inserted": got,
                                 "total": data.get("total")}
                stats["inserted"] += got
                log(f"① IMAP 完成: 新增 {got} 封")
            except Exception as exc:
                stats["imap"] = {"error": f"{exc.__class__.__name__}: {exc}"}
                log(f"① IMAP 失败: {exc}")

            # ② 本地缓存 (历史邮件)
            if with_local:
                log("② 读取本地邮件库…")
                try:
                    ld = LocalMailService.list_messages(limit=limit, mailbox="收件箱",
                                                        senders=senders, since=since,
                                                        account=cfg.get("user") or "")
                    got = 0
                    for m in ld.get("items") or []:
                        if not force and MailIngestService._exists_msg(conn, m.get("message_id"), "local", m["uid"]):
                            stats["skipped"] += 1
                            continue
                        body = ""
                        try:
                            body = LocalMailService.get_body(int(m["uid"]), account=cfg.get("user") or "") or ""
                        except Exception:
                            body = m.get("summary", "")
                        name, email = _sender_parts(m.get("from", ""))
                        rec = {"source": "local", "uid": m["uid"],
                               "message_id": _norm_mid(m.get("message_id")),
                               "mailbox": "收件箱",
                               "sender_name": name, "sender_email": email,
                               "received_at": _parse_date(m.get("date", "")),
                               "body": body, "raw": {"from": m.get("from")}}
                        rec.update(parse_mail(m.get("subject", ""), body))
                        act = MailIngestService._insert(conn, rec, update=force)
                        if act == "inserted":
                            got += 1
                        elif act == "skipped":
                            stats["skipped"] += 1
                    conn.commit()
                    stats["local"] = {"checked": len(ld.get("items") or []), "inserted": got,
                                      "total": ld.get("total")}
                    stats["inserted"] += got
                    log(f"② 本地完成: 新增 {got} 封")
                except Exception as exc:
                    stats["local"] = {"error": f"{exc.__class__.__name__}: {exc}"}
                    log(f"② 本地失败: {exc}")
        finally:
            conn.close()
        # 收尾: 按邮件库全量回填订单层费用
        # (覆盖「邮件先到、订单后写入」「历史邮件本次被跳过」两种漏更新场景, 幂等且开销很小)
        try:
            stats["orders_backfilled"] = MailIngestService.backfill_orders()
        except Exception as exc:
            stats["orders_backfilled"] = {"error": f"{exc.__class__.__name__}: {exc}"}
        stats["duration_s"] = int((datetime.now() - started).total_seconds())
        return stats

    # ───────────── 查询 ─────────────
    @staticmethod
    def list(page: int = 1, page_size: int = 20, keyword: str = "", sender: str = "",
             sku: str = "", order_sn: str = "", date_from: str = "",
             date_to: str = "") -> Dict[str, Any]:
        where, params = [], []
        if keyword.strip():
            kw = f"%{keyword.strip()}%"
            where.append("(subject LIKE ? OR product_title LIKE ? OR body LIKE ?)")
            params += [kw, kw, kw]
        if sender.strip():
            where.append("(sender_email LIKE ? OR sender_name LIKE ?)")
            s = f"%{sender.strip()}%"
            params += [s, s]
        if sku.strip():
            where.append("sku LIKE ?")
            params.append(f"%{sku.strip()}%")
        if order_sn.strip():
            where.append("order_sn LIKE ?")
            params.append(f"%{order_sn.strip()}%")
        if date_from:
            where.append("received_at >= ?")
            params.append(date_from[:10])
        if date_to:
            where.append("received_at <= ?")
            params.append(date_to[:10] + " 23:59:59")
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        conn = get_db_connection()
        try:
            total = conn.execute(f"SELECT COUNT(1) c FROM mail_messages{clause}", params).fetchone()["c"]
            page = max(1, int(page))
            page_size = min(200, max(1, int(page_size)))
            rows = conn.execute(
                "SELECT id, source, uid, mailbox, sender_name, sender_email, subject, "
                "received_at, order_sn, sku, product_title, qty, amount, item_condition, "
                "tax, points, amazon_fee, net_profit, fetched_at "
                f"FROM mail_messages{clause} ORDER BY received_at DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, (page - 1) * page_size]).fetchall()
            orders = [dict(r) for r in rows]
            stats = conn.execute(
                "SELECT COUNT(1) total, COUNT(DISTINCT sku) skus, COUNT(DISTINCT order_sn) orders, "
                "MAX(received_at) latest FROM mail_messages").fetchone()
        finally:
            conn.close()
        return {"total": total, "page": page, "page_size": page_size,
                "pages": (total + page_size - 1) // page_size, "items": orders,
                "stats": dict(stats)}

    @staticmethod
    def backfill_orders() -> Dict[str, Any]:
        """按已落库的邮件, 汇总回填所有订单的 税费/积分/佣金/收益 (同订单多封累加)"""
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT order_sn, COUNT(1) cnt, "
                "SUM(CAST(IFNULL(NULLIF(tax,''),'0') AS REAL)) tax, "
                "SUM(CAST(IFNULL(points,0) AS INTEGER)) points, "
                "SUM(CAST(IFNULL(NULLIF(amazon_fee,''),'0') AS REAL)) fee, "
                "SUM(CAST(IFNULL(NULLIF(net_profit,''),'0') AS REAL)) profit "
                "FROM mail_messages WHERE order_sn <> '' GROUP BY order_sn").fetchall()

            def _fmt(v, integer=False):
                if integer:
                    return int(v or 0)
                n = float(v or 0)
                return "" if n == 0 else (str(int(n)) if abs(n - round(n)) < 1e-9 else f"{n:.2f}")

            updated = 0
            for r in rows:
                cur = conn.execute(
                    "UPDATE fm_orders SET mail_tax = ?, mail_points = ?, mail_commission = ?, "
                    "mail_profit = ? WHERE order_sn = ?",
                    (_fmt(r["tax"]), int(r["points"] or 0), _fmt(r["fee"]),
                     _fmt(r["profit"]), r["order_sn"]))
                if cur.rowcount:
                    updated += 1
            conn.commit()
            total = conn.execute(
                "SELECT COUNT(1) c FROM fm_orders WHERE IFNULL(mail_profit,'') <> ''").fetchone()["c"]
        finally:
            conn.close()
        return {"mail_orders": len(rows), "orders_updated": updated,
                "orders_with_profit": total}

    @staticmethod
    def by_order(order_sn: str) -> Dict[str, Any]:
        """按平台订单号取关联邮件 (订单详情联动展示)"""
        sn = (order_sn or "").strip()
        if not sn:
            return {"order_sn": "", "count": 0, "items": []}
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT id, source, received_at, sender_name, sender_email, subject, order_sn, "
                "sku, product_title, qty, amount, item_condition, tax, points, amazon_fee, "
                "net_profit FROM mail_messages WHERE order_sn = ? "
                "ORDER BY received_at DESC", (sn,)).fetchall()
        finally:
            conn.close()
        items = [dict(r) for r in rows]
        return {"order_sn": sn, "count": len(items), "items": items}

    @staticmethod
    def get(msg_id: int) -> Dict[str, Any]:
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT * FROM mail_messages WHERE id = ?", (int(msg_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            raise ValueError("邮件不存在")
        return dict(row)

    # ───────────── 每日自动同步 ─────────────
    @staticmethod
    def get_sync_config() -> Dict[str, Any]:
        cfg = dict(_SYNC_DEFAULTS)
        for key in _SYNC_DEFAULTS:
            val = get_setting(f"mail_sync_{key}")
            if val is not None:
                cfg[key] = val
        cfg["enabled"] = bool(cfg.get("enabled", True))
        try:
            cfg["days"] = max(0, int(cfg.get("days") or 20))
        except Exception:
            cfg["days"] = 20
        return cfg

    @staticmethod
    def save_sync_config(patch: Dict[str, Any]) -> Dict[str, Any]:
        for key, val in (patch or {}).items():
            if key in _SYNC_DEFAULTS:
                set_setting(f"mail_sync_{key}", val)
        return MailIngestService.get_sync_config()

    @staticmethod
    def is_running() -> bool:
        return bool(_SYNC_STATE["running"])

    @staticmethod
    def get_status() -> Dict[str, Any]:
        return {"running": _SYNC_STATE["running"], "trigger": _SYNC_STATE["trigger"],
                "started_at": _SYNC_STATE["started_at"],
                "config": MailIngestService.get_sync_config(),
                "last": get_setting("mail_sync_last") or {}}

    @staticmethod
    def maybe_trigger_scheduled() -> bool:
        """心跳 (每 60s): 到点且今天没成功跑过 → 后台线程执行 (近 N 天, 只落库新邮件)"""
        if _SYNC_LOCK.locked() or _SYNC_STATE["running"]:
            return False
        cfg = MailIngestService.get_sync_config()
        if not cfg.get("enabled", True):
            return False
        now = datetime.now()
        try:
            hh, mm = str(cfg.get("time") or "02:30").split(":")[:2]
            due = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        except Exception:
            due = now.replace(hour=2, minute=30, second=0, microsecond=0)
        if now < due:
            return False
        last = get_setting("mail_sync_last")
        if isinstance(last, dict) and str(last.get("started_at") or "")[:10] == now.strftime("%Y-%m-%d"):
            if last.get("ok"):
                return False
            try:
                last_dt = datetime.strptime(str(last.get("started_at") or ""), "%Y-%m-%d %H:%M:%S")
            except Exception:
                last_dt = None
            if last_dt and (now - last_dt).total_seconds() < 600:
                return False
        threading.Thread(target=MailIngestService.run,
                         kwargs={"trigger": "scheduled"}, daemon=True).start()
        return True
