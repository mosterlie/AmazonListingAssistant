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
import os
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List

from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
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

# 核算明细导出列 (key, 表头) — 顺序即 Excel 列顺序
DELIVERY_DETAIL_COLUMNS = [
    ("seq", "序号"),
    ("order_sn", "amazon订单号"),
    ("pic", "商品图"),
    ("label", "商品标识"),
    ("sku", "SKU"),
    ("order_amount", "订单金额(JPY)"),
    ("gmt_order", "下单时间"),
    ("order_status", "订单状态"),
    ("tracking_no", "运单号"),
    ("track_status", "运单状态"),
    ("track_desc", "最新轨迹"),
    ("track_time", "配达时间"),
    ("tax", "税费(JPY)"),
    ("commission", "佣金(JPY)"),
    ("points", "积分(JPY)"),
    ("income_jpy", "订单收益(JPY)"),
    ("income", "订单收益(CNY)"),
    ("purchase_price", "采购价(CNY)"),
    ("bill_freight", "运费(CNY)"),
    ("other_fee", "其他扣费(CNY)"),
    ("invoice", "发票附件"),
    ("remark", "备注"),
]
# 默认不勾选的导出列 (导出后隐藏该列, 数据仍保留在 Excel 中)
DEFAULT_HIDDEN_COLS = ("sku", "order_status", "tracking_no", "track_status",
                       "tax", "commission", "points", "income")
# 表头展示当月汇总的列
DELIVERY_SUMMARY_KEYS = ("income_jpy", "income", "purchase_price", "bill_freight", "other_fee")


def _num(v: Any) -> float:
    try:
        return float(v)
    except Exception:
        return 0.0


def _round2(v: float) -> float:
    """四舍五入(非银行家舍入)到两位小数"""
    return float(Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


_HEADER_CURRENCY_RE = re.compile(r"(\(JPY\)|\(CNY\))")


def _rich_header(text: str) -> CellRichText:
    """导出表头富文本: 仅括号中的 (JPY)/(CNY) 用橙色, 其余文字(含合计金额)黑色"""
    blocks = []
    for part in _HEADER_CURRENCY_RE.split(str(text or "")):
        if not part:
            continue
        if part == "(JPY)":
            color = "FFFF0000"
        elif part == "(CNY)":
            color = "FFB45309"
        else:
            color = "FF000000"
        blocks.append(TextBlock(InlineFont(rFont="Calibri", sz=11, b=True, color=color), part))
    return CellRichText(*blocks)


_IMG_CACHE: Dict[str, bytes] = {}


class AccountingExportService:

    @staticmethod
    def _fetch_pic_raw(url: str):
        """下载图片二进制 (带缓存), 返回 (bytes, ext) 或 (None, '')"""
        try:
            from urllib.request import Request, urlopen
            if url in _IMG_CACHE:
                data = _IMG_CACHE[url]
            else:
                req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urlopen(req, timeout=8) as resp:
                    data = resp.read(5 * 1024 * 1024)
                if not data:
                    return None, ""
                _IMG_CACHE[url] = data
            ext = ".jpg"
            if data[:8].startswith(b"\x89PNG"):
                ext = ".png"
            elif data[:4] == b"RIFF":
                ext = ".webp"
            elif data[:6] in (b"GIF87a", b"GIF89a"):
                ext = ".gif"
            return data, ext
        except Exception:
            return None, ""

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
    def delivery_detail(month: str = "", sort_by: str = "track_time",
                        sort_dir: str = "asc") -> Dict[str, Any]:
        """核算明细: 按月份列出「当月送达」的订单

        送达判定: 运单状态 = 派送妥投 (配達完了 track_time) 或 标记送达 (登记的送达日期 track_time),
        月份取 track_time 的 YYYY-MM。
        默认按配达时间由小到大排序; 支持按 track_time / gmt_order 升序或降序。
        字段: 序号/amazon 订单号/商品图/商品标识/SKU/订单金额/下单时间/订单状态/运单号/运单状态/
              最新轨迹/配达时间/收益/采购价/运费/其他扣费/税费/佣金/积分
        (税费/佣金/积分/订单收益JPY 按日元原值展示; 额外一列订单收益(CNY)=日元÷24)
        """
        month = (month or datetime.now().strftime("%Y-%m")).strip()[:7]
        sort_key = str(sort_by or "track_time").strip().lower()
        if sort_key not in ("track_time", "gmt_order"):
            sort_key = "track_time"
        sort_direction = "DESC" if str(sort_dir or "").strip().lower() in ("desc", "descending") else "ASC"
        sort_col = "IFNULL(m.track_time, '')" if sort_key == "track_time" else "IFNULL(o.gmt_order, '')"
        order_sql = f"ORDER BY {sort_col} {sort_direction}, o.id ASC"
        conn = get_db_connection()
        try:
            rows = conn.execute(
                f"""
                SELECT o.id AS fm_order_id, o.source_row_id, o.order_sn, o.gmt_order, o.order_status_text, o.order_amount,
                       o.mail_profit, o.purchase_price, o.bill_freight,
                       IFNULL(o.other_fee, '') AS other_fee,
                       IFNULL(o.remark, '') AS remark,
                       IFNULL(o.mail_tax, '') AS tax,
                       IFNULL(o.mail_commission, '') AS commission,
                       IFNULL(o.mail_points, 0) AS points,
                       o.items_json, o.raw_json,
                       m.tracking_no AS m_no, m.track_status_name, m.track_desc, m.track_time,
                       (SELECT p.tracking_no FROM fm_packages p
                         WHERE p.order_sn = o.order_sn LIMIT 1) AS pkg_no
                FROM miaoshou_orders m
                JOIN fm_orders o ON o.order_sn = m.order_sn
                WHERE IFNULL(m.track_status_name, '') IN ('派送妥投', '标记送达')
                  AND substr(IFNULL(m.track_time, ''), 1, 7) = ?
                  AND IFNULL(o.order_status, '') NOT IN ('cancelled', 'closed', 'returned', 'refunded')
                {order_sql}
                """, (month,)).fetchall()
        finally:
            conn.close()

        # 商品标识: 在线产品库 (与订单列表一致), 缺失时回退商品标题
        skus_all = []
        parsed = []
        for r in rows:
            try:
                items = json.loads(r["items_json"] or "[]")
            except Exception:
                items = []
            it = items[0] if isinstance(items, list) and items else {}
            sku = str(it.get("platformOuterSkuId") or it.get("platformItemId")
                      or it.get("platformSkuId") or "").strip()
            pic = str(it.get("picUrl") or it.get("originalPicUrl") or "")
            title = str(it.get("title") or it.get("name") or "").strip()
            skus_all.append(sku)
            parsed.append((r, sku, pic, title))
        labels = {}
        try:
            from server.services.online_product_service import OnlineProductService
            labels = OnlineProductService.labels_for_skus(skus_all)
        except Exception:
            labels = {}

        out = []
        seen = set()
        for r, sku, pic, title in parsed:
            sn = str(r["order_sn"] or "").strip()
            if not sn or sn in seen:
                continue
            seen.add(sn)
            lb = labels.get(sku, {}) if isinstance(labels, dict) else {}
            label_zh = str((lb or {}).get("zh") or "").strip()
            label_en = str((lb or {}).get("en") or "").strip()
            if not label_zh and not label_en:
                # 回退: 库内已有 product_label
                label_zh = title[:20]
            out.append({
                "seq": len(out) + 1,
                "order_id": int(r["fm_order_id"] or 0),
                "source_row_id": int(r["source_row_id"] or 0),
                "order_sn": sn,
                "pic": pic,
                "label_zh": label_zh,
                "label_en": label_en,
                "sku": sku,
                "order_amount": _round2(_num(r["order_amount"])),
                "gmt_order": str(r["gmt_order"] or "")[:16],
                "order_status_text": str(r["order_status_text"] or ""),
                "tracking_no": str(r["m_no"] or r["pkg_no"] or "").strip(),
                "track_status_name": str(r["track_status_name"] or ""),
                "track_desc": str(r["track_desc"] or ""),
                "track_time": str(r["track_time"] or ""),
                # 订单收益: JPY 原值 + CNY 折算(÷24)
                "income_jpy": _round2(_num(r["mail_profit"])),
                "income": _round2(_num(r["mail_profit"]) / RATE),
                "purchase_price": _round2(_num(r["purchase_price"])),
                "bill_freight": _round2(_num(r["bill_freight"])),
                "other_fee": _round2(_num(r["other_fee"])),
                "remark": str(r["remark"] or ""),
                # 税费/佣金/积分: 日元原值
                "tax": _round2(_num(r["tax"])),
                "commission": _round2(_num(r["commission"])),
                "points": r["points"] or 0,
            })

        # 采购发票等履约素材预览: 与订单管理列表同源 (fm_docs / fm_doc_previews)
        try:
            from server.services.fulfillment_service import FulfillmentService
            mats = FulfillmentService.materials_summary(
                [x["source_row_id"] for x in out if x.get("source_row_id")],
                [x["order_sn"] for x in out if x.get("order_sn")])
            for x in out:
                src = int(x.get("source_row_id") or 0)
                info = mats.get(str(src)) or mats.get("sn:" + (x.get("order_sn") or "")) or {}
                x["fm_docs"] = info.get("counts") or {}
                x["fm_doc_previews"] = info.get("previews") or {}
        except Exception:
            for x in out:
                x["fm_docs"] = {}
                x["fm_doc_previews"] = {}

        totals = {
            "count": len(out),
            "order_amount": _round2(sum(x["order_amount"] for x in out)),
            "income_jpy": _round2(sum(x["income_jpy"] for x in out)),
            "income": _round2(sum(x["income"] for x in out)),
            "purchase_price": _round2(sum(x["purchase_price"] for x in out)),
            "bill_freight": _round2(sum(x["bill_freight"] for x in out)),
            "other_fee": _round2(sum(x["other_fee"] for x in out)),
            "tax": _round2(sum(x["tax"] for x in out)),
            "commission": _round2(sum(x["commission"] for x in out)),
        }
        totals["profit"] = _round2(
            totals["income"] - totals["purchase_price"] - totals["bill_freight"] - totals["other_fee"])
        return {"month": month, "count": len(out), "totals": totals, "rows": out,
                "sort_by": sort_key, "sort_dir": sort_direction.lower()}

    @staticmethod
    def _resolve_selected_columns(cols: Any) -> List[str]:
        """解析导出列选择: 未传参数=按默认隐藏项; 传空=全部隐藏; 否则按传入 key 顺序保留有效列"""
        all_keys = [k for k, _ in DELIVERY_DETAIL_COLUMNS]
        if cols is None:
            return [k for k in all_keys if k not in DEFAULT_HIDDEN_COLS]
        if isinstance(cols, (list, tuple, set)):
            raw_items = [str(x).strip() for x in cols]
        else:
            raw_items = [x.strip() for x in str(cols).split(",")]
        wanted = {x for x in raw_items if x}
        return [k for k in all_keys if k in wanted]

    @staticmethod
    def delivery_detail_xlsx(month: str = "", cols: Any = None,
                             sort_by: str = "track_time", sort_dir: str = "asc") -> tuple:
        """核算明细导出 Excel (当月送达订单, 含序号/商品缩略图/备注/标题格内合计/列隐藏)"""
        month = (month or datetime.now().strftime("%Y-%m")).strip()[:7]
        data = AccountingExportService.delivery_detail(month, sort_by=sort_by, sort_dir=sort_dir)
        rows = data["rows"]
        totals = data.get("totals") or {}
        keys = [k for k, _ in DELIVERY_DETAIL_COLUMNS]
        total_map = {"income_jpy": totals.get("income_jpy", 0),
                     "income": totals.get("income", 0),
                     "purchase_price": totals.get("purchase_price", 0),
                     "bill_freight": totals.get("bill_freight", 0),
                     "other_fee": totals.get("other_fee", 0)}
        headers = []
        for key, title in DELIVERY_DETAIL_COLUMNS:
            if key in DELIVERY_SUMMARY_KEYS:
                title = f"{title}\n{_num(total_map.get(key)):,.2f}"
            headers.append(title)
        selected = set(AccountingExportService._resolve_selected_columns(cols))
        hidden_cols = [keys.index(k) + 1 for k in keys if k not in selected]

        wb = Workbook()
        ws = wb.active
        ws.title = f"{month.replace('-', '')}送达明细"
        bold = Font(bold=True)
        head_fill = PatternFill("solid", fgColor="DDEBF7")
        center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        head_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for c, title in enumerate(headers, 1):
            cell = ws.cell(row=1, column=c)
            cell.value = _rich_header(title) if ("(JPY)" in title or "(CNY)" in title) else title
            cell.font = bold
            cell.fill = head_fill
            cell.alignment = head_center
        ws.row_dimensions[1].height = 42

        for idx, r in enumerate(rows, start=2):
            label = r.get("label_zh") or r.get("label_en") or ""
            values = {
                "seq": r.get("seq", idx - 1),
                "order_sn": r["order_sn"], "pic": "", "label": label, "sku": r["sku"],
                "order_amount": r["order_amount"], "gmt_order": r["gmt_order"],
                "order_status": r["order_status_text"], "tracking_no": r["tracking_no"],
                "track_status": r["track_status_name"], "track_desc": r["track_desc"],
                "track_time": r["track_time"], "tax": r["tax"], "commission": r["commission"],
                "points": r["points"], "income_jpy": r["income_jpy"], "income": r["income"],
                "purchase_price": r["purchase_price"], "bill_freight": r["bill_freight"],
                "other_fee": r["other_fee"], "remark": r.get("remark") or "", "invoice": "",
            }
            ws.append([values.get(k, "") for k in keys])
            ws.row_dimensions[idx].height = 36
            # 商品图列: 预留下居中样式, 图片稍后以 WPS「嵌入单元格图片」写入 (DISPIMG)
            ws.cell(row=idx, column=3).alignment = center

        # 样式: 全部居中; 数值两位小数
        money_cols = (6, 13, 14, 16, 17, 18, 19, 20)
        for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
            for cell in row:
                cell.alignment = Alignment(horizontal="center", vertical="center",
                                           wrap_text=cell.column == 5)
                if cell.column in money_cols and isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0.00"
        for c in range(1, len(headers) + 1):
            ws.cell(row=1, column=c).alignment = head_center
        widths = [6, 24, 9, 16, 26, 17, 18, 10, 18, 10, 18, 20, 11, 11, 10, 17, 14, 14, 14, 15, 14, 24]
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        # 未勾选的导出列: 隐藏列 (数据仍保留在单元格中)
        for col_idx in hidden_cols:
            ws.column_dimensions[get_column_letter(col_idx)].hidden = True
        ws.freeze_panes = "A2"

        buf = io.BytesIO()
        wb.save(buf)
        raw = buf.getvalue()

        # 下载缩略图 (并发) → 用 WPS「嵌入单元格图片」方式内嵌 (不依赖外链, 删列随删)
        pics = [(idx, str(r.get("pic") or "").strip()) for idx, r in enumerate(rows, start=2)
                if str(r.get("pic") or "").strip()]
        cell_images = []
        if pics:
            try:
                from concurrent.futures import ThreadPoolExecutor
                urls = [u for _, u in pics]
                with ThreadPoolExecutor(max_workers=8) as pool:
                    fetched = list(pool.map(AccountingExportService._fetch_pic_raw, urls))
                for (idx, _u), (b, ext) in zip(pics, fetched):
                    if b:
                        cell_images.append((f"C{idx}", b, ext))
            except Exception:
                cell_images = []
        if cell_images:
            try:
                from server.services.wps_cell_image import insert_cell_images
                raw = insert_cell_images(raw, cell_images)
            except Exception as exc:
                print(f"⚠️ 核算明细嵌入图片失败(保留无图导出): {exc}")

        # 发票附件: 订单关联的发票以 OLE 附件对象嵌入 Excel (第 21 列「发票附件」)
        try:
            raw = AccountingExportService._embed_invoice_attachments(raw, rows, widths)
        except Exception as exc:
            print(f"⚠️ 核算明细嵌入发票附件失败(保留无附件导出): {exc}")
        return io.BytesIO(raw), f"核算明细_{month.replace('-', '')}.xlsx", data

    @staticmethod
    def _embed_invoice_attachments(raw: bytes, rows: List[Dict[str, Any]],
                                   widths: List[float]) -> bytes:
        """把订单直接关联的发票原件 (OLE Package) 嵌入明细 Excel 的「发票附件」列"""
        oids = [int(r.get("order_id") or 0) for r in rows if int(r.get("order_id") or 0)]
        if not oids:
            return raw
        conn = get_db_connection()
        try:
            marks = ",".join("?" * len(oids))
            doc_rows = conn.execute(f"""
                SELECT l.owner_id AS order_id, i.invoice_number, d.id AS doc_id,
                       d.owner_id AS doc_owner_id, d.file_name, d.stored_name, d.mime_type
                FROM fm_invoice_links l
                JOIN fm_invoices i ON i.id = l.invoice_id
                JOIN fm_documents d ON d.owner_type = 'invoice' AND d.owner_id = l.invoice_id
                                   AND d.category = 'invoice'
                WHERE l.owner_type = 'order' AND l.owner_id IN ({marks})
                ORDER BY i.invoice_date, i.id
            """, oids).fetchall()
        finally:
            conn.close()
        if not doc_rows:
            return raw
        from server.services.fulfillment_doc_service import UPLOADS_DIR
        by_order: Dict[int, List[Any]] = {}
        for r in doc_rows:
            by_order.setdefault(int(r["order_id"]), []).append(r)

        attachments = []
        for idx, r in enumerate(rows, start=2):          # 第 1 行表头(含合计), 数据从第 2 行开始
            docs = by_order.get(int(r.get("order_id") or 0)) or []
            for d in docs:
                path = os.path.join(UPLOADS_DIR, "fulfillment", "invoice",
                                    str(d["doc_owner_id"]), d["stored_name"] or "")
                if not os.path.isfile(path):
                    continue
                try:
                    with open(path, "rb") as fh:
                        content = fh.read()
                except Exception:
                    continue
                ext = os.path.splitext(str(d["file_name"] or ""))[1] or ".bin"
                attachments.append({
                    "row": idx, "col": 21, "filename": str(d["file_name"] or "invoice" + ext),
                    "data": content, "ext": ext})
        if not attachments:
            return raw
        from server.services.xlsx_ole_package import add_ole_attachments
        return add_ole_attachments(raw, attachments, col_widths=widths,
                                   row_height_pt=36, row1_pt=42, row2_pt=15)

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
