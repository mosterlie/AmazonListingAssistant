"""邮箱收件 (IMAP) — MailFetchService

读取指定邮箱的收件箱/文件夹, 供页面或定时任务拉取邮件。
默认 163: imap.163.com:993 (SSL); 163 登录后必须先发 ID 命令, 否则 SELECT 报 Unsafe Login。

配置存 system_settings (mail_fetch_*):
  host / port / ssl / user / password(授权码) / mailbox / enabled
"""
import base64
import email
import imaplib
import re
from email.header import decode_header
from typing import Any, Dict, List, Optional

from server.database import get_setting, set_setting

_DEFAULTS = {
    "host": "imap.163.com",
    "port": 993,
    "ssl": True,
    "user": "",
    "password": "",
    "mailbox": "INBOX",
    "enabled": True,
    "senders": [],          # 仅获取这些发件人 (邮箱或域名), 空=全部
}

_FOLDERS_CACHE: Dict[str, Any] = {}


def _decode_header(value: Any) -> str:
    if not value:
        return ""
    out = []
    for text, enc in decode_header(str(value)):
        if isinstance(text, bytes):
            try:
                out.append(text.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                out.append(text.decode("utf-8", errors="replace"))
        else:
            out.append(text)
    return "".join(out)


def _decode_folder(name: str) -> str:
    """IMAP 文件夹名 modified UTF-7 → 可读文本 (&XfJT0ZAB- = 已发送)"""
    def repl(m):
        chunk = m.group(1)
        if not chunk:
            return "&"
        b = chunk.replace(",", "/")
        b += "=" * ((4 - len(b) % 4) % 4)
        try:
            return base64.b64decode(b).decode("utf-16-be")
        except Exception:
            return m.group(0)
    return re.sub(r"&([^-]*)-", repl, name)


def _strip_html(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"\s+", " ", text).strip()


class MailFetchService:

    # ───────────── 配置 ─────────────
    @staticmethod
    def _norm_senders(val: Any) -> List[str]:
        """发件人配置归一化: 支持列表或 "a@x.com, y.com" 字符串"""
        if isinstance(val, (list, tuple)):
            items = [str(x) for x in val]
        else:
            items = re.split(r"[,，;；\s]+", str(val or ""))
        return [s.strip() for s in items if s and s.strip()]

    @staticmethod
    def get_config() -> Dict[str, Any]:
        cfg = dict(_DEFAULTS)
        for key in _DEFAULTS:
            val = get_setting(f"mail_fetch_{key}")
            if val is not None:
                cfg[key] = val
        try:
            cfg["port"] = int(cfg.get("port") or 993)
        except Exception:
            cfg["port"] = 993
        cfg["ssl"] = bool(cfg.get("ssl", True))
        cfg["enabled"] = bool(cfg.get("enabled", True))
        cfg["senders"] = MailFetchService._norm_senders(cfg.get("senders"))
        return cfg

    @staticmethod
    def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
        for key, val in (patch or {}).items():
            if key not in _DEFAULTS:
                continue
            if key == "password" and not str(val or "").strip():
                continue          # 空密码不覆盖已有授权码
            if key == "senders":
                val = MailFetchService._norm_senders(val)
            set_setting(f"mail_fetch_{key}", val)
        _FOLDERS_CACHE.clear()
        return MailFetchService.mask_config(MailFetchService.get_config())

    @staticmethod
    def mask_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(cfg or {})
        pwd = str(out.pop("password", "") or "")
        out["password_set"] = bool(pwd)
        out["password_hint"] = (pwd[:2] + "***" + pwd[-2:]) if len(pwd) > 6 else ("***" if pwd else "")
        return out

    # ───────────── 连接 ─────────────
    @staticmethod
    def _connect():
        cfg = MailFetchService.get_config()
        if not cfg.get("user") or not cfg.get("password"):
            raise ValueError("请先配置邮箱账号与授权码")
        if cfg.get("ssl", True):
            imap = imaplib.IMAP4_SSL(cfg["host"], cfg["port"])
        else:
            imap = imaplib.IMAP4(cfg["host"], cfg["port"])
        imap.login(cfg["user"], cfg["password"])
        # 163 必须发 ID, 否则 SELECT 报 "Unsafe Login"
        imaplib.Commands.setdefault("ID", ("AUTH",))
        try:
            imap._simple_command(
                "ID", '("name" "erp" "version" "1.0" "vendor" "python-imaplib")')
        except Exception:
            pass
        return imap, cfg

    # ───────────── 对外接口 ─────────────
    @staticmethod
    def test() -> Dict[str, Any]:
        """连接测试: 返回文件夹列表与收件箱数量"""
        try:
            imap, cfg = MailFetchService._connect()
        except Exception as exc:
            return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
        try:
            typ, boxes = imap.list()
            folders = []
            for raw in boxes or []:
                line = raw.decode("utf-8", "replace")
                m = re.search(r'"([^"]*)"$', line)
                if m:
                    folders.append({"raw": m.group(1), "name": _decode_folder(m.group(1))})
            typ, data = imap.select(cfg.get("mailbox") or "INBOX", readonly=True)
            total = int(data[0] or 0) if typ == "OK" else 0
            return {"ok": True, "user": cfg["user"], "host": cfg["host"],
                    "mailbox": cfg.get("mailbox") or "INBOX", "total": total,
                    "folders": folders}
        except Exception as exc:
            return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
        finally:
            try:
                imap.logout()
            except Exception:
                pass

    @staticmethod
    def _fetch_headers(imap, uids: List[bytes]) -> List[Dict[str, Any]]:
        """批量拉邮件头 (163 的 FROM/SUBJECT 检索不可靠, 改为本地过滤)"""
        out: List[Dict[str, Any]] = []
        batch = 50
        for i in range(0, len(uids), batch):
            chunk = uids[i:i + batch]
            typ, data = imap.uid(
                "fetch", ",".join(u.decode() for u in chunk),
                "(UID FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO DATE)])")
            if typ != "OK":
                continue
            for part in data or []:
                if not isinstance(part, tuple):
                    continue
                meta = (part[0] or b"").decode("utf-8", "replace")
                m = re.search(r"UID (\d+)", meta)
                msg = email.message_from_bytes(part[1] or b"")
                out.append({
                    "uid": m.group(1) if m else "",
                    "subject": _decode_header(msg.get("Subject")),
                    "from": _decode_header(msg.get("From")),
                    "to": _decode_header(msg.get("To")),
                    "date": msg.get("Date") or "",
                    "unread": "\\Seen" not in meta,
                })
        return out

    @staticmethod
    def list_messages(limit: int = 20, mailbox: str = "", keyword: str = "",
                      unseen_only: bool = False) -> Dict[str, Any]:
        """按 UID 倒序列出邮件头 (不含正文)

        163 的 FROM/SUBJECT/UNSEEN 检索经常返回空, 因此统一按「取最近 N 封头 + 本地过滤」
        实现: N = max(200, limit*10), 保证指定发件人/关键词过滤可靠。
        """
        imap, cfg = MailFetchService._connect()
        box = (mailbox or cfg.get("mailbox") or "INBOX").strip()
        try:
            typ, data = imap.select(box, readonly=True)
            if typ != "OK":
                raise ValueError(f"打开文件夹失败: {box}")
            total = int(data[0] or 0) if data and data[0] else 0
            typ, data = imap.uid("search", None, "ALL")
            uids = (data[0] or b"").split() if typ == "OK" else []
            limit = max(1, int(limit))
            scan_n = max(200, limit * 10)
            scan_uids = uids[-scan_n:]
            headers = MailFetchService._fetch_headers(imap, scan_uids)

            senders = [s.lower() for s in (cfg.get("senders") or [])]
            hits: Dict[str, int] = {s: 0 for s in senders}
            kw = keyword.strip().lower()
            items: List[Dict[str, Any]] = []
            for h in headers:
                if unseen_only and not h.get("unread"):
                    continue
                if senders:
                    frm = str(h.get("from") or "").lower()
                    matched_any = False
                    for s in senders:
                        if s in frm:
                            hits[s] += 1
                            matched_any = True
                    if not matched_any:
                        continue
                if kw and kw not in str(h.get("subject") or "").lower() \
                        and kw not in str(h.get("from") or "").lower():
                    continue
                items.append(h)
            matched = len(items)
            items = items[-limit:][::-1]
            return {"mailbox": box, "total": total, "matched": matched,
                    "scanned": len(headers), "senders": senders,
                    "sender_hits": hits, "items": items}
        finally:
            try:
                imap.logout()
            except Exception:
                pass

    @staticmethod
    def test_senders(limit: int = 5) -> Dict[str, Any]:
        """测试「仅获取指定发件人」: 按当前配置拉最近若干封, 看是否命中"""
        cfg = MailFetchService.get_config()
        senders = cfg.get("senders") or []
        try:
            data = MailFetchService.list_messages(limit=limit)
        except Exception as exc:
            return {"ok": False, "senders": senders, "matched": 0,
                    "error": f"{exc.__class__.__name__}: {exc}"}
        matched = int(data.get("matched") or 0)
        base = {"senders": senders, "matched": matched, "total": data.get("total"),
                "scanned": data.get("scanned"), "items": data.get("items") or []}
        if not senders:
            return dict(base, ok=True, sender_hits={},
                        note="未配置发件人，当前收取全部邮件")
        base["sender_hits"] = data.get("sender_hits") or {}
        if not matched:
            base["error"] = "最近邮件中没有匹配到这些发件人"
        base["ok"] = matched > 0
        # 本地客户端缓存 (网易邮箱大师): 服务器已清理的旧邮件通常只在这里
        try:
            from server.services.local_mail_service import LocalMailService
            st = LocalMailService.status(cfg.get("user") or "")
            if st.get("ok"):
                ld = LocalMailService.list_messages(limit=limit, mailbox="收件箱",
                                                    senders=senders,
                                                    account=cfg.get("user") or "")
                base["local"] = {"ok": True, "matched": ld.get("matched", 0),
                                 "total": ld.get("total", 0),
                                 "sender_hits": ld.get("sender_hits") or {},
                                 "items": ld.get("items") or [],
                                 "path": st.get("path", "")}
            else:
                base["local"] = {"ok": False, "error": st.get("error") or "本地邮件库不可用"}
        except Exception as exc:
            base["local"] = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
        return base

    @staticmethod
    def get_message(uid: str, mailbox: str = "") -> Dict[str, Any]:
        """取单封邮件正文与附件名"""
        imap, cfg = MailFetchService._connect()
        box = (mailbox or cfg.get("mailbox") or "INBOX").strip()
        try:
            imap.select(box, readonly=True)
            typ, data = imap.uid("fetch", str(uid), "(RFC822)")
            if typ != "OK" or not data or not isinstance(data[0], tuple):
                raise ValueError("邮件不存在或已被删除")
            msg = email.message_from_bytes(data[0][1])
            plain, html, attachments = "", "", []
            for part in msg.walk():
                if part.is_multipart():
                    continue
                ctype = part.get_content_type()
                filename = part.get_filename()
                if filename:
                    attachments.append(_decode_header(filename))
                    continue
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                try:
                    text = payload.decode(charset, errors="replace")
                except LookupError:
                    text = payload.decode("utf-8", errors="replace")
                if ctype == "text/plain" and not plain:
                    plain = text
                elif ctype == "text/html" and not html:
                    html = text
            body = plain.strip() or _strip_html(html)
            return {
                "uid": str(uid),
                "message_id": (msg.get("Message-ID") or msg.get("Message-Id") or "").strip(),
                "subject": _decode_header(msg.get("Subject")),
                "from": _decode_header(msg.get("From")),
                "to": _decode_header(msg.get("To")),
                "date": msg.get("Date") or "",
                "body": body,
                "attachments": attachments,
            }
        finally:
            try:
                imap.logout()
            except Exception:
                pass

    @staticmethod
    def folders() -> List[Dict[str, str]]:
        imap, _cfg = MailFetchService._connect()
        try:
            typ, boxes = imap.list()
            out = []
            for raw in boxes or []:
                line = raw.decode("utf-8", "replace")
                m = re.search(r'"([^"]*)"$', line)
                if m:
                    out.append({"raw": m.group(1), "name": _decode_folder(m.group(1))})
            return out
        finally:
            try:
                imap.logout()
            except Exception:
                pass
