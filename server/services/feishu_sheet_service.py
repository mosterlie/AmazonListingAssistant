"""飞书电子表格导出 — FeishuSheetService

「导出核算」直接写入飞书电子表格，格式/内容与本地 Excel 完全一致：
  第1行: 下单日期 | 图片 | sku | 订单金额 | 订单收益 | 采购成本 | 运费 | 广告费 | 利润 | 发票 | 优秀产品链接
  第2行: 各明细汇总 (SUM, 利润 = 订单收益-采购成本-运费-广告费)
  第3行起: 明细 (sku 单元格 = "SKU\\n品名", 图片列写入商品图)

按月分子表 (202611 / 202612 …), 只追加新订单, 已存在的不重复写。
凭证存 settings: feishu_app_id / feishu_app_secret / feishu_sheet_token / feishu_sheet_url
"""
import base64
import json
import math
import re
import threading
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server.database import get_db_connection, get_setting, set_setting
from server.services.accounting_export_service import (
    CANCELLED_STATUSES,
    CANCELLED_TEXT_KEYS,
    RATE,
    _round2,
)

API = "https://open.feishu.cn/open-apis"
HEADERS = ["下单日期", "订单号", "图片", "sku", "订单金额", "订单收益", "采购成本",
           "运费", "其他扣费", "广告费", "利润", "发票", "优秀产品链接"]
# 下标: 0日期 1订单号 2图片 3sku 4金额 5收益 6成本 7运费 8其他扣费 9广告费 10利润 11发票 12链接
ZERO_COLS = {"E": 4, "F": 5, "G": 6, "H": 7, "I": 8, "J": 9, "K": 10}   # 0 值标黄列 -> 下标
LEFT_COLS = ("D", "M")                                  # sku / 优秀产品链接 左对齐

def _date_serial(text: str) -> int:
    """'2026-12-02' → Excel 日期序列号 (1899-12-30 起)"""
    try:
        d = datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
        return (d - date(1899, 12, 30)).days
    except Exception:
        return 0


def _norm_cell(v: Any) -> Any:
    """单元格归一化: 数值保留两位 / 富文本分段拼文本 / 其余去空格"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    if isinstance(v, list):
        return "".join(str(seg.get("text", "")) for seg in v if isinstance(seg, dict)).strip()
    return str(v or "").strip()


def _amount_key(v: Any) -> str:
    """金额归一化: 2960 / 2,960.00 / 2960.0 → 2960.00"""
    try:
        return f"{float(str(v).replace(',', '')):.2f}"
    except Exception:
        return str(v or "").strip()


_TOKEN_CACHE = {"token": "", "expire": 0}
_IMG_CACHE: Dict[str, bytes] = {}

_MIN_INTERVAL = 0.10          # 全局节流: 每秒最多 ~10 次请求
_LAST_CALL = {"ts": 0.0}
_THROTTLE_LOCK = threading.Lock()
_RATE_CODES = {90217, 99991400}   # too many request


class FeishuSheetService:

    _AD_FEES_KEY = "accounting_month_ad_fees"

    @staticmethod
    def get_month_ad_fee(month: str) -> float:
        """读取某月录入的广告费 (未录入返回 0)"""
        m = str(month or "").strip()[:7]
        raw = get_setting(FeishuSheetService._AD_FEES_KEY, {})
        if not isinstance(raw, dict):
            return 0.0
        try:
            v = round(float(raw.get(m) or 0), 2)
            return v if math.isfinite(v) and v > 0 else 0.0
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def set_month_ad_fee(month: str, amount: Any) -> Dict[str, Any]:
        """保存/修改某月广告费 (落库 system_settings), 返回 {month, ad_fee}"""
        m = str(month or "").strip()[:7]
        if not re.fullmatch(r"\d{4}-\d{2}", m):
            raise ValueError("月份格式应为 YYYY-MM")
        try:
            v = float(amount if amount not in (None, "") else 0)
        except (TypeError, ValueError):
            raise ValueError("广告费需为数字")
        if not math.isfinite(v) or v < 0:
            raise ValueError("广告费不能为负数")
        v = round(v, 2)
        raw = get_setting(FeishuSheetService._AD_FEES_KEY, {})
        data = dict(raw) if isinstance(raw, dict) else {}
        data[m] = v
        set_setting(FeishuSheetService._AD_FEES_KEY, data)
        return {"month": m, "ad_fee": v}

    # ────────── 基础请求 ──────────
    @staticmethod
    def _http(method: str, path: str, token: str = "", body: Any = None,
              timeout: int = 25) -> Dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        last_err: Dict[str, Any] = {}
        for attempt in range(5):
            # 节流: 保证两次请求间隔 (线程安全)
            with _THROTTLE_LOCK:
                gap = time.time() - _LAST_CALL["ts"]
                wait = _MIN_INTERVAL - gap if gap < _MIN_INTERVAL else 0
                _LAST_CALL["ts"] = time.time() + max(wait, 0)
            if wait:
                time.sleep(wait)

            req = Request(API + path, data=data, method=method)
            req.add_header("Content-Type", "application/json; charset=utf-8")
            if token:
                req.add_header("Authorization", f"Bearer {token}")
            try:
                with urlopen(req, timeout=timeout) as resp:
                    result = json.loads(resp.read().decode() or "{}")
            except HTTPError as exc:
                try:
                    result = json.loads(exc.read().decode() or "{}")
                except Exception:
                    result = {"code": exc.code, "msg": f"HTTP {exc.code}"}
                if result.get("code") in _RATE_CODES:
                    last_err = result
                    time.sleep(1.2 * (attempt + 1))
                    continue
                return result
            except Exception as exc:
                last_err = {"code": -1, "msg": str(exc)}
                time.sleep(min(1.0 * (2 ** attempt), 6.0))
                continue
            if result.get("code") in _RATE_CODES:
                last_err = result
                time.sleep(1.5 * (attempt + 1))
                continue
            return result
        return last_err

    @staticmethod
    def config() -> Dict[str, str]:
        return {"app_id": get_setting("feishu_app_id") or "",
                "app_secret": get_setting("feishu_app_secret") or "",
                "sheet_token": get_setting("feishu_sheet_token") or "",
                "sheet_url": get_setting("feishu_sheet_url") or ""}

    @staticmethod
    def save_config(app_id: str, app_secret: str, sheet_token: str = "",
                    sheet_url: str = "") -> Dict[str, str]:
        if app_id:
            set_setting("feishu_app_id", app_id)
        if app_secret:
            set_setting("feishu_app_secret", app_secret)
        if sheet_token:
            set_setting("feishu_sheet_token", sheet_token)
        if sheet_url:
            set_setting("feishu_sheet_url", sheet_url)
        return FeishuSheetService.config()

    @staticmethod
    def token() -> str:
        now = time.time()
        if _TOKEN_CACHE["token"] and _TOKEN_CACHE["expire"] > now + 60:
            return _TOKEN_CACHE["token"]
        cfg = FeishuSheetService.config()
        if not cfg["app_id"] or not cfg["app_secret"]:
            raise ValueError("未配置飞书 app_id / app_secret")
        r = FeishuSheetService._http(
            "POST", "/auth/v3/tenant_access_token/internal",
            body={"app_id": cfg["app_id"], "app_secret": cfg["app_secret"]})
        if r.get("code") != 0:
            time.sleep(1.0)
            r = FeishuSheetService._http(
                "POST", "/auth/v3/tenant_access_token/internal",
                body={"app_id": cfg["app_id"], "app_secret": cfg["app_secret"]})
        if r.get("code") != 0:
            raise ValueError(f"获取 token 失败: {r.get('code')} {r.get('msg')}")
        _TOKEN_CACHE["token"] = r["tenant_access_token"]
        _TOKEN_CACHE["expire"] = now + int(r.get("expire") or 7200)
        return _TOKEN_CACHE["token"]

    @staticmethod
    def resolve_wiki(wiki_token: str) -> Dict[str, str]:
        r = FeishuSheetService._http(
            "GET", f"/wiki/v2/spaces/get_node?token={wiki_token}",
            token=FeishuSheetService.token())
        if r.get("code") != 0:
            raise ValueError(f"解析 wiki 节点失败: {r.get('code')} {r.get('msg')}")
        node = (r.get("data") or {}).get("node") or {}
        return {"obj_type": node.get("obj_type", ""), "obj_token": node.get("obj_token", ""),
                "title": node.get("title", "")}

    # ────────── 子表 ──────────
    @staticmethod
    def list_sheets(sheet_token: str) -> List[Dict[str, str]]:
        r = FeishuSheetService._http(
            "GET", f"/sheets/v3/spreadsheets/{sheet_token}/sheets/query",
            token=FeishuSheetService.token())
        if r.get("code") != 0:
            raise ValueError(f"读取子表失败: {r.get('code')} {r.get('msg')}")
        return [{"sheet_id": s.get("sheet_id", ""), "title": s.get("title", "")}
                for s in ((r.get("data") or {}).get("sheets") or [])]

    @staticmethod
    def get_or_create_sheet(sheet_token: str, title: str) -> str:
        for s in FeishuSheetService.list_sheets(sheet_token):
            if s["title"] == title:
                return s["sheet_id"]
        r = FeishuSheetService._http(
            "POST", f"/sheets/v2/spreadsheets/{sheet_token}/sheets_batch_update",
            token=FeishuSheetService.token(),
            body={"requests": [{"addSheet": {"properties": {"title": title}}}]})
        if r.get("code") != 0:
            raise ValueError(f"新建子表失败: {r.get('code')} {r.get('msg')}")
        replies = (r.get("data") or {}).get("replies") or []
        prop = ((replies[0] or {}).get("addSheet") or {}).get("properties") or {}
        sid = prop.get("sheetId") or prop.get("sheet_id") or ""
        if not sid:
            raise ValueError(f"新建子表未返回 sheet_id: {r}")
        return sid

    @staticmethod
    def delete_sheet(sheet_token: str, sheet_id: str) -> None:
        r = FeishuSheetService._http(
            "POST", f"/sheets/v2/spreadsheets/{sheet_token}/sheets_batch_update",
            token=FeishuSheetService.token(),
            body={"requests": [{"deleteSheet": {"sheetId": sheet_id}}]})
        if r.get("code") != 0:
            raise ValueError(f"删除子表失败: {r.get('code')} {r.get('msg')}")

    # ────────── 单元格 ──────────
    @staticmethod
    def read_values(sheet_token: str, sheet_id: str, cell_range: str,
                    render: str = "ToString") -> List[List[Any]]:
        r = FeishuSheetService._http(
            "GET", f"/sheets/v2/spreadsheets/{sheet_token}/values/{sheet_id}!{cell_range}"
                   f"?valueRenderOption={render}", token=FeishuSheetService.token())
        if r.get("code") != 0:
            raise ValueError(f"读取失败: {r.get('code')} {r.get('msg')}")
        return ((r.get("data") or {}).get("valueRange") or {}).get("values") or []

    @staticmethod
    def write_range(sheet_token: str, sheet_id: str, cell_range: str,
                    values: List[List[Any]]) -> None:
        r = FeishuSheetService._http(
            "PUT", f"/sheets/v2/spreadsheets/{sheet_token}/values",
            token=FeishuSheetService.token(),
            body={"valueRange": {"range": f"{sheet_id}!{cell_range}", "values": values}})
        if r.get("code") != 0:
            raise ValueError(f"写入失败: {r.get('code')} {r.get('msg')}")

    @staticmethod
    def merged_rects(sheet_token: str, sheet_id: str) -> set:
        """返回已合并区域 {(start_row,end_row,start_col,end_col)} (0 基)"""
        try:
            r = FeishuSheetService._http(
                "GET", f"/sheets/v3/spreadsheets/{sheet_token}/sheets/{sheet_id}",
                token=FeishuSheetService.token())
            sheet = ((r.get("data") or {}).get("sheet") or {})
            return {(m.get("start_row_index"), m.get("end_row_index"),
                     m.get("start_column_index"), m.get("end_column_index"))
                    for m in (sheet.get("merges") or [])}
        except Exception:
            return set()

    @staticmethod
    def merge(sheet_token: str, cell_range: str) -> None:
        r = FeishuSheetService._http(
            "POST", f"/sheets/v2/spreadsheets/{sheet_token}/merge_cells",
            token=FeishuSheetService.token(),
            body={"range": cell_range, "mergeType": "MERGE_ALL"})
        if r.get("code") != 0:
            raise ValueError(f"合并失败: {r.get('code')} {r.get('msg')}")

    @staticmethod
    def set_row_height(sheet_token: str, sheet_id: str, start_row: int, end_row: int,
                       px: int = 42) -> None:
        """设置行高 (start_row/end_row 从 1 开始, 含端点)"""
        if end_row < start_row:
            return
        r = FeishuSheetService._http(
            "PUT", f"/sheets/v2/spreadsheets/{sheet_token}/dimension_range",
            token=FeishuSheetService.token(),
            body={"dimension": {"sheetId": sheet_id, "majorDimension": "ROWS",
                                "startIndex": start_row, "endIndex": end_row},
                  "dimensionProperties": {"visible": True, "fixedSize": int(px)}})
        if r.get("code") != 0:
            raise ValueError(f"设置行高失败: {r.get('code')} {r.get('msg')}")

    @staticmethod
    def set_col_width(sheet_token: str, sheet_id: str, start_col: int, end_col: int,
                      px: int) -> None:
        """设置列宽 (列号从 1 开始, 含端点)"""
        if end_col < start_col:
            return
        r = FeishuSheetService._http(
            "PUT", f"/sheets/v2/spreadsheets/{sheet_token}/dimension_range",
            token=FeishuSheetService.token(),
            body={"dimension": {"sheetId": sheet_id, "majorDimension": "COLUMNS",
                                "startIndex": start_col, "endIndex": end_col},
                  "dimensionProperties": {"visible": True, "fixedSize": int(px)}})
        if r.get("code") != 0:
            raise ValueError(f"设置列宽失败: {r.get('code')} {r.get('msg')}")

    @staticmethod
    def _style(sheet_token: str, cell_range: str, style: Dict[str, Any]) -> None:
        r = FeishuSheetService._http(
            "PUT", f"/sheets/v2/spreadsheets/{sheet_token}/style",
            token=FeishuSheetService.token(),
            body={"appendStyle": {"range": cell_range, "style": style}})
        if r.get("code") != 0:
            raise ValueError(f"样式设置失败: {r.get('code')} {r.get('msg')}")

    @staticmethod
    def put_image(sheet_token: str, sheet_id: str, row: int, url: str,
                  width: int = 40, height: int = 40) -> bool:
        """商品图写入「图片」列单元格

        优先: 上传原图素材 + 创建浮动图片 (指定 40x40 显示尺寸, 原图分辨率 => 清晰)
        兜底: v2 values_image
        """
        try:
            if url not in _IMG_CACHE:
                req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urlopen(req, timeout=10) as resp:
                    _IMG_CACHE[url] = resp.read(5 * 1024 * 1024)
            raw = _IMG_CACHE[url]
            if not raw:
                return False

            # 1) 上传原图 (不压缩)
            try:
                import requests
                tok = FeishuSheetService.token()
                up = requests.post(
                    f"{API}/drive/v1/medias/upload_all",
                    headers={"Authorization": f"Bearer {tok}"},
                    data={"file_name": "p.jpg", "parent_type": "sheet_image",
                          "parent_node": sheet_token, "size": str(len(raw))},
                    files={"file": ("p.jpg", raw, "image/jpeg")}, timeout=30)
                info = up.json() if up.status_code == 200 else {}
                file_token = (info.get("data") or {}).get("file_token") or ""
                if file_token:
                    created = FeishuSheetService._http(
                        "POST",
                        f"/sheets/v3/spreadsheets/{sheet_token}/sheets/{sheet_id}/float_images",
                        token=tok, timeout=30,
                        body={"float_image_token": file_token,
                              "range": f"{sheet_id}!C{row}:C{row}",
                              "width": width, "height": height})
                    if created.get("code") == 0:
                        return True
            except Exception:
                pass

            # 2) 兜底: 老接口 (显示尺寸由图片本身决定, 先缩到显示尺寸)
            try:
                import io as _io

                from PIL import Image as _PILImage
                im = _PILImage.open(_io.BytesIO(raw)).convert("RGB")
                im.thumbnail((width, height))
                buf = _io.BytesIO()
                im.save(buf, format="JPEG", quality=95)
                raw = buf.getvalue()
            except Exception:
                pass
            img = base64.b64encode(raw).decode()
            r = FeishuSheetService._http(
                "POST", f"/sheets/v2/spreadsheets/{sheet_token}/values_image",
                token=FeishuSheetService.token(), timeout=40,
                body={"range": f"{sheet_id}!C{row}:C{row}", "image": img, "name": "p.jpg"})
            return r.get("code") == 0
        except Exception:
            return False

    @staticmethod
    def put_images(sheet_token: str, sheet_id: str,
                   tasks: List[tuple], workers: int = 1) -> Dict[str, Any]:
        """批量写图片: tasks = [(row, url)], 返回 {ok, fail, failed}"""
        if not tasks:
            return {"ok": 0, "fail": 0, "failed": []}
        ok = 0
        failed: List[tuple] = []
        if workers <= 1:
            for row, pic in tasks:
                if FeishuSheetService.put_image(sheet_token, sheet_id, row, pic):
                    ok += 1
                else:
                    failed.append((row, pic))
            return {"ok": ok, "fail": len(failed), "failed": failed}

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futs = [(task, pool.submit(FeishuSheetService.put_image, sheet_token,
                                       sheet_id, task[0], task[1])) for task in tasks]
            for task, f in futs:
                try:
                    if f.result():
                        ok += 1
                    else:
                        failed.append(task)
                except Exception:
                    failed.append(task)
        return {"ok": ok, "fail": len(failed), "failed": failed}

    # ────────── 数据 ──────────
    @staticmethod
    def _build_rows(month: str = "") -> List[Dict[str, Any]]:
        conn = get_db_connection()
        try:
            sql = ("SELECT o.id, o.order_sn, o.gmt_order, o.order_amount, o.purchase_price, "
                   "o.bill_freight, IFNULL(o.other_fee, '') AS other_fee, o.mail_profit, "
                   "o.order_status, o.order_status_text, "
                   "o.items_json FROM fm_orders o")
            params: List[Any] = []
            if month:
                sql += " WHERE o.gmt_order LIKE ?"
                params.append(month + "%")
            sql += " ORDER BY o.gmt_order"
            orders = conn.execute(sql, params).fetchall()
        finally:
            conn.close()

        out: List[Dict[str, Any]] = []
        for o in orders:
            status = str(o["order_status"] or "").strip().lower()
            text = str(o["order_status_text"] or "")
            if status in CANCELLED_STATUSES or any(k in text for k in CANCELLED_TEXT_KEYS):
                continue
            try:
                items = json.loads(o["items_json"] or "[]")
            except Exception:
                items = []
            skus, titles, pic = [], [], ""
            qty_total = 0
            for it in items:
                it = it or {}
                try:
                    qty_total += int(it.get("quantity") or 0)
                except Exception:
                    pass
                s = str(it.get("platformOuterSkuId") or it.get("platformItemId") or "").strip()
                if s and s not in skus:
                    skus.append(s)
                t = str(it.get("title") or "").strip()
                if t:
                    titles.append(t)
                if not pic:
                    pic = str(it.get("picUrl") or it.get("originalPicUrl") or "")
            amount = _round2(float(o["order_amount"] or 0))
            income = _round2(float(o["mail_profit"] or 0) / RATE)
            cost = _round2(float(o["purchase_price"] or 0))
            freight = _round2(float(o["bill_freight"] or 0))
            other = _round2(float(o["other_fee"] or 0))
            profit = _round2(income - cost - freight - other)
            sku_text = ",".join(skus)
            title = titles[0][:60] if titles else ""
            name = f"{sku_text}\n{title}" if title else sku_text
            if qty_total > 1:
                # 多件: 「2件」红色 + 商品信息
                sku_cell = [
                    {"text": f"{qty_total}件", "type": "text",
                     "segmentStyle": {"foreColor": "#ff0000"}},
                    {"text": " " + name, "type": "text"},
                ]
            else:
                sku_cell = name
            out.append({
                "key": str(o["order_sn"] or "").strip(),
                "row": [_date_serial((o["gmt_order"] or "")[:10]),
                        str(o["order_sn"] or ""), "",
                        sku_cell, amount, income, cost, freight, other, 0, profit, "", ""],
                "pic": pic,
            })
        return out

    # ────────── 表头 / 汇总 / 样式 ──────────
    @staticmethod
    def _ensure_layout(sheet_token: str, sheet_id: str, last_row: int) -> None:
        end = max(last_row, 3)
        FeishuSheetService.write_range(sheet_token, sheet_id, "A1:M1", [HEADERS])
        formula = lambda txt: {"type": "formula", "text": txt}
        FeishuSheetService.write_range(sheet_token, sheet_id, "E2:K2", [[
            formula(f"=SUM(E3:E{end})"), formula(f"=SUM(F3:F{end})"),
            formula(f"=SUM(G3:G{end})"), formula(f"=SUM(H3:H{end})"),
            formula(f"=SUM(I3:I{end})"), formula(f"=SUM(J3:J{end})"),
            formula("=F2-G2-H2-I2-J2")]])
        merged = FeishuSheetService.merged_rects(sheet_token, sheet_id)
        for col_idx in (0, 1, 2, 3, 11, 12):       # A/B/C/D/L/M 与第2行合并
            col = chr(ord("A") + col_idx)
            if (0, 1, col_idx, col_idx) in merged:
                continue
            try:
                FeishuSheetService.merge(sheet_token, f"{sheet_id}!{col}1:{col}2")
            except Exception:
                pass

        # hAlign: 0=左对齐 1=居中 2=右对齐; vAlign: 1=垂直居中
        FeishuSheetService._style(sheet_token, f"{sheet_id}!A1:M2", {
            "font": {"bold": True, "fontFamily": "宋体"},
            "backColor": "#DDEBF7", "hAlign": 1, "vAlign": 1})
        FeishuSheetService._style(sheet_token, f"{sheet_id}!A3:M{end}", {
            "vAlign": 1, "hAlign": 1, "font": {"fontFamily": "宋体"}})
        FeishuSheetService._style(sheet_token, f"{sheet_id}!D3:D{end}", {"hAlign": 0})
        FeishuSheetService._style(sheet_token, f"{sheet_id}!M3:M{end}", {"hAlign": 0})
        FeishuSheetService._style(sheet_token, f"{sheet_id}!E2:K{end}", {
            "formatter": "#,##0.00"})
        FeishuSheetService._style(sheet_token, f"{sheet_id}!A3:A{end}", {
            "formatter": "yyyy/MM/dd"})
        # 数据行行高 42
        FeishuSheetService.set_row_height(sheet_token, sheet_id, 3, end, px=42)
        # 列宽: 下单日期 92 / 图片 58
        FeishuSheetService.set_col_width(sheet_token, sheet_id, 1, 1, 92)
        FeishuSheetService.set_col_width(sheet_token, sheet_id, 2, 2, 150)
        FeishuSheetService.set_col_width(sheet_token, sheet_id, 3, 3, 45)

    @staticmethod
    def _highlight_zeros(sheet_token: str, sheet_id: str, rows: List[List[Any]],
                         start_row: int = 3, nonzero_bg: Optional[str] = None) -> int:
        """0 值单元格标黄; 非 0 恢复为无填充 (backColor=null) 或指定底色, 按连续段批量设置"""
        if nonzero_bg is None:
            nonzero_bg = None
        count = 0
        for col, ci in ZERO_COLS.items():
            cur: Any = None
            run_start = None

            def flush(end_idx: int, is_zero: bool) -> None:
                nonlocal count
                if run_start is None or end_idx < run_start:
                    return
                # 非 0: 传 null 清除填充 (飞书不支持空串/transparent)
                bg = "#FFF2CC" if is_zero else nonzero_bg
                try:
                    FeishuSheetService._style(
                        sheet_token, f"{sheet_id}!{col}{run_start}:{col}{end_idx}",
                        {"backColor": bg})
                except Exception:
                    pass
                if is_zero:
                    count += end_idx - run_start + 1

            for offset, r in enumerate(rows):
                idx = start_row + offset
                zero = False
                if len(r) > ci and not isinstance(r[ci], (dict, list)):
                    try:
                        zero = float(str(r[ci]).replace(",", "") or 0) == 0
                    except Exception:
                        zero = False
                if zero != cur:
                    if cur is not None:
                        flush(idx - 1, bool(cur))
                    cur = zero
                    run_start = idx
            if cur is not None:
                flush(start_row + len(rows) - 1, bool(cur))
        return count

    # ────────── 图片补齐 ──────────
    @staticmethod
    def _img_mark_key(sheet_id: str) -> str:
        return f"feishu_img_row_{sheet_id}"

    @staticmethod
    def _img_mark(sheet_id: str) -> int:
        try:
            return int(get_setting(FeishuSheetService._img_mark_key(sheet_id)) or 0)
        except Exception:
            return 0

    @staticmethod
    def _pic_of(order_no: str) -> str:
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT items_json FROM fm_orders WHERE order_sn = ? LIMIT 1",
                               (order_no,)).fetchone()
        finally:
            conn.close()
        if not row:
            return ""
        try:
            items = json.loads(row["items_json"] or "[]")
        except Exception:
            return ""
        if not items:
            return ""
        it = items[0] or {}
        return str(it.get("picUrl") or it.get("originalPicUrl") or "")

    @staticmethod
    def _safe_backfill(month: str) -> None:
        try:
            FeishuSheetService.backfill_images(month)
        except Exception as exc:
            print(f"⚠️ 补图失败 {month}: {exc}")

    @staticmethod
    def backfill_images(month: str = "", delay: float = 0.35) -> Dict[str, Any]:
        """给「图片」列为空的明细行补商品图 (按订单号查库)"""
        cfg = FeishuSheetService.config()
        sheet_token = cfg["sheet_token"]
        if not sheet_token:
            raise ValueError("未配置 feishu_sheet_token")
        month = (month or datetime.now().strftime("%Y-%m"))[:7]
        title = month.replace("-", "")
        sheet_id = ""
        for s in FeishuSheetService.list_sheets(sheet_token):
            if s["title"] == title:
                sheet_id = s["sheet_id"]
                break
        if not sheet_id:
            return {"month": month, "filled": 0, "missing": 0, "msg": "子表不存在"}

        rows = FeishuSheetService.read_values(sheet_token, sheet_id, "A3:M300")
        marked = FeishuSheetService._img_mark(sheet_id)   # 已补过图的最大行号
        filled = missing = 0
        last_filled = marked
        for idx, r in enumerate(rows, start=3):
            if len(r) < 2 or not str(r[1] or "").strip():
                continue
            if idx <= marked:               # 该行之前已补过图 (浮动图片单元格没有值)
                continue
            pic_cell = r[2] if len(r) > 2 else ""
            if pic_cell:                    # 单元格里已有图
                continue
            order_no = str(r[1]).strip()
            pic = FeishuSheetService._pic_of(order_no)
            if not pic:
                missing += 1
                continue
            if FeishuSheetService.put_image(sheet_token, sheet_id, idx, pic):
                filled += 1
                last_filled = max(last_filled, idx)
            else:
                missing += 1
            time.sleep(delay)               # 控制节奏, 避免触发频控
        if last_filled > marked:
            set_setting(FeishuSheetService._img_mark_key(sheet_id), str(last_filled))
        print(f"🖼️ {month}: 补图 {filled} 张, 缺失 {missing} 张")
        return {"month": month, "filled": filled, "missing": missing}

    @staticmethod
    def stats_month(month: str = "") -> Dict[str, Any]:
        """核算统计: 按在线表格同一模板口径 (_build_rows) 直接从本地库汇总, 不实时读在线文档"""
        month = (month or datetime.now().strftime("%Y-%m")).strip()[:7]
        title = month.replace("-", "")
        items = FeishuSheetService._build_rows(month)
        rows: List[Dict[str, Any]] = []
        warnings: List[Dict[str, str]] = []
        totals = {"amount": 0.0, "income": 0.0, "cost": 0.0, "freight": 0.0,
                  "other": 0.0, "ad": 0.0, "profit": 0.0}
        month_ad_fee = FeishuSheetService.get_month_ad_fee(month)
        from datetime import timedelta
        for it in items:
            r = it["row"]
            date_txt = str(r[0] or "")
            try:
                if date_txt and float(date_txt) > 20000:
                    date_txt = (date(1899, 12, 30) + timedelta(days=int(float(date_txt)))).strftime("%Y-%m-%d")
            except Exception:
                pass
            sku_raw = r[3]
            if isinstance(sku_raw, list):
                sku_txt = "".join(str(x.get("text", "")) for x in sku_raw if isinstance(x, dict))
            else:
                sku_txt = str(sku_raw or "")
            item = {
                "date": date_txt, "order_sn": str(r[1] or ""),
                "pic": it.get("pic", "") or "",
                "sku": sku_txt.replace("\n", " ").strip()[:80],
                "amount": round(float(r[4] or 0), 2), "income": round(float(r[5] or 0), 2),
                "cost": round(float(r[6] or 0), 2), "freight": round(float(r[7] or 0), 2),
                "other": round(float(r[8] or 0), 2), "ad": round(float(r[9] or 0), 2),
                "profit": round(float(r[10] or 0), 2),
            }
            rows.append(item)
            for k in totals:
                totals[k] = round(totals[k] + item[k], 2)
            if item["cost"] == 0:
                warnings.append({"order_sn": item["order_sn"], "field": "采购成本"})
            if item["freight"] == 0:
                warnings.append({"order_sn": item["order_sn"], "field": "运费"})
            if item["profit"] < 0:
                warnings.append({"order_sn": item["order_sn"], "field": "利润为负"})
        # 月度广告费只计入本月合计: 利润 = 订单收益 - 采购成本 - 运费 - 其他扣费 - 广告费
        totals["ad"] = round(totals["ad"] + month_ad_fee, 2)
        totals["profit"] = round(
            totals["income"] - totals["cost"] - totals["freight"] - totals["other"] - totals["ad"], 2)
        return {
            "month": month, "sheet_title": title,
            "count": len(rows), "totals": totals,
            "ad_fee": month_ad_fee,
            "warnings": warnings[:50], "warning_count": len(warnings),
            "rows": rows,
        }

    @staticmethod
    def url_for_month(month: str = "") -> Dict[str, str]:
        """返回某月子表的直达链接 (不存在则返回总表链接)"""
        cfg = FeishuSheetService.config()
        base = cfg.get("sheet_url") or ""
        month = (month or datetime.now().strftime("%Y-%m"))[:7]
        title = month.replace("-", "")
        sheet_id = ""
        try:
            for s in FeishuSheetService.list_sheets(cfg["sheet_token"]):
                if s["title"] == title:
                    sheet_id = s["sheet_id"]
                    break
        except Exception:
            pass
        url = f"{base}?sheet={sheet_id}" if (base and sheet_id) else base
        return {"month": month, "sheet_id": sheet_id, "url": url}

    # ────────── 主流程 ──────────
    @staticmethod
    def export_month(month: str, rebuild: bool = False) -> Dict[str, Any]:
        cfg = FeishuSheetService.config()
        sheet_token = cfg["sheet_token"]
        if not sheet_token:
            raise ValueError("未配置 feishu_sheet_token")
        month = (month or datetime.now().strftime("%Y-%m"))[:7]
        title = month.replace("-", "")

        sheets = FeishuSheetService.list_sheets(sheet_token)
        sheet_id = FeishuSheetService.get_or_create_sheet(sheet_token, title)
        if rebuild:
            # 删除重建, 顺带清掉历史合并区域 (飞书不支持取消合并)
            if len(sheets) <= 1:
                FeishuSheetService.get_or_create_sheet(sheet_token, f"{title}_tmp")
            FeishuSheetService.delete_sheet(sheet_token, sheet_id)
            sheet_id = FeishuSheetService.get_or_create_sheet(sheet_token, title)
            existing = []
        else:
            existing = FeishuSheetService.read_values(sheet_token, sheet_id, "A1:M300")
        seen = set()
        last_row = 2
        for idx, r in enumerate(existing, start=1):
            if any(str(c or "").strip() for c in r):
                last_row = max(last_row, idx)
            if idx >= 3:
                order_no = str(r[1] or "").strip() if len(r) > 1 else ""
                if order_no:
                    seen.add(order_no)

        items = FeishuSheetService._build_rows(month)
        new_items = [it for it in items if it["key"] not in seen]

        # 已有行: 数据发生变化(如采购价从 0 补录)则更新该行
        row_of: Dict[str, int] = {}
        for idx, r in enumerate(existing, start=1):
            if idx >= 3 and len(r) > 1 and str(r[1] or "").strip():
                row_of[str(r[1]).strip()] = idx
        update_rows: List[tuple] = []
        for it in items:
            r_idx = row_of.get(it["key"])
            if not r_idx or r_idx - 1 >= len(existing):
                continue
            old = existing[r_idx - 1]
            changed = False
            for ci in (0, 3, 4, 5, 6, 7, 8, 9, 10):
                if _norm_cell(old[ci] if len(old) > ci else "") != _norm_cell(it["row"][ci]):
                    changed = True
                    break
            if changed:
                update_rows.append((r_idx, it["row"]))

        start = last_row + 1
        if new_items:
            # 一次写入整块, 避免逐行请求
            block = [it["row"] for it in new_items]
            FeishuSheetService.write_range(
                sheet_token, sheet_id, f"A{start}:M{start + len(block) - 1}", block)
            # 图片: 随行写入 (顺序 + 节流, 已存在则跳过)
            tasks = [(start + i, it["pic"]) for i, it in enumerate(new_items)
                     if it.get("pic")]
            res = FeishuSheetService.put_images(sheet_token, sheet_id, tasks, workers=1)
            if res.get("failed"):
                time.sleep(1.5)
                res2 = FeishuSheetService.put_images(sheet_token, sheet_id,
                                                     res["failed"], workers=1)
                res = {"ok": res["ok"] + res2["ok"], "fail": res2["fail"]}
            if res["fail"] == 0:
                set_setting(FeishuSheetService._img_mark_key(sheet_id),
                            str(start + len(tasks) - 1))
            print(f"🖼️ {month}: 图片成功 {res['ok']} / 失败 {res['fail']}")

        if update_rows:
            for r_idx, row_vals in update_rows:
                FeishuSheetService.write_range(sheet_token, sheet_id,
                                               f"A{r_idx}:M{r_idx}", [row_vals])
            print(f"♻️ {month}: 更新已有行 {len(update_rows)} 行")

        final_last = max(start + len(new_items) - 1, 2)
        style_version = "v5"      # 样式逻辑变化时改这里, 强制重刷 (v5: 增加其他扣费列)
        mark_key = f"feishu_style_mark_{sheet_id}"
        mark = f"{style_version}|{final_last}"
        try:
            if rebuild or (get_setting(mark_key) or "") != mark:
                FeishuSheetService._ensure_layout(sheet_token, sheet_id, final_last)
                set_setting(mark_key, mark)
            all_rows = FeishuSheetService.read_values(
                sheet_token, sheet_id, f"A3:M{max(final_last, 3)}")
            n1 = FeishuSheetService._highlight_zeros(sheet_token, sheet_id, all_rows)
            summary = FeishuSheetService.read_values(
                sheet_token, sheet_id, "A2:K2", render="FormattedValue")
            n2 = FeishuSheetService._highlight_zeros(
                sheet_token, sheet_id, summary, start_row=2,
                nonzero_bg="#DDEBF7") if summary else 0
            print(f"🟨 {month}: 0 值标黄 {n1 + n2} 个单元格")
        except Exception as exc:
            print(f"⚠️ 飞书样式设置失败: {exc}")

        # 后台补图 (不阻塞导出响应)
        try:
            threading.Thread(
                target=FeishuSheetService._safe_backfill, args=(month,), daemon=True).start()
        except Exception:
            pass

        base = cfg["sheet_url"] or ""
        url = f"{base}?sheet={sheet_id}" if base else ""
        return {"month": month, "sheet": title, "sheet_id": sheet_id, "url": url,
                "total": len(items), "appended": len(new_items),
                "updated": len(update_rows),
                "skipped": len(items) - len(new_items) - len(update_rows),
                "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    @staticmethod
    def sync_orders(month: str = "", ensure_header: bool = True) -> Dict[str, Any]:
        """兼容旧接口"""
        return FeishuSheetService.export_month(month or datetime.now().strftime("%Y-%m"))
