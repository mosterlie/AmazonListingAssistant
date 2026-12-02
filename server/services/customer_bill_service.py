"""客户账单 (初岛国际物流 结算清单) 导入 — CustomerBillService

解析 Excel: 表头行包含「转单号码」, 每行按转单号码 (即订单运单号) 落库,
订单详情按运单号关联展示账单字段 (收件人/地址/品名/件数/重量/计费重/运费/总应收等)。
重复导入同一转单号码会覆盖更新。
"""
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from server.database import get_db_connection

# 表头 -> 落库字段
_HEADER_MAP = {
    "序号": "seq_no",
    "业务日期": "biz_date",
    "客户单号": "customer_no",
    "转单号码": "transfer_no",
    "收件人": "receiver",
    "收件地址": "address",
    "中文品名": "product_name",
    "件数": "pieces",
    "件实重": "actual_weight",
    "尺寸": "size",
    "长": "length",
    "宽": "width",
    "高": "height",
    "三边和": "girth",
    "件材积重": "volume_weight",
    "总实重": "total_weight",
    "半抛计费": "half_charge",
    "计费重": "billing_weight",
    "运费": "freight",
    "偏远/其他附加": "remote_fee",
    "总应收": "total_receivable",
    "备注": "remark",
    "销售产品": "sale_product",
}

_FIELDS = list(dict.fromkeys(_HEADER_MAP.values()))


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v).strip()


class CustomerBillService:

    @staticmethod
    def _find_header(ws) -> tuple:
        """返回 (表头行号, {字段: 列号})"""
        for row in range(1, min(ws.max_row, 20) + 1):
            names = {}
            for col in range(1, ws.max_column + 1):
                text = _cell_text(ws.cell(row=row, column=col).value).replace(" ", "")
                if text in _HEADER_MAP:
                    names[_HEADER_MAP[text]] = col
            if "transfer_no" in names and len(names) >= 5:
                return row, names
        return 0, {}

    @staticmethod
    def import_file(path: str, filename: str = "") -> Dict[str, Any]:
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.worksheets[0]
        header_row, cols = CustomerBillService._find_header(ws)
        if not header_row:
            raise ValueError("未找到表头（需包含「转单号码」列），请使用初岛物流结算清单模板")

        # 抬头信息: 客户 / 结算日期
        customer_name, settle_date = "", ""
        for row in range(1, header_row):
            for col in range(1, min(ws.max_column, 8) + 1):
                t = _cell_text(ws.cell(row=row, column=col).value).replace(" ", "")
                if t in ("客户:", "客户：") and col < ws.max_column:
                    customer_name = _cell_text(ws.cell(row=row, column=col + 1).value)
                if t in ("结算:", "结算："):
                    settle_date = _cell_text(ws.cell(row=row, column=col + 1).value)

        batch = f"{datetime.now().strftime('%Y%m%d%H%M%S')}"
        conn = get_db_connection()
        rows_total = inserted = updated = skipped = 0
        try:
            empty_streak = 0
            for row in range(header_row + 1, ws.max_row + 1):
                rec = {f: _cell_text(ws.cell(row=row, column=cols[f]).value) if f in cols else ""
                       for f in _FIELDS}
                no = rec.get("transfer_no") or ""
                if not no:
                    empty_streak += 1
                    if empty_streak >= 5:
                        break
                    continue
                empty_streak = 0
                # 只接受纯数字运单号 (跳过「手机：…」等页脚/说明行)
                if not no.isdigit() or len(no) < 8:
                    skipped += 1
                    continue
                rows_total += 1
                exists = conn.execute(
                    "SELECT 1 FROM customer_bills WHERE transfer_no = ?",
                    (rec["transfer_no"],)).fetchone()
                placeholders = ",".join("?" * len(_FIELDS))
                sql = (f"INSERT INTO customer_bills ({','.join(_FIELDS)}, batch, customer_name, "
                       f"settle_date, filename, raw_json, imported_at) VALUES "
                       f"({placeholders},?,?,?,?,?,?)")
                values = [rec[f] for f in _FIELDS] + [
                    batch, customer_name, settle_date, filename,
                    json.dumps(rec, ensure_ascii=False),
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S")]
                if exists:
                    sets = ",".join(f"{f}=?" for f in _FIELDS)
                    conn.execute(
                        f"UPDATE customer_bills SET {sets}, batch=?, customer_name=?, "
                        "settle_date=?, filename=?, raw_json=?, imported_at=? "
                        "WHERE transfer_no=?",
                        [rec[f] for f in _FIELDS] + [
                            batch, customer_name, settle_date, filename,
                            json.dumps(rec, ensure_ascii=False),
                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            rec["transfer_no"]])
                    updated += 1
                else:
                    conn.execute(sql, values)
                    inserted += 1
                # 订单层级落库: 总应收 → 订单运费 (按 运单号 = 转单号码 关联)
                if rec.get("total_receivable"):
                    conn.execute(
                        "UPDATE fm_orders SET bill_freight = ? WHERE id IN ("
                        " SELECT op.order_id FROM fm_order_packages op"
                        " JOIN fm_packages p ON p.id = op.package_id"
                        " WHERE p.tracking_no = ?)",
                        (rec["total_receivable"], rec["transfer_no"]))
            conn.commit()
            linked = conn.execute(
                "SELECT COUNT(DISTINCT b.transfer_no) FROM customer_bills b "
                "WHERE EXISTS (SELECT 1 FROM fm_packages p WHERE p.tracking_no = b.transfer_no)"
            ).fetchone()[0]
        finally:
            conn.close()
        return {"batch": batch, "filename": filename or os.path.basename(path),
                "customer_name": customer_name, "settle_date": settle_date,
                "rows": rows_total, "inserted": inserted, "updated": updated,
                "skipped": skipped, "linked_orders": linked}

    @staticmethod
    def by_tracking(tracking_no: str) -> Dict[str, Any]:
        no = (tracking_no or "").strip()
        if not no:
            return {"tracking_no": "", "count": 0, "items": []}
        conn = get_db_connection()
        try:
            rows = conn.execute(
                f"SELECT {','.join(_FIELDS)}, batch, customer_name, settle_date, "
                "filename, imported_at FROM customer_bills WHERE transfer_no = ?", (no,)
            ).fetchall()
        finally:
            conn.close()
        items = [dict(r) for r in rows]
        return {"tracking_no": no, "count": len(items), "items": items}

    @staticmethod
    def list(page: int = 1, page_size: int = 50, keyword: str = "") -> Dict[str, Any]:
        where, params = "", []
        if keyword.strip():
            kw = f"%{keyword.strip()}%"
            where = (" WHERE transfer_no LIKE ? OR receiver LIKE ? OR address LIKE ? "
                     "OR product_name LIKE ? OR customer_no LIKE ?")
            params = [kw] * 5
        conn = get_db_connection()
        try:
            total = conn.execute(f"SELECT COUNT(1) c FROM customer_bills{where}", params).fetchone()["c"]
            page = max(1, int(page))
            page_size = min(200, max(1, int(page_size)))
            rows = conn.execute(
                f"SELECT {','.join(_FIELDS)}, imported_at FROM customer_bills{where} "
                "ORDER BY biz_date DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, (page - 1) * page_size]).fetchall()
        finally:
            conn.close()
        return {"total": total, "page": page, "page_size": page_size,
                "pages": (total + page_size - 1) // page_size,
                "items": [dict(r) for r in rows]}
