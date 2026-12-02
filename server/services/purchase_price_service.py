"""采购价导入 — PurchasePriceService

从 Excel (列含 sku / 采购成本) 读取 SKU 与采购价, 按 SKU 关联订单写入 fm_orders.purchase_price。

规则:
  - sku 单元格可能是「SKU\\n中文品名」, 取第一段作为 SKU
  - 文档中同一 SKU 出现多次 → 价格有歧义, 整组跳过 (不处理该 SKU 对应的订单)
  - 一个 SKU 命中多个订单时, 这些订单都写同一个采购价
"""
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Tuple

from server.database import get_db_connection


def _norm_text(v: Any) -> str:
    return str(v or "").replace("\r", " ").replace("\n", " ").strip()


def _parse_price(v: Any) -> str:
    t = str(v or "").strip().replace(",", "").replace("￥", "").replace("¥", "")
    try:
        n = float(t)
    except Exception:
        return ""
    return f"{n:.2f}".rstrip("0").rstrip(".")


class PurchasePriceService:

    @staticmethod
    def parse_excel(path: str) -> Tuple[Dict[str, str], Dict[str, int], int]:
        """返回 ({sku: price}, {sku: 出现次数}, 数据行数)"""
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb.worksheets[0]
        header_row, sku_col, price_col = 0, 0, 0
        for row in range(1, min(ws.max_row, 15) + 1):
            names = {}
            for col in range(1, ws.max_column + 1):
                t = _norm_text(ws.cell(row=row, column=col).value).lower().replace(" ", "")
                names[t] = col
            if "sku" in names and any(k in names for k in ("采购成本", "采购价", "采购价格", "成本")):
                header_row = row
                sku_col = names["sku"]
                price_col = next(names[k] for k in ("采购成本", "采购价", "采购价格", "成本") if k in names)
                break
        if not header_row:
            raise ValueError("未找到表头（需包含 sku 与 采购成本 列）")

        prices: Dict[str, str] = {}
        counts: Dict[str, int] = {}
        rows = 0
        for row in range(header_row + 1, ws.max_row + 1):
            sku_raw = ws.cell(row=row, column=sku_col).value
            price_raw = ws.cell(row=row, column=price_col).value
            if not sku_raw or price_raw in (None, ""):
                continue
            sku = _norm_text(sku_raw).split()[0]
            price = _parse_price(price_raw)
            if not sku or not price:
                continue
            rows += 1
            counts[sku] = counts.get(sku, 0) + 1
            prices[sku] = price          # 重复时后值覆盖, 但重复 SKU 最终会被跳过
        return prices, counts, rows

    @staticmethod
    def import_file(path: str, filename: str = "") -> Dict[str, Any]:
        prices, counts, rows = PurchasePriceService.parse_excel(path)

        dup_skus = sorted([s for s, c in counts.items() if c > 1])
        uniq = {s: p for s, p in prices.items() if counts.get(s, 0) == 1}

        conn = get_db_connection()
        updated_orders = 0
        matched_skus = 0
        unmatched: List[str] = []
        try:
            orders = conn.execute(
                "SELECT id, order_sn, items_json FROM fm_orders").fetchall()
            index: Dict[str, List[int]] = {}
            for o in orders:
                try:
                    items = json.loads(o["items_json"] or "[]")
                except Exception:
                    items = []
                skus = set()
                for it in items:
                    for k in ("platformOuterSkuId", "platformItemId"):
                        v = str((it or {}).get(k) or "").strip()
                        if v:
                            skus.add(v)
                for s in skus:
                    index.setdefault(s, []).append(o["id"])

            for sku, price in uniq.items():
                ids = index.get(sku) or []
                if not ids:
                    unmatched.append(sku)
                    continue
                matched_skus += 1
                for oid in ids:
                    conn.execute(
                        "UPDATE fm_orders SET purchase_price = ?, updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = ?", (price, oid))
                    updated_orders += 1
            conn.commit()
        finally:
            conn.close()

        return {"filename": filename or os.path.basename(path), "rows": rows,
                "unique_skus": len(uniq), "matched_skus": matched_skus,
                "updated_orders": updated_orders,
                "duplicate_skus": dup_skus, "unmatched_skus": unmatched,
                "imported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
