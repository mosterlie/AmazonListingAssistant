"""发货数据在线登记 — ShipDocTencentService

订单管理（PC 履约工作台）与订单手机端在「编辑 → 保存」补录后，自动把订单登记到
腾讯文档在线表格的「发货数据」子表：

- 发货数据中没有该订单（按「订单号」列匹配）→ 追加一行，字段口径与「复制」功能一致
- 发货数据中已有该订单 → 检查该行是否有「待补录」单元格，本次补录后已填写的则更新到在线文档
- 必填列（产品图片 / 国内包裹数量 / 国内单号 / 国际单号 / 亚马逊售卖单价 / 采购日期）
  仍为空时写入「待补录」红色字体

目标文档：settings.tencent_ship_doc_url，未配置时用默认地址
"""
import json
import re
from typing import Any, Dict, List, Optional

from server.database import get_db_connection, get_setting
from server.services.tencent_sheet_service import TencentSheetService

SHIP_DOC_URL_DEFAULT = "https://docs.qq.com/sheet/DWkhFaU9DdHN0WFJ2?tab=BB08J2"
SHIP_SHEET_NAME = "发货数据"
SHIPPED_SHEET_NAME = "已发货数据"
COL_COUNT = 16
PENDING = "待补录"
RED = "#FF0000"

# 0 采购日期 / 1 仓库发货日期 / 2 产品图片 / 3 产品名称及备注 / 4 国内包裹数量 /
# 5 国内单号 / 6 国际单号 / 7 订单号 / 8 收件人名字 / 9 亚马逊售卖单价 /
# 10 换单号 / 11 采购订单号 / 12 店铺 / 13 备注 / 14 与客户沟通 / 15 出库重量
COL_LABELS = ["采购日期", "仓库发货日期", "产品图片", "产品名称及备注", "国内包裹数量",
              "国内单号", "国际单号", "订单号", "收件人名字", "亚马逊售卖单价",
              "换单号", "采购订单号", "店铺", "备注", "与客户沟通", "出库重量"]
COL_PURCHASE_DATE = 0
COL_IMAGE = 2
COL_PRODUCT_NAME = 3
COL_PKG_COUNT = 4
COL_DOMESTIC_NO = 5
COL_INTL_NO = 6
COL_ORDER_SN = 7
COL_RECIPIENT = 8
COL_UNIT_PRICE = 9
COL_SHOP = 12
COL_REMARK = 13
REQUIRED_COLS = {COL_PURCHASE_DATE, COL_IMAGE, COL_PKG_COUNT, COL_DOMESTIC_NO,
                 COL_INTL_NO, COL_UNIT_PRICE}
INVALID_NOS = {"", "待补录", "待补充", "待定", "待填", "暂无", "无"}
CLIP_SHOP_ALIAS = {"A3IM82P5RF6MRV": "金梧汇辰"}


def _fmt_purchase_ymd(v: Any) -> str:
    """采购日期统一输出 YYYYMMDD (2026-10-03 / 2026/10/03 → 20261003)"""
    s = str(v if v is not None else "").strip()
    if not s:
        return ""
    m = re.match(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})", s)
    if m:
        return f"{m.group(1)}{m.group(2).zfill(2)}{m.group(3).zfill(2)}"
    digits = re.sub(r"\D", "", s)
    return digits[:8] if len(digits) >= 8 else digits


def _shop_alias(name: Any) -> str:
    name = str(name or "").strip()
    if not name:
        return ""
    if name in CLIP_SHOP_ALIAS:
        return CLIP_SHOP_ALIAS[name]
    for k, v in CLIP_SHOP_ALIAS.items():
        if k in name:
            return v
    return name


def _estimate_lines(text: str, width_px: float = 216.0) -> int:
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


# 来自 ERP 的列 (可被保存同步); 其余列 (仓库发货日期/换单号/采购订单号/与客户沟通/出库重量)
# 由货代在在线表手工填写, 不覆盖
SYNC_COLS = (0, 2, 3, 4, 5, 6, 7, 8, 9, 12, 13)


def _same_cell_value(cur_text: str, spec: Dict[str, Any]) -> bool:
    """在线文档现有文本与本次 ERP 值是否等价 (数值按数值比, 文本忽略空白/换行差异)"""
    cur = str(cur_text or "").strip()
    if spec.get("kind") == "number":
        try:
            return abs(float(cur.replace(",", "")) - float(spec.get("value") or 0)) < 0.005
        except Exception:
            return False
    if spec.get("kind") == "rich":
        expected = "".join(str(seg.get("text", "")) for seg in (spec.get("segs") or []))
    else:
        expected = str(spec.get("value") or "")
    expected = expected.strip()
    if cur == expected:
        return True
    num_re = r"-?\d[\d,]*(?:\.\d+)?"
    if re.fullmatch(num_re, cur) and re.fullmatch(num_re, expected):
        try:
            return abs(float(cur.replace(",", "")) - float(expected.replace(",", ""))) < 0.005
        except Exception:
            pass
    return re.sub(r"\s+", "", cur) == re.sub(r"\s+", "", expected)


def _pending_cell() -> Dict[str, Any]:
    return {"kind": "rich", "segs": [{"text": PENDING, "font_color": RED}]}


def _text_cell(text: str) -> Dict[str, Any]:
    return {"kind": "text", "value": str(text or "")}


def _num_cell(value: float) -> Dict[str, Any]:
    return {"kind": "number", "value": value}


class ShipDocTencentService:

    # ────────── 目标文档 / 子表 ──────────
    @staticmethod
    def doc_url() -> str:
        return (get_setting("tencent_ship_doc_url") or "").strip() or SHIP_DOC_URL_DEFAULT

    @staticmethod
    def _sheet_info_by_name(name: str) -> Optional[Dict[str, Any]]:
        url = ShipDocTencentService.doc_url()
        d = TencentSheetService._raw("get_sheet_info", {"file_url": url})
        for s in (d.get("sheets") or []):
            if str(s.get("sheet_name") or "") == name:
                ur = s.get("used_range") or {}
                return {"url": url, "sheet_id": s.get("sheet_id") or "",
                        "sheet_name": s.get("sheet_name") or "",
                        "row_count": int(s.get("row_count") or 200),
                        "used_rows": int(ur.get("row_count") or 0)}
        return None

    @staticmethod
    def _sheet_info() -> Dict[str, Any]:
        info = ShipDocTencentService._sheet_info_by_name(SHIP_SHEET_NAME)
        if not info:
            raise ValueError(f"腾讯文档中未找到「{SHIP_SHEET_NAME}」子表")
        return info

    @staticmethod
    def _order_in_sheet(info: Dict[str, Any], order_sn: str) -> Optional[int]:
        """仅在「订单号」列查找订单; 找到返回表格 0 基行号, 否则 None"""
        if not info or not order_sn:
            return None
        last_row = max(1, min(int(info.get("used_rows") or info.get("row_count") or 200) - 1,
                              int(info.get("row_count") or 200) - 1))
        d = TencentSheetService._raw("get_cell_data", {
            "file_url": info["url"], "sheet_id": info["sheet_id"],
            "start_row": 1, "end_row": last_row,
            "start_col": COL_ORDER_SN, "end_col": COL_ORDER_SN,
            "return_csv": False, "include_formula": False})
        for cell in (d.get("cells") or []):
            txt = str(cell.get("string_value") or "")
            if not txt and cell.get("rich_string"):
                txt = "".join(str(seg.get("text") or seg.get("string_value") or "")
                              for seg in (cell.get("rich_string") or []) if isinstance(seg, dict))
            if txt.strip() == order_sn:
                try:
                    return int(cell.get("row"))
                except Exception:
                    continue
        return None

    # ────────── 读取发货数据已有行 ──────────
    @staticmethod
    def _read_rows(info: Dict[str, Any]) -> Any:
        """读取 发货数据 第 2 行起的数据行; 返回 (rows, img_rows)
        rows[i] 对应表格 0 基行号 i+1 的 16 列文本; img_rows 为「产品图片」列已内嵌图片的行下标集合"""
        total_rows = max(1, min(info.get("used_rows") or 0, info.get("row_count") or 200))
        if total_rows <= 1:
            return [], set()
        last_row = total_rows - 1
        d = TencentSheetService._raw("get_cell_data", {
            "file_url": info["url"], "sheet_id": info["sheet_id"],
            "start_row": 1, "end_row": last_row,
            "start_col": 0, "end_col": COL_COUNT - 1,
            "return_csv": False, "include_formula": False})
        grid: List[List[str]] = [["" for _ in range(COL_COUNT)] for _ in range(last_row)]
        img_rows = set()
        for cell in (d.get("cells") or []):
            try:
                r = int(cell.get("row")) - 1
                c = int(cell.get("col"))
            except Exception:
                continue
            if not (0 <= r < len(grid) and 0 <= c < COL_COUNT):
                continue
            vt = str(cell.get("value_type") or "").upper()
            if vt == "RICH_STRING":
                # 腾讯文档富文本分段字段名是 string_value (非 text)
                txt = "".join(str(seg.get("text") or seg.get("string_value") or "")
                              for seg in (cell.get("rich_string") or []) if isinstance(seg, dict))
                if not txt:
                    txt = str(cell.get("string_value") or "")
            elif vt == "NUMBER":
                nv = cell.get("number_value")
                txt = "" if nv is None else (str(int(nv)) if float(nv).is_integer() else str(nv))
            elif vt == "BOOL":
                txt = str(bool(cell.get("bool_value")))
            else:
                txt = str(cell.get("string_value") or "")
            grid[r][c] = txt
            if c == COL_IMAGE and cell.get("image_url"):
                img_rows.add(r)
        return grid, img_rows

    # ────────── 计算发货数据一行 (与「复制」功能口径一致) ──────────
    @staticmethod
    def _build_cells(order_id: int) -> Dict[str, Any]:
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT * FROM fm_orders WHERE id = ?", (int(order_id),)).fetchone()
            if not row:
                raise ValueError("履约订单不存在")
            o = dict(row)
            tracking_no = ""
            try:
                p = conn.execute(
                    "SELECT p.tracking_no FROM fm_order_packages op "
                    "JOIN fm_packages p ON p.id = op.package_id "
                    "WHERE op.order_id = ? ORDER BY p.id LIMIT 1",
                    (int(order_id),)).fetchone()
                if p and p["tracking_no"]:
                    tracking_no = str(p["tracking_no"]).strip()
            except Exception:
                pass
            src_id = int(o.get("source_row_id") or 0)
            if not tracking_no and src_id:
                try:
                    m = conn.execute("SELECT tracking_no FROM miaoshou_orders WHERE id = ?",
                                     (src_id,)).fetchone()
                    if m and m["tracking_no"]:
                        tracking_no = str(m["tracking_no"]).strip()
                except Exception:
                    pass
        finally:
            conn.close()

        try:
            items = json.loads(o.get("items_json") or "[]") or []
        except Exception:
            items = []
        try:
            raw = json.loads(o.get("raw_json") or "{}") or {}
        except Exception:
            raw = {}
        it = (items[0] if items else {}) or {}
        qty = 0
        for x in items:
            try:
                qty += int(x.get("quantity") or 0)
            except Exception:
                pass
        sku = str(it.get("platformOuterSkuId") or it.get("platformItemId")
                  or it.get("platformSkuId") or it.get("sku") or "").strip()

        # 商品标识 (中文): 复用订单侧识别结果, 没有时回退英文标题
        label = ""
        try:
            from server.services.fulfillment_service import FulfillmentService
            labels = FulfillmentService._product_labels([(src_id, o.get("order_sn") or "")])
            lb = (labels.get(f"id:{src_id}")
                  or labels.get(f"sn:{o.get('order_sn') or ''}") or {})
            label = str(lb.get("label") or "").strip()
        except Exception:
            label = ""
        if not label:
            label = str(it.get("title") or it.get("name") or it.get("productName") or "").strip()
        sku_text = "\n".join([x for x in (sku, label) if x])

        # 亚马逊售卖单价: 在线产品售价优先, 兜底商品 originalPrice
        unit = 0.0
        try:
            from server.services.online_product_service import OnlineProductService
            lb2 = OnlineProductService.labels_for_skus([sku])
            hit = lb2.get(sku) or {}
            unit = float(hit.get("price") or 0)
        except Exception:
            unit = 0.0
        if not unit:
            try:
                unit = float(it.get("originalPrice") or 0)
            except Exception:
                unit = 0.0

        ci = raw.get("consigneeInfo") or {}
        recipient = str(ci.get("name") or ci.get("receiverName")
                        or ci.get("consigneeName") or "").strip()
        oi = raw.get("orderInfo") or {}
        remark = str(oi.get("appNote") or oi.get("sellerNote") or oi.get("buyerMessage") or "").strip()

        pic = str(it.get("originalPicUrl") or it.get("picUrl") or "").strip()
        purchase_date = _fmt_purchase_ymd(o.get("purchase_date"))
        pkg_cnt = int(o.get("domestic_package_count") or 0)
        domestic_no = str(o.get("domestic_tracking_no") or "").strip()
        order_sn = str(o.get("order_sn") or "").strip()
        shop = _shop_alias(o.get("shop_name"))

        cells: List[Dict[str, Any]] = []
        # 0 采购日期
        cells.append(_num_cell(int(purchase_date)) if purchase_date.isdigit() else _pending_cell())
        # 1 仓库发货日期
        cells.append(_text_cell(""))
        # 2 产品图片
        cells.append({"kind": "image", "url": pic} if pic else _pending_cell())
        # 3 产品名称及备注
        cells.append(_text_cell(sku_text))
        # 4 国内包裹数量
        if pkg_cnt > 0:
            if qty > 1:
                cells.append({"kind": "rich", "segs": [
                    {"text": str(pkg_cnt)},
                    {"text": f"（{qty}件商品）", "font_color": RED}]})
            else:
                cells.append(_num_cell(pkg_cnt))
        else:
            cells.append(_pending_cell())
        # 5 国内单号
        cells.append(_text_cell(domestic_no) if domestic_no not in INVALID_NOS else _pending_cell())
        # 6 国际单号
        cells.append(_text_cell(tracking_no) if tracking_no else _pending_cell())
        # 7 订单号
        cells.append(_text_cell(order_sn))
        # 8 收件人名字
        cells.append(_text_cell(recipient))
        # 9 亚马逊售卖单价
        if unit > 0:
            u = int(round(unit))
            if qty > 1:
                cells.append({"kind": "rich", "segs": [
                    {"text": str(u)},
                    {"text": f"（{qty}件共{u * qty}）", "font_color": RED}]})
            else:
                cells.append(_num_cell(u))
        else:
            cells.append(_pending_cell())
        # 10 换单号 / 11 采购订单号
        cells.append(_text_cell(""))
        cells.append(_text_cell(""))
        # 12 店铺
        cells.append(_text_cell(shop))
        # 13 备注
        cells.append(_text_cell(remark))
        # 14 与客户沟通 / 15 出库重量
        cells.append(_text_cell(""))
        cells.append(_text_cell(""))

        return {"order_sn": order_sn, "cells": cells, "pic": pic,
                "product_name": sku_text}

    # ────────── 单元格写入 ──────────
    @staticmethod
    def _to_value(spec: Dict[str, Any], row: int, col: int) -> Dict[str, Any]:
        kind = spec.get("kind")
        if kind == "number":
            return {"row": row, "col": col, "value_type": "NUMBER",
                    "number_value": float(spec.get("value") or 0)}
        if kind == "rich":
            segs = []
            for seg in (spec.get("segs") or []):
                item: Dict[str, Any] = {"text": str(seg.get("text", ""))}
                fc = seg.get("font_color")
                if fc:
                    item["font_color"] = fc
                segs.append(item)
            return {"row": row, "col": col, "value_type": "RICH_STRING", "rich_string": segs}
        if kind == "image":
            # 图片单元格文本留空, 另以浮动图片插入
            return {"row": row, "col": col, "value_type": "STRING", "string_value": ""}
        return {"row": row, "col": col, "value_type": "STRING",
                "string_value": str(spec.get("value") or "")}

    @staticmethod
    def _insert_image(info: Dict[str, Any], row_idx: int, url: str) -> bool:
        """把商品图嵌入「产品图片（必填）」单元格 (与货代表格一致: 单元格内嵌图);
        失败时回退为红色「待补录」"""
        ok = TencentSheetService.put_cell_image(
            info["sheet_id"], int(row_idx), COL_IMAGE, url, file_url=info["url"])
        if not ok:
            try:
                TencentSheetService._raw("set_range_value", {
                    "file_url": info["url"], "sheet_id": info["sheet_id"],
                    "values": [ShipDocTencentService._to_value(
                        _pending_cell(), int(row_idx), COL_IMAGE)]})
            except Exception:
                pass
        return ok

    @staticmethod
    def _ensure_row_space(info: Dict[str, Any], needed_idx: int) -> None:
        row_count = int(info.get("row_count") or 200)
        if needed_idx < row_count:
            return
        add = needed_idx - row_count + 5
        TencentSheetService._raw("insert_dimension", {
            "file_url": info["url"], "sheet_id": info["sheet_id"],
            "dimension_type": "row", "index": row_count - 1,
            "direction": "after", "count": add})
        info["row_count"] = row_count + add

    @staticmethod
    def _fit_row_height(info: Dict[str, Any], row_idx: int, product_text: str) -> None:
        """按「产品名称及备注」换行后的行数撑开行高, 保证内容完整展示"""
        try:
            n = _estimate_lines(product_text, 216.0)
            h = min(300, max(30, n * 16 + 6))
            TencentSheetService._raw("set_dimension_size", {
                "file_url": info["url"], "sheet_id": info["sheet_id"],
                "dimensions": [{"dimension_type": "row", "index": int(row_idx),
                                "size": h}]})
        except Exception as exc:      # noqa: BLE001
            print(f"⚠️ 发货数据行高设置失败: {exc}")

    @staticmethod
    def _style_row(info: Dict[str, Any], row_idx: int) -> None:
        """数据行样式与参考表一致: 全部水平/垂直居中, 产品名称及备注列自动换行"""
        try:
            TencentSheetService._raw("set_cell_style", {
                "file_url": info["url"], "sheet_id": info["sheet_id"],
                "start_row": int(row_idx), "start_col": 0,
                "end_row": int(row_idx), "end_col": COL_COUNT - 1,
                "horizontal_align": "center", "vertical_align": "center"})
            TencentSheetService._raw("set_cell_style", {
                "file_url": info["url"], "sheet_id": info["sheet_id"],
                "start_row": int(row_idx), "start_col": COL_PRODUCT_NAME,
                "end_row": int(row_idx), "end_col": COL_PRODUCT_NAME,
                "wrap_text": True})
        except Exception as exc:      # noqa: BLE001
            print(f"⚠️ 发货数据行样式设置失败: {exc}")

    # ────────── 主流程 ──────────
    @staticmethod
    def sync_order(order_id: int) -> Dict[str, Any]:
        """把订单登记/更新到腾讯文档「发货数据」; 失败抛异常"""
        info = ShipDocTencentService._sheet_info()
        payload = ShipDocTencentService._build_cells(order_id)
        order_sn = payload["order_sn"]
        cells = payload["cells"]
        rows, img_rows = ShipDocTencentService._read_rows(info)

        # 查找订单号所在行 (行号: 下标 0 = 表格第 2 行)
        match_idx: Optional[int] = None
        for i, r in enumerate(rows):
            if str(r[COL_ORDER_SN] or "").strip() == order_sn:
                match_idx = i
                break

        result: Dict[str, Any] = {
            "order_sn": order_sn, "action": "unchanged", "row": None,
            "updated_cols": [], "pending_fields": [],
        }

        if match_idx is None:
            # 「已发货数据」里已有该订单 → 不再新增到「发货数据」
            shipped_info = None
            try:
                shipped_info = ShipDocTencentService._sheet_info_by_name(SHIPPED_SHEET_NAME)
            except Exception:
                shipped_info = None
            if shipped_info:
                shipped_row = ShipDocTencentService._order_in_sheet(shipped_info, order_sn)
                if shipped_row is not None:
                    result["action"] = "in_shipped"
                    result["row"] = shipped_row + 1
                    return result
            # 两张表都不存在 → 追加到「发货数据」最后一个非空行之后
            # rows[i] 对应表格 0 基行号 i+1 (第 2 行起)
            last_arr = -1
            for i, r in enumerate(rows):
                if any(str(x or "").strip() for x in r):
                    last_arr = i
            append_row0 = last_arr + 2            # 表格 0 基行号
            ShipDocTencentService._ensure_row_space(info, append_row0)
            values = [ShipDocTencentService._to_value(cells[c], append_row0, c)
                      for c in range(COL_COUNT)]
            TencentSheetService._raw("set_range_value", {
                "file_url": info["url"], "sheet_id": info["sheet_id"], "values": values})
            if cells[COL_IMAGE].get("kind") == "image":
                try:
                    if not ShipDocTencentService._insert_image(info, append_row0, payload["pic"]):
                        print("⚠️ 发货数据图片嵌入失败, 已回退为待补录")
                except Exception as exc:
                    print(f"⚠️ 发货数据插图失败: {exc}")
            ShipDocTencentService._style_row(info, append_row0)
            ShipDocTencentService._fit_row_height(info, append_row0, payload.get("product_name") or "")
            result["action"] = "appended"
            result["row"] = append_row0 + 1       # 表格行号 (1 基)
            result["pending_fields"] = [
                COL_LABELS[c] for c in range(COL_COUNT)
                if cells[c].get("kind") == "rich"
                and str((cells[c].get("segs") or [{}])[0].get("text", "")) == PENDING]
            return result

        # 已存在 → 同步 ERP 派生列: 在线文档为空 / 待补录 / 与本地不一致时更新
        cur_row = rows[match_idx]
        values: List[Dict[str, Any]] = []
        updated: List[int] = []
        red_cleared: List[int] = []
        for c in SYNC_COLS:
            spec = cells[c]
            cur_text = str(cur_row[c] or "")
            cur_empty = cur_text.strip() == ""
            cur_pending = PENDING in cur_text
            spec_pending = (spec.get("kind") == "rich" and str(
                (spec.get("segs") or [{}])[0].get("text", "")) == PENDING)
            if spec_pending:
                # ERP 该必填列为空: 文档为空 → 写入红色待补录;
                # 文档里原有值(被清空/删除) → 同步改为红色待补录
                if c in REQUIRED_COLS and c != COL_IMAGE and not cur_pending:
                    values.append(ShipDocTencentService._to_value(spec, match_idx + 1, c))
                    updated.append(c)
                elif c == COL_IMAGE and cur_empty:
                    values.append(ShipDocTencentService._to_value(spec, match_idx + 1, c))
                    updated.append(c)
                continue
            if spec.get("kind") != "image" and not str(spec.get("value") or "").strip():
                continue          # ERP 该列本身无值 → 不清空文档里已有内容
            if spec.get("kind") == "image":
                if match_idx in img_rows:
                    continue      # 文档已有内嵌图 → 不重复插入
                if cur_empty or cur_pending:
                    values.append(ShipDocTencentService._to_value(spec, match_idx + 1, c))
                    updated.append(c)
                continue
            if cur_pending or cur_empty or not _same_cell_value(cur_text, spec):
                values.append(ShipDocTencentService._to_value(spec, match_idx + 1, c))
                updated.append(c)
                if cur_pending:
                    red_cleared.append(c)   # 原为红色「待补录」→ 补录后恢复黑色字体
        if values:
            TencentSheetService._raw("set_range_value", {
                "file_url": info["url"], "sheet_id": info["sheet_id"], "values": values})
            for c in red_cleared:
                try:
                    TencentSheetService._raw("set_cell_style", {
                        "file_url": info["url"], "sheet_id": info["sheet_id"],
                        "start_row": match_idx + 1, "start_col": c,
                        "end_row": match_idx + 1, "end_col": c,
                        "font_color": ""})
                except Exception as exc:      # noqa: BLE001
                    print(f"⚠️ 清除待补录红色失败: {exc}")
            if COL_IMAGE in updated and cells[COL_IMAGE].get("kind") == "image":
                try:
                    if not ShipDocTencentService._insert_image(info, match_idx + 1, payload["pic"]):
                        print("⚠️ 发货数据图片嵌入失败, 已回退为待补录")
                except Exception as exc:
                    print(f"⚠️ 发货数据插图失败: {exc}")
            ShipDocTencentService._style_row(info, match_idx + 1)
            ShipDocTencentService._fit_row_height(
                info, match_idx + 1, str(cur_row[COL_PRODUCT_NAME] or ""))
            result["action"] = "updated"
        result["row"] = match_idx + 2
        result["updated_cols"] = [COL_LABELS[c] for c in updated]
        pending = []
        for c in REQUIRED_COLS:
            spec = cells[c]
            spec_pending = (spec.get("kind") == "rich" and str(
                (spec.get("segs") or [{}])[0].get("text", "")) == PENDING)
            if spec_pending:
                pending.append(COL_LABELS[c])
            elif PENDING in str(cur_row[c] or "") and c not in updated:
                pending.append(COL_LABELS[c])
        result["pending_fields"] = pending
        return result
