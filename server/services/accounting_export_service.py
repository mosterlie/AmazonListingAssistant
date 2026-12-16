"""核算导出 — AccountingExportService

按腾讯文档《2026xx月已sold》的口径导出订单核算表:
  列: 下单日期 | 图片 | sku | 订单金额 | 订单收益 | 采购成本 | 运费 | 其他扣费 | 广告费 | 利润 | 发票 | 优秀产品链接
  第 2 行 = 各明细行汇总 (SUM)
  明细: 订单收益 = 订单收益字段(mail_profit, 日元) / 24 (两位小数)
        利润 = 订单收益 - 采购成本 - 运费 - 其他扣费 - 广告费(行内, 目前无数据为 0)
        已取消 / 已关闭 / 已退还 / 退款 的订单不导出
"""
import io
import json
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from server.database import get_db_connection

RATE = 24          # 日元 → 人民币
# 不参与核算的订单状态 (已取消/关闭/作废)
CANCELLED_STATUSES = {"canceled", "cancelled", "cancel", "closed", "invalid", "void",
                      "returned", "refunded", "refund"}
CANCELLED_TEXT_KEYS = ("取消", "关闭", "作废", "退还", "退款")
HEADERS = ["下单日期", "图片", "sku", "订单金额", "订单收益",
           "采购成本", "运费", "其他扣费", "广告费", "利润", "发票", "优秀产品链接"]


def _num(v: Any) -> float:
    try:
        return float(v)
    except Exception:
        return 0.0


def _round2(v: float) -> float:
    """四舍五入(非银行家舍入)到两位小数"""
    return float(Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


_IMG_CACHE: Dict[str, bytes] = {}


class AccountingExportService:

    @staticmethod
    def _load_image(url: str):
        """下载并缓存图片, 失败返回 None"""
        try:
            from io import BytesIO
            from urllib.request import Request, urlopen

            from openpyxl.drawing.image import Image as XLImage
            if url not in _IMG_CACHE:
                req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urlopen(req, timeout=8) as resp:
                    data = resp.read(5 * 1024 * 1024)
                if not data:
                    return None
                _IMG_CACHE[url] = data
            return XLImage(BytesIO(_IMG_CACHE[url]))
        except Exception:
            return None

    @staticmethod
    def _sku_of(order: Dict[str, Any]) -> tuple:
        """返回 (sku 文本, 品名)"""
        try:
            raw = order["items_json"]
        except Exception:
            raw = ""
        try:
            items = json.loads(raw or "[]")
        except Exception:
            items = []
        skus, titles = [], []
        for it in items:
            it = it or {}
            sku = str(it.get("platformOuterSkuId") or it.get("platformItemId") or "").strip()
            if sku and sku not in skus:
                skus.append(sku)
            title = str(it.get("title") or "").strip()
            if title:
                titles.append(title)
        return ",".join(skus), (titles[0][:28] if titles else "")

    @staticmethod
    def rows(month: str = "") -> List[Dict[str, Any]]:
        month = (month or datetime.now().strftime("%Y-%m")).strip()[:7]
        conn = get_db_connection()
        try:
            all_rows = conn.execute(
                "SELECT id, order_sn, gmt_order, purchase_date, order_amount, purchase_price, "
                "bill_freight, IFNULL(other_fee, '') AS other_fee, items_json, mail_profit, "
                "order_status, order_status_text "
                "FROM fm_orders "
                "WHERE gmt_order LIKE ? ORDER BY gmt_order", (month + "%",)).fetchall()
        finally:
            conn.close()

        orders = []
        for o in all_rows:
            status = str(o["order_status"] or "").strip().lower()
            text = str(o["order_status_text"] or "")
            if status in CANCELLED_STATUSES or any(k in text for k in CANCELLED_TEXT_KEYS):
                continue                      # 已取消/关闭/作废: 不导出
            orders.append(o)

        out: List[Dict[str, Any]] = []
        for o in orders:
            sku, title = AccountingExportService._sku_of(o)
            amount = _num(o["order_amount"])
            # 订单收益: 取自订单收益字段 (mail_profit, 日元) → 人民币
            income = _round2(_num(o["mail_profit"]) / RATE)
            cost = _num(o["purchase_price"])
            freight = _num(o["bill_freight"])
            other = _num(o["other_fee"])
            ad = 0.0
            profit = _round2(income - cost - freight - other - ad)
            date = (o["gmt_order"] or "")[:10]          # 下单日期 = 订单下单时间
            pic = ""
            try:
                _items = json.loads(o["items_json"] or "[]")
                if _items:
                    pic = str(_items[0].get("picUrl") or _items[0].get("originalPicUrl") or "")
            except Exception:
                pic = ""
            out.append({
                "date": date, "sku": sku, "title": title, "order_sn": o["order_sn"],
                "pic": pic,
                "amount": _round2(amount), "cny": income, "cost": _round2(cost),
                "freight": _round2(freight), "other": _round2(other),
                "ad": _round2(ad), "profit": profit,
            })
        return out

    @staticmethod
    def export_xlsx(month: str = "") -> tuple:
        month = (month or datetime.now().strftime("%Y-%m")).strip()[:7]
        items = AccountingExportService.rows(month)

        wb = Workbook()
        ws = wb.active
        ws.title = f"{month.replace('-', '')}月已sold"

        bold = Font(bold=True)
        head_fill = PatternFill("solid", fgColor="DDEBF7")   # 浅蓝表头
        sum_fill = PatternFill("solid", fgColor="DDEBF7")
        zero_fill = PatternFill("solid", fgColor="FFF2CC")   # 0 值提醒
        center = Alignment(horizontal="center", vertical="center", wrap_text=True)

        # 表头 (第 1 行) + 汇总 (第 2 行)
        ws.append(HEADERS)
        for c in range(1, len(HEADERS) + 1):
            cell = ws.cell(row=1, column=c)
            cell.font = bold
            cell.fill = head_fill
            cell.alignment = center

        total_amount = _round2(sum(r["amount"] for r in items))
        total_income = _round2(sum(r["cny"] for r in items))
        total_cost = _round2(sum(r["cost"] for r in items))
        total_freight = _round2(sum(r["freight"] for r in items))
        total_other = _round2(sum(r["other"] for r in items))
        total_ad = _round2(sum(r["ad"] for r in items))
        total_profit = _round2(total_income - total_cost - total_freight - total_other - total_ad)
        ws.append(["", "", "", total_amount, total_income, total_cost, total_freight,
                   total_other, total_ad, None, "", ""])
        for c in range(1, len(HEADERS) + 1):
            ws.cell(row=2, column=c).fill = sum_fill
            ws.cell(row=2, column=c).font = bold

        # 第 2 行利润 = 订单收益 - 采购成本 - 运费 - 其他扣费 - 广告费 (公式)
        ws.cell(row=2, column=10).value = "=E2-F2-G2-H2-I2"

        # 第 2 行没有值的列: 合并第 1、2 行表头
        for c in range(1, len(HEADERS) + 1):
            v = ws.cell(row=2, column=c).value
            if v is None or v == "":
                ws.merge_cells(start_row=1, start_column=c, end_row=2, end_column=c)

        # 明细
        IMG_COLS = {2}
        for idx, r in enumerate(items, start=3):
            ws.append([r["date"], "", f'{r["sku"]}\n{r["title"]}'.strip(),
                       r["amount"], r["cny"], r["cost"], r["freight"], r["other"],
                       r["ad"], r["profit"], "", ""])
            ws.cell(row=idx, column=3).alignment = Alignment(wrap_text=True, vertical="center")
            ws.row_dimensions[idx].height = 42
            # 图片
            if r.get("pic"):
                img = AccountingExportService._load_image(r["pic"])
                if img is not None:
                    img.width, img.height = 54, 54
                    ws.add_image(img, f"B{idx}")
                    ws.cell(row=idx, column=2).alignment = center

        # 数值格式 + 0 值黄色提醒 (订单金额/订单收益/采购成本/运费/利润)
        for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
            for cell in row:
                if isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0.00"
        for r in range(2, ws.max_row + 1):
            for c in (4, 5, 6, 7, 8, 10):
                cell = ws.cell(row=r, column=c)
                if isinstance(cell.value, (int, float)) and float(cell.value) == 0:
                    cell.fill = zero_fill

        # 对齐: 除 sku(C) 与 优秀产品链接(K) 外, 表头与内容全部上下左右居中
        for row in ws.iter_rows(min_row=1, max_row=ws.max_row):
            for cell in row:
                if cell.column in (3, 12):
                    cell.alignment = Alignment(horizontal="left", vertical="center",
                                               wrap_text=True)
                    if cell.column == 3 and cell.row >= 3:
                        cell.font = Font(name="宋体", size=9)      # sku 内容: 9 号宋体
                else:
                    cell.alignment = Alignment(horizontal="center", vertical="center",
                                               wrap_text=(cell.row <= 2))

        widths = [12, 12, 34, 16, 14, 12, 10, 10, 10, 12, 12, 18]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.row_dimensions[1].height = 26
        ws.row_dimensions[2].height = 22
        ws.freeze_panes = "A3"

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf, f"核算_{month.replace('-', '')}.xlsx", {
            "month": month, "rows": len(items),
            "total_amount": total_amount, "total_profit": total_profit}
