"""腾讯文档在线表格导出 — TencentSheetService

「导出核算」直接写入腾讯文档在线表格（通过腾讯文档 MCP 服务），格式与飞书版本一致：
  第1行: 下单日期 | 订单号 | 图片 | sku | 订单金额 | 订单收益 | 采购成本 | 运费 | 其他扣费 | 广告费 | 利润 | 发票 | 优秀产品链接
  第2行: 各明细汇总 (SUM, 利润 = 订单收益-采购成本-运费-其他扣费-广告费)
  第3行起: 明细 (sku 单元格 = "SKU\\n品名", 图片列写入商品图)

按月分子表 (202611 / 202612 …), 只追加新订单, 已存在的不重复写。
凭证存 settings: tencent_docs_token (系统管理 → 通用 → 腾讯文档 MCP Token 维护)
目标表格存 settings: tencent_sheet_file_id / tencent_sheet_url (未配置时首次导出自动创建)
"""
import base64
import json
import math
import os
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

MCP_SHEET = "https://docs.qq.com/api/v6/sheet/mcp"     # 在线表格工具 (sheet-mcp)
MCP_GEN = "https://docs.qq.com/openapi/mcp"            # 通用文档/文件管理 (tencent-docs)

TARGET_TITLE = "ERP核算统计"
HEADERS = ["下单日期", "订单号", "图片", "sku", "订单金额", "订单收益", "采购成本",
           "运费", "其他扣费", "广告费", "利润", "发票", "优秀产品链接"]
# 下标: 0日期 1订单号 2图片 3sku 4金额 5收益 6成本 7运费 8其他扣费 9广告费 10利润 11发票 12链接
ZERO_COLS = {"E": 4, "F": 5, "G": 6, "H": 7, "I": 8, "J": 9, "K": 10}   # 0 值标黄列 -> 下标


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


_MIN_INTERVAL = 0.12          # 全局节流: 每秒最多 ~8 次请求
_LAST_CALL = {"ts": 0.0}
_THROTTLE_LOCK = threading.Lock()
_IMG_CACHE: Dict[str, str] = {}   # 图片 URL → base64 (嵌入单元格图片用)


class TencentSheetService:

    _AD_FEES_KEY = "accounting_month_ad_fees"

    # ────────── 月度广告费 (本地落库, 与飞书版口径一致) ──────────
    @staticmethod
    def get_month_ad_fee(month: str) -> float:
        """读取某月录入的广告费 (未录入返回 0)"""
        m = str(month or "").strip()[:7]
        raw = get_setting(TencentSheetService._AD_FEES_KEY, {})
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
        raw = get_setting(TencentSheetService._AD_FEES_KEY, {})
        data = dict(raw) if isinstance(raw, dict) else {}
        data[m] = v
        set_setting(TencentSheetService._AD_FEES_KEY, data)
        return {"month": m, "ad_fee": v}

    # ────────── MCP 基础请求 ──────────
    @staticmethod
    def token() -> str:
        """腾讯文档 MCP Token 统一从系统管理 (system_settings.tencent_docs_token) 读取"""
        tok = str(get_setting("tencent_docs_token", "") or "").strip()
        if not tok:
            raise ValueError("未配置腾讯文档 Token（请在 系统管理 → 归档·会话·令牌 中维护）")
        return tok

    @staticmethod
    def _raw(tool: str, args: Dict[str, Any], endpoint: str = MCP_SHEET,
             timeout: int = 60) -> Dict[str, Any]:
        """调用腾讯文档 MCP 工具 (JSON-RPC / tools/call), 返回 structuredContent/dict"""
        payload = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 1000000,
                   "method": "tools/call",
                   "params": {"name": tool, "arguments": args or {}}}
        data = json.dumps(payload).encode()
        last_err = "未知错误"
        for attempt in range(4):
            with _THROTTLE_LOCK:
                gap = time.time() - _LAST_CALL["ts"]
                wait = _MIN_INTERVAL - gap if gap < _MIN_INTERVAL else 0
                _LAST_CALL["ts"] = time.time() + max(wait, 0)
            if wait:
                time.sleep(wait)
            req = Request(endpoint, data=data, method="POST")
            req.add_header("Content-Type", "application/json; charset=utf-8")
            req.add_header("Accept", "application/json, text/event-stream")
            req.add_header("Authorization", TencentSheetService.token())
            try:
                with urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode() or "{}"
                    result = json.loads(raw)
            except HTTPError as exc:
                try:
                    result = json.loads(exc.read().decode() or "{}")
                except Exception:
                    result = {"error": {"message": f"HTTP {exc.code}"}}
            except Exception as exc:
                last_err = str(exc)
                time.sleep(min(1.0 * (2 ** attempt), 5.0))
                continue
            if result.get("error"):
                err = result["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise ValueError(f"腾讯文档调用失败({tool}): {msg}")
            res = result.get("result") or {}
            if res.get("isError"):
                txt = ""
                try:
                    txt = (res.get("content") or [{}])[0].get("text") or ""
                except Exception:
                    pass
                raise ValueError(f"腾讯文档调用失败({tool}): {txt or res}")
            sc = res.get("structuredContent")
            if isinstance(sc, dict):
                if sc.get("error"):
                    raise ValueError(f"腾讯文档调用失败({tool}): {sc.get('error')}")
                return sc
            try:
                txt = (res.get("content") or [{}])[0].get("text") or "{}"
                d = json.loads(txt)
                if isinstance(d, dict) and d.get("error"):
                    raise ValueError(f"腾讯文档调用失败({tool}): {d.get('error')}")
                return d if isinstance(d, dict) else {"data": d}
            except ValueError:
                raise
            except Exception:
                return {"text": txt}
        raise ValueError(f"腾讯文档请求失败({tool}): {last_err}")

    # ────────── 配置 / 目标表格 ──────────
    @staticmethod
    def config() -> Dict[str, str]:
        return {"file_id": (get_setting("tencent_sheet_file_id") or "").strip(),
                "sheet_url": (get_setting("tencent_sheet_url") or "").strip()}

    @staticmethod
    def save_config(token: str = "", file_id: str = "", sheet_url: str = "") -> Dict[str, str]:
        if token:
            set_setting("tencent_docs_token", token.strip())
        if file_id:
            set_setting("tencent_sheet_file_id", file_id.strip())
        if sheet_url:
            set_setting("tencent_sheet_url", sheet_url.strip())
        return TencentSheetService.config()

    @staticmethod
    def ensure_target_file() -> Dict[str, str]:
        """返回目标在线表格 (file_id, url); 未配置时在个人空间自动创建一个"""
        cfg = TencentSheetService.config()
        if cfg["file_id"]:
            return {"file_id": cfg["file_id"], "url": cfg["sheet_url"]}
        d = TencentSheetService._raw(
            "manage.create_file",
            {"file_type": "sheet", "title": TARGET_TITLE}, endpoint=MCP_GEN)
        fid = str(d.get("file_id") or "")
        url = str(d.get("url") or "")
        if not fid:
            raise ValueError(f"创建腾讯文档在线表格失败: {d}")
        set_setting("tencent_sheet_file_id", fid)
        set_setting("tencent_sheet_url", url)
        return {"file_id": fid, "url": url}

    # ────────── 子表 ──────────
    @staticmethod
    def list_sheets(file_id: str = "") -> List[Dict[str, str]]:
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        d = TencentSheetService._raw("get_sheet_info", {"file_id": fid})
        return [{"sheet_id": s.get("sheet_id", ""), "title": s.get("sheet_name", ""),
                 "row_count": int(s.get("row_count") or 0),
                 "col_count": int(s.get("col_count") or 0)}
                for s in (d.get("sheets") or [])]

    @staticmethod
    def get_or_create_sheet(file_id: str, title: str, row_count: int = 1000) -> str:
        for s in TencentSheetService.list_sheets(file_id):
            if s["title"] == title:
                return s["sheet_id"]
        d = TencentSheetService._raw("add_sheet", {
            "file_id": file_id, "name": title, "append_index": True,
            "row_count": max(200, int(row_count)), "col_count": 13})
        sid = str(d.get("sheet_id") or "")
        if not sid:
            raise ValueError(f"新建子表未返回 sheet_id: {d}")
        return sid

    @staticmethod
    def delete_sheet(file_id: str, sheet_id: str) -> None:
        TencentSheetService._raw("delete_sheet", {"file_id": file_id, "sheet_id": sheet_id})

    # ────────── 单元格读写 ──────────
    @staticmethod
    def read_values(sheet_id: str, r1: int, c1: int, r2: int, c2: int,
                    file_id: str = "") -> List[List[Any]]:
        """读取 [r1..r2] 行 [c1..c2] 列 (0 基, 含端点), 返回二维数组 (空单元格为 "")"""
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        d = TencentSheetService._raw("get_cell_data", {
            "file_id": fid, "sheet_id": sheet_id,
            "start_row": r1, "end_row": r2, "start_col": c1, "end_col": c2,
            "return_csv": False, "include_formula": False})
        nrows = max(0, r2 - r1 + 1)
        ncols = max(0, c2 - c1 + 1)
        grid: List[List[Any]] = [["" for _ in range(ncols)] for _ in range(nrows)]
        for cell in (d.get("cells") or []):
            try:
                rr = int(cell.get("row")) - r1
                cc = int(cell.get("col")) - c1
            except Exception:
                continue
            if not (0 <= rr < nrows and 0 <= cc < ncols):
                continue
            vt = str(cell.get("value_type") or "").upper()
            if vt == "NUMBER":
                v: Any = cell.get("number_value")
            elif vt == "BOOL":
                v = bool(cell.get("bool_value"))
            elif vt == "RICH_STRING":
                v = "".join(str(seg.get("text") or seg.get("string_value") or "")
                            for seg in (cell.get("rich_string") or []))
                if not v:
                    v = str(cell.get("string_value") or "")
            elif vt == "FORMULA":
                v = cell.get("number_value") or cell.get("string_value") or ""
            else:
                v = cell.get("string_value") or ""
            grid[rr][cc] = v
        return grid

    @staticmethod
    def write_range(sheet_id: str, r1: int, c1: int, rows: List[List[Any]],
                    file_id: str = "") -> None:
        """把二维数据写入以 (r1, c1) 为左上角的区域 (0 基)"""
        if not rows:
            return
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        vals: List[Dict[str, Any]] = []
        for ri, row in enumerate(rows):
            for ci, v in enumerate(row):
                r = r1 + ri
                c = c1 + ci
                if v is None or v == "":
                    vals.append({"row": r, "col": c, "value_type": "STRING", "string_value": ""})
                elif isinstance(v, bool):
                    vals.append({"row": r, "col": c, "value_type": "BOOL", "bool_value": v})
                elif isinstance(v, (int, float)):
                    vals.append({"row": r, "col": c, "value_type": "NUMBER",
                                 "number_value": float(v)})
                elif isinstance(v, list):
                    segs = []
                    for seg in v:
                        if not isinstance(seg, dict):
                            continue
                        item: Dict[str, Any] = {"text": str(seg.get("text", ""))}
                        fc = str(((seg.get("segmentStyle") or {}).get("foreColor")) or "").strip()
                        if fc:
                            item["font_color"] = fc
                        segs.append(item)
                    vals.append({"row": r, "col": c, "value_type": "RICH_STRING",
                                 "rich_string": segs})
                else:
                    vals.append({"row": r, "col": c, "value_type": "STRING",
                                 "string_value": str(v)})
        if vals:
            TencentSheetService._raw("set_range_value", {
                "file_id": fid, "sheet_id": sheet_id, "values": vals})

    @staticmethod
    def _write_formulas(sheet_id: str, row: int, formulas: Dict[int, str],
                        file_id: str = "") -> None:
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        vals = [{"row": row, "col": c, "value_type": "FORMULA", "formula": f}
                for c, f in formulas.items()]
        if vals:
            TencentSheetService._raw("set_range_value", {
                "file_id": fid, "sheet_id": sheet_id, "values": vals})

    @staticmethod
    def _style(sheet_id: str, r1: int, c1: int, r2: int, c2: int,
               file_id: str = "", **style: Any) -> None:
        if r2 < r1 or c2 < c1:
            return
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        args: Dict[str, Any] = {"file_id": fid, "sheet_id": sheet_id,
                                "start_row": r1, "start_col": c1,
                                "end_row": r2, "end_col": c2}
        args.update(style)
        TencentSheetService._raw("set_cell_style", args)

    @staticmethod
    def merge(sheet_id: str, r1: int, c1: int, r2: int, c2: int,
              file_id: str = "") -> None:
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        TencentSheetService._raw("merge_cell", {
            "file_id": fid, "sheet_id": sheet_id,
            "start_row": r1, "start_col": c1, "end_row": r2, "end_col": c2})

    @staticmethod
    def set_dimension_size(sheet_id: str, dimensions: List[Dict[str, Any]],
                           file_id: str = "") -> None:
        if not dimensions:
            return
        fid = file_id or TencentSheetService.ensure_target_file()["file_id"]
        TencentSheetService._raw("set_dimension_size", {
            "file_id": fid, "sheet_id": sheet_id, "dimensions": dimensions})

    # ────────── 数据 (本地库汇总, 与在线表格模板口径一致) ──────────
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
                sku_cell: Any = [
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
    def _ensure_layout(file_id: str, sheet_id: str, last_idx: int) -> None:
        """last_idx: 最后一条数据的 0 基行号 (数据从第 3 行即下标 2 开始)"""
        last_idx = max(last_idx, 2)
        last_row_num = last_idx + 1          # Excel 行号 (1 基)
        TencentSheetService.write_range(sheet_id, 0, 0, [HEADERS], file_id=file_id)
        TencentSheetService._write_formulas(sheet_id, 1, {
            4: f"=SUM(E3:E{last_row_num})",
            5: f"=SUM(F3:F{last_row_num})",
            6: f"=SUM(G3:G{last_row_num})",
            7: f"=SUM(H3:H{last_row_num})",
            8: f"=SUM(I3:I{last_row_num})",
            9: f"=SUM(J3:J{last_row_num})",
            10: "=F2-G2-H2-I2-J2",
        }, file_id=file_id)
        # A/B/C/D/L/M 列与第 2 行合并 (已合并时忽略报错)
        for c in (0, 1, 2, 3, 11, 12):
            try:
                TencentSheetService.merge(sheet_id, 0, c, 1, c, file_id=file_id)
            except Exception:
                pass
        # 表头样式
        TencentSheetService._style(
            sheet_id, 0, 0, 1, 12, file_id=file_id,
            bold=True, bg_color="FFDDEBF7", horizontal_align="center",
            vertical_align="center", font_family="宋体")
        # 数据区样式
        TencentSheetService._style(
            sheet_id, 2, 0, last_idx, 12, file_id=file_id,
            vertical_align="center", horizontal_align="center", font_family="宋体")
        TencentSheetService._style(sheet_id, 2, 3, last_idx, 3, file_id=file_id,
                                   horizontal_align="left", wrap_text=True)
        TencentSheetService._style(sheet_id, 2, 12, last_idx, 12, file_id=file_id,
                                   horizontal_align="left")
        TencentSheetService._style(sheet_id, 1, 4, last_idx, 10, file_id=file_id,
                                   number_format_pattern="#,##0.00")
        TencentSheetService._style(sheet_id, 2, 0, last_idx, 0, file_id=file_id,
                                   number_format_pattern="yyyy/m/d")
        # 行高 32pt (约 42px) + 列宽: A 92 / B 150 / C 45
        TencentSheetService.set_dimension_size(sheet_id, [
            {"dimension_type": "row", "start_index": 0, "end_index": 1, "size": 24},
            {"dimension_type": "row", "start_index": 2, "end_index": last_idx, "size": 32},
            {"dimension_type": "col", "index": 0, "size": 92},
            {"dimension_type": "col", "index": 1, "size": 150},
            {"dimension_type": "col", "index": 2, "size": 45},
            {"dimension_type": "col", "index": 3, "size": 220},
        ], file_id=file_id)

    @staticmethod
    def _estimate_lines(text: str, width_px: float = 220.0) -> int:
        """按列宽估算自动换行后的行数 (全角约 14px / 半角约 7px, 默认字号)"""
        lines = 0
        for para in str(text or "").split("\n"):
            w = 0.0
            n = 1
            for ch in para:
                cw = 14.0 if ord(ch) > 0x2E7F else 7.2
                if w + cw > width_px - 10:
                    n += 1
                    w = cw
                else:
                    w += cw
            lines += n
        return max(1, lines)

    @staticmethod
    def _fit_data_row_heights(file_id: str, sheet_id: str,
                              rows: List[List[Any]]) -> None:
        """按 sku 列换行后的行数撑开各数据行行高, 保证内容完整展示"""
        dims: List[Dict[str, Any]] = []
        for i, r in enumerate(rows):
            cell = r[3] if len(r) > 3 else ""
            if isinstance(cell, list):
                cell = "".join(str(seg.get("text", "")) for seg in cell if isinstance(seg, dict))
            n = TencentSheetService._estimate_lines(str(cell or ""), 220.0)
            dims.append({"dimension_type": "row", "index": 2 + i,
                         "size": min(300, max(30, n * 16 + 6))})
        if dims:
            try:
                TencentSheetService.set_dimension_size(sheet_id, dims, file_id=file_id)
            except Exception as exc:      # noqa: BLE001
                print(f"⚠️ 核算统计行高设置失败: {exc}")

    @staticmethod
    def _highlight_zeros(file_id: str, sheet_id: str, rows: List[List[Any]],
                         start_idx: int = 2, nonzero_bg: Optional[str] = None) -> int:
        """0 值单元格标黄; 非 0 恢复为空底色 (或指定底色), 按连续段批量设置"""
        count = 0
        for _col, ci in ZERO_COLS.items():
            cur: Any = None
            run_start = None

            def flush(end_idx: int, is_zero: bool) -> None:
                nonlocal count
                if run_start is None or end_idx < run_start:
                    return
                bg = "FFFFF2CC" if is_zero else (nonzero_bg or "")
                try:
                    TencentSheetService._style(sheet_id, run_start, ci, end_idx, ci,
                                               file_id=file_id, bg_color=bg)
                except Exception:
                    pass
                if is_zero:
                    count += end_idx - run_start + 1

            for offset, rv in enumerate(rows):
                idx = start_idx + offset
                zero = False
                if len(rv) > ci and not isinstance(rv[ci], (dict, list)):
                    try:
                        zero = float(str(rv[ci]).replace(",", "") or 0) == 0
                    except Exception:
                        zero = False
                if zero != cur:
                    if cur is not None:
                        flush(idx - 1, bool(cur))
                    cur = zero
                    run_start = idx
            if cur is not None:
                flush(start_idx + len(rows) - 1, bool(cur))
        return count

    # ────────── 图片 (浮动图片按 URL 插入) ──────────
    @staticmethod
    def _img_mark_key(sheet_id: str) -> str:
        return f"tencent_img_row_{sheet_id}"

    @staticmethod
    def _img_mark(sheet_id: str) -> int:
        try:
            return int(float(get_setting(TencentSheetService._img_mark_key(sheet_id)) or 0))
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
    def _image_b64(url: str, timeout: int = 20) -> str:
        """下载图片并转 base64 (带缓存); 失败返回空串"""
        u = str(url or "").strip()
        if not u:
            return ""
        if u in _IMG_CACHE:
            return _IMG_CACHE[u]
        try:
            req = Request(u, headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            if not raw or len(raw) > 8 * 1024 * 1024:
                return ""
            b64 = base64.b64encode(raw).decode()
            _IMG_CACHE[u] = b64
            return b64
        except Exception:
            return ""

    @staticmethod
    def put_cell_image(sheet_id: str, row_idx: int, col_idx: int, url: str,
                       file_id: str = "", file_url: str = "") -> bool:
        """把图片嵌入指定单元格 (与货代登记表一致的单元格内嵌图, 非浮动图)"""
        b64 = TencentSheetService._image_b64(url)
        if not b64:
            return False
        args: Dict[str, Any] = {"sheet_id": sheet_id, "row_index": int(row_idx),
                                "col_index": int(col_idx), "content": b64}
        if file_id:
            args["file_id"] = file_id
        else:
            args["file_url"] = file_url
        try:
            TencentSheetService._raw("insert_image", args)
            return True
        except Exception:
            return False

    @staticmethod
    def put_images(file_id: str, sheet_id: str, tasks: List[tuple],
                   delay: float = 0.10) -> Dict[str, Any]:
        """tasks: [(行号(0 基), 图片 URL)] → 把商品图嵌入该行「图片」列 (C 列) 单元格"""
        ok = 0
        failed: List[tuple] = []
        for row_idx, url in tasks:
            if not url:
                continue
            if TencentSheetService.put_cell_image(sheet_id, row_idx, 2, url, file_id=file_id):
                ok += 1
            else:
                failed.append((row_idx, url))
            if delay:
                time.sleep(delay)
        return {"ok": ok, "fail": len(failed), "failed": failed}

    @staticmethod
    def backfill_images(month: str = "", delay: float = 0.15) -> Dict[str, Any]:
        """给「图片」列缺图的明细行补商品图 (按订单号查库)"""
        target = TencentSheetService.ensure_target_file()
        fid = target["file_id"]
        month = (month or datetime.now().strftime("%Y-%m"))[:7]
        title = month.replace("-", "")
        sheet_id = ""
        for s in TencentSheetService.list_sheets(fid):
            if s["title"] == title:
                sheet_id = s["sheet_id"]
                break
        if not sheet_id:
            return {"month": month, "filled": 0, "missing": 0, "msg": "子表不存在"}
        rows = TencentSheetService.read_values(sheet_id, 2, 0, 299, 12, file_id=fid)
        marked = TencentSheetService._img_mark(sheet_id)
        filled = missing = 0
        last_filled = marked
        tasks: List[tuple] = []
        start_row = 3                      # Excel 行号
        for i, r in enumerate(rows):
            row_num = start_row + i
            if len(r) < 2 or not str(r[1] or "").strip():
                continue
            if row_num <= marked:
                continue
            if len(r) > 2 and str(r[2] or "").strip():
                continue
            pic = TencentSheetService._pic_of(str(r[1]).strip())
            if not pic:
                missing += 1
                continue
            tasks.append((row_num - 1, pic))   # 0 基行号
        if tasks:
            res = TencentSheetService.put_images(fid, sheet_id, tasks, delay=delay)
            filled = res["ok"]
            missing += res["fail"]
            if res["ok"]:
                last_filled = max(last_filled, tasks[-1][0] + 1)
        if last_filled > marked:
            set_setting(TencentSheetService._img_mark_key(sheet_id), str(last_filled))
        print(f"🖼️ {month}: 补图 {filled} 张, 缺失 {missing} 张")
        return {"month": month, "filled": filled, "missing": missing}

    # ────────── 核算统计 (本地库汇总) ──────────
    @staticmethod
    def stats_month(month: str = "") -> Dict[str, Any]:
        """核算统计: 按在线表格同一模板口径 (_build_rows) 直接从本地库汇总, 不实时读在线文档"""
        month = (month or datetime.now().strftime("%Y-%m")).strip()[:7]
        title = month.replace("-", "")
        items = TencentSheetService._build_rows(month)
        rows: List[Dict[str, Any]] = []
        warnings: List[Dict[str, str]] = []
        totals = {"amount": 0.0, "income": 0.0, "cost": 0.0, "freight": 0.0,
                  "other": 0.0, "ad": 0.0, "profit": 0.0}
        month_ad_fee = TencentSheetService.get_month_ad_fee(month)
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
        """返回某月子表的直达链接 (不存在则返回总表链接; 未配置/未创建返回空)"""
        cfg = TencentSheetService.config()
        base = cfg.get("sheet_url") or ""
        month = (month or datetime.now().strftime("%Y-%m"))[:7]
        title = month.replace("-", "")
        if not cfg.get("file_id"):
            return {"month": month, "sheet_id": "", "url": ""}
        sheet_id = ""
        try:
            for s in TencentSheetService.list_sheets(cfg["file_id"]):
                if s["title"] == title:
                    sheet_id = s["sheet_id"]
                    break
        except Exception:
            pass
        url = f"{base}?tab={sheet_id}" if (base and sheet_id) else base
        return {"month": month, "sheet_id": sheet_id, "url": url}

    # ────────── 主流程 ──────────
    @staticmethod
    def export_month(month: str, rebuild: bool = False) -> Dict[str, Any]:
        month = (month or datetime.now().strftime("%Y-%m"))[:7]
        title = month.replace("-", "")
        target = TencentSheetService.ensure_target_file()
        file_id = target["file_id"]
        base_url = target.get("url") or ""

        items = TencentSheetService._build_rows(month)
        sheets = TencentSheetService.list_sheets(file_id)
        sheet_id = TencentSheetService.get_or_create_sheet(
            file_id, title, row_count=max(200, len(items) + 20))
        if rebuild:
            # 删除重建, 顺带清掉历史合并区域 (腾讯文档合并后难以取消)
            if len(sheets) <= 1:
                TencentSheetService.get_or_create_sheet(file_id, f"{title}_tmp")
            TencentSheetService.delete_sheet(file_id, sheet_id)
            sheet_id = TencentSheetService.get_or_create_sheet(
                file_id, title, row_count=max(200, len(items) + 20))
            existing: List[List[Any]] = []
        else:
            existing = TencentSheetService.read_values(sheet_id, 0, 0, 299, 12, file_id=file_id)
        seen = set()
        last_idx = 1
        for idx, r in enumerate(existing):
            if any(str(c or "").strip() for c in r):
                last_idx = max(last_idx, idx)
            if idx >= 2:
                order_no = str(r[1] or "").strip() if len(r) > 1 else ""
                if order_no:
                    seen.add(order_no)

        new_items = [it for it in items if it["key"] not in seen]

        # 已有行: 数据发生变化(如采购价从 0 补录)则更新该行
        row_of: Dict[str, int] = {}
        for idx, r in enumerate(existing):
            if idx >= 2 and len(r) > 1 and str(r[1] or "").strip():
                row_of[str(r[1]).strip()] = idx
        update_rows: List[tuple] = []
        for it in items:
            r_idx = row_of.get(it["key"])
            if r_idx is None or r_idx >= len(existing):
                continue
            old = existing[r_idx]
            changed = False
            for ci in (0, 3, 4, 5, 6, 7, 8, 9, 10):
                if _norm_cell(old[ci] if len(old) > ci else "") != _norm_cell(it["row"][ci]):
                    changed = True
                    break
            if changed:
                update_rows.append((r_idx, it["row"]))

        start = last_idx + 1
        if new_items:
            block = [it["row"] for it in new_items]
            TencentSheetService.write_range(sheet_id, start, 0, block, file_id=file_id)
            tasks = [(start + i, it["pic"]) for i, it in enumerate(new_items) if it.get("pic")]
            if tasks:
                res = TencentSheetService.put_images(file_id, sheet_id, tasks)
                if res.get("failed"):
                    time.sleep(1.5)
                    res2 = TencentSheetService.put_images(file_id, sheet_id, res["failed"])
                    res = {"ok": res["ok"] + res2["ok"], "fail": res2["fail"]}
                if res["fail"] == 0 and tasks:
                    set_setting(TencentSheetService._img_mark_key(sheet_id),
                                str(tasks[-1][0] + 1))
                print(f"🖼️ {month}: 图片成功 {res['ok']} / 失败 {res['fail']}")

        if update_rows:
            for r_idx, row_vals in update_rows:
                TencentSheetService.write_range(sheet_id, r_idx, 0, [row_vals], file_id=file_id)
            print(f"♻️ {month}: 更新已有行 {len(update_rows)} 行")

        final_last = max(start + len(new_items) - 1, 1)
        style_version = "t2"
        mark_key = f"tencent_style_mark_{sheet_id}"
        mark = f"{style_version}|{final_last}"
        try:
            if rebuild or (get_setting(mark_key) or "") != mark:
                TencentSheetService._ensure_layout(file_id, sheet_id, final_last)
                set_setting(mark_key, mark)
            data_rows = TencentSheetService.read_values(
                sheet_id, 2, 0, max(final_last, 2), 12, file_id=file_id)
            TencentSheetService._fit_data_row_heights(file_id, sheet_id, data_rows)
            n1 = TencentSheetService._highlight_zeros(file_id, sheet_id, data_rows, start_idx=2)
            summary = TencentSheetService.read_values(sheet_id, 1, 0, 1, 10, file_id=file_id)
            n2 = TencentSheetService._highlight_zeros(
                file_id, sheet_id, summary, start_idx=1, nonzero_bg="FFDDEBF7") if summary else 0
            print(f"🟨 {month}: 0 值标黄 {n1 + n2} 个单元格")
        except Exception as exc:
            print(f"⚠️ 腾讯文档样式设置失败: {exc}")

        # 后台补图 (不阻塞导出响应)
        try:
            def _safe_backfill() -> None:
                try:
                    TencentSheetService.backfill_images(month)
                except Exception as exc:      # noqa: BLE001
                    print(f"⚠️ 补图失败 {month}: {exc}")
            threading.Thread(target=_safe_backfill, daemon=True).start()
        except Exception:
            pass

        url = f"{base_url}?tab={sheet_id}" if base_url else ""
        return {"month": month, "sheet": title, "sheet_id": sheet_id, "url": url,
                "total": len(items), "appended": len(new_items),
                "updated": len(update_rows),
                "skipped": len(items) - len(new_items) - len(update_rows),
                "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    @staticmethod
    def sync_orders(month: str = "", ensure_header: bool = True) -> Dict[str, Any]:
        """兼容旧接口"""
        return TencentSheetService.export_month(month or datetime.now().strftime("%Y-%m"))
