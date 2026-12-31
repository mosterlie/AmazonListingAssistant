"""
妙手订单包裹服务 (订单管理模块)

数据源: 妙手开放平台 `POST /open/v1/order/package/fetch/search_package_list`
    - 分页上限 pageSize=200 (实测 500 报错), 返回 data.total 可判断是否翻完
    - 妙手限频约 1 次/秒 → 页间 sleep 1.1s

落库: miaoshou_orders (package_id = opOrderPackageId 唯一, 同步按它幂等 UPSERT)
商品明细与原始报文以 JSON 存 items_json / raw_json, 详情弹窗直接渲染。
"""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from server.database import get_db_connection
from server.services.chudao_service import ChudaoService
from server.services.miaoshou_service import MiaoshouService, MiaoshouApiError
from server.services.order_doc_service import DOC_TYPES, OrderDocService
from server.services.sagawa_service import (
    looks_like_sagawa,
    track as sagawa_track,
    track_many as sagawa_track_many,
)
from server.services.waybill_service import WaybillService
from server.services.workbuddy_service import identify_products

PAGE_SIZE = 200          # 妙手单页上限
MAX_PAGES_PER_STATUS = 100   # 单状态翻页保护 (100×200 = 2 万单)
CALL_INTERVAL = 1.1      # 妙手限频: 约 1 次/秒

LABEL_LIMIT_PER_SYNC = 300   # 单次同步最多识别多少单商品标识 (控制耗时与费用)
LABEL_MAX_ATTEMPTS = 3       # 商品标识识别失败重试上限 (超过则跳过, 避免无限重试)

# 订单包裹状态 (妙手 appPackageStatus)
STATUS_OPTIONS = [
    {"value": "unpaid", "label": "未付款"},
    {"value": "wait_confirmed", "label": "待审核"},
    {"value": "wait_seller_send", "label": "待发货"},
    {"value": "wait_receiver_confirm", "label": "已发货"},
    {"value": "finished", "label": "已完成"},
    {"value": "cancelled", "label": "已关闭"},
    {"value": "returned", "label": "已发货退款"},
    {"value": "refunding", "label": "售后中"},
]
DEFAULT_STATUSES = [s["value"] for s in STATUS_OPTIONS]
CLOSED_STATUS = "cancelled"   # 已关闭 (退款/关闭) —— 列表与统计默认排除
MARK_DELIVERED_STATUS = "标记送达"   # 人工标记已送达 (物流未回传时的兜底)
# 已终态轨迹: 同步/轨迹刷新时跳过, 减少无效查询、提升同步速度
FINAL_TRACK_STATUSES = ("派送妥投", MARK_DELIVERED_STATUS)


def _now_local() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# 真实签收判定: 命中则不必再补佐川轨迹
# 注意: 不含「标记送达」—— 人工标记的订单仍要去佐川拉真实轨迹覆盖显示
_REAL_DELIVERED_RE = re.compile(r"签收|妥投|已送达|投递成功|delivered|配達完了", re.I)


def _is_newer(candidate: Any, current: Any) -> bool:
    """ISO 时间串比较: candidate 比 current 新 (current 为空视为更新)"""
    c = str(candidate or "").strip()
    if not c:
        return False
    cur = str(current or "").strip()
    return (not cur) or c > cur


_PURCHASE_PRICE_RE = re.compile(r"^\d{1,7}(\.\d{1,2})?$")


def _norm_purchase_price(raw: Any) -> str:
    """采购价规范化: 空 → ''; 合法数字(最多两位小数) → 原串; 其它抛 ValueError"""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return ""
    if not _PURCHASE_PRICE_RE.fullmatch(s):
        raise ValueError("采购价需为数字 (最多两位小数)")
    return s


def _merge_details(chudao: List[Dict[str, Any]],
                   sagawa: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """初岛轨迹 + 佐川官网轨迹合并

    - 统一按时间倒序 (前端时间线默认取第一条为最新)
    - 同一时间(精确到分)+描述 视为同一条, 保留先出现的 (初岛优先)
    - 每条带 track_source: chudao / sagawa, 供前端打来源标签
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    for source, items in (("chudao", chudao), ("sagawa", sagawa)):
        for raw in items or []:
            item = dict(raw)
            if not item.get("track_source"):     # 初岛未给来源时补上, 前端据此打标签
                item["track_source"] = source
            key = (str(item.get("track_occur_date") or "")[:16],
                   re.sub(r"\s+", "", str(item.get("track_description") or "")))
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    out.sort(key=lambda x: str(x.get("track_occur_date") or ""), reverse=True)
    return out


class OrderService:
    """妙手订单包裹: 同步入库 / 列表查询 / 详情 / 筛选项"""

    # ─────────────────────────── 同步入库 ───────────────────────────

    @staticmethod
    def _row_from_package(p: Dict[str, Any]) -> Dict[str, Any]:
        """妙手包裹对象 → miaoshou_orders 行"""
        order = p.get("orderInfo") or {}
        cons = p.get("consigneeInfo") or {}
        logi = p.get("logisticsAgentProductInfo") or {}
        items = p.get("items") or []

        def num(v):
            try:
                return float(v or 0)
            except (TypeError, ValueError):
                return 0.0

        return {
            "package_id": str(p.get("opOrderPackageId") or ""),
            "order_sn": (order.get("platformOrderSn") or "").strip(),
            "app_package_no": (p.get("appPackageNo") or "").strip(),
            "platform": (p.get("platform") or order.get("platform") or "").strip(),
            "platform_name": (p.get("platformName") or "").strip(),
            "site": (p.get("site") or order.get("site") or "").strip(),
            "shop_id": str(p.get("shopId") or order.get("shopId") or ""),
            "shop_name": (p.get("shopName") or p.get("shopNick") or "").strip(),
            "order_status": (order.get("appOrderStatus") or "").strip(),
            "order_status_text": (order.get("appOrderStatusText") or "").strip(),
            "platform_status": (order.get("platformOrderStatus") or "").strip(),
            "package_status": (p.get("appPackageStatus") or "").strip(),
            "package_status_text": (p.get("appPackageStatusText") or "").strip(),
            "currency": (order.get("currency") or "").strip(),
            "order_amount": num(order.get("orderAmount")),
            "pay_amount": num(order.get("payAmount")),
            "product_amount": num(order.get("productAmount")),
            "commission_fee": num(order.get("commissionFee")),
            "gmt_order": (order.get("gmtOrderStart") or "").strip(),
            "gmt_pay": (order.get("gmtPay") or "").strip(),
            "gmt_delivery": (order.get("gmtDelivery") or "").strip(),
            "gmt_last_delivery": (order.get("gmtLastDelivery") or "").strip(),
            "dest_country": (cons.get("country") or "").strip(),
            "dest_country_name": (cons.get("countryName") or "").strip(),
            "receiver_state": (cons.get("state") or "").strip(),
            # 收货城市: 妙手 consigneeInfo.city 有值就落库 (店小秘同步是补充来源)
            "receiver_city": (
                "" if str(cons.get("city") or "").strip().lower() in ("none", "null")
                else str(cons.get("city") or "").strip()[:60]),
            "tracking_no": (p.get("logisticsNo") or logi.get("logisticsNo") or "").strip(),
            "tracking_company": (logi.get("logisticsCompany") or "").strip(),
            "items_count": len(items),
            "items_json": json.dumps(items, ensure_ascii=False),
            "raw_json": json.dumps(p, ensure_ascii=False),
            "sync_time": _now_local(),
            "updated_at": _now_local(),
        }

    @staticmethod
    def _upsert_rows(rows: List[Dict[str, Any]]) -> tuple:
        """批量 UPSERT; 返回 (新增数, 更新数)"""
        rows = [r for r in rows if r.get("package_id")]
        if not rows:
            return 0, 0
        conn = get_db_connection()
        try:
            ids = [r["package_id"] for r in rows]
            marks = ",".join("?" * len(ids))
            exist = {x["package_id"] for x in conn.execute(
                f"SELECT package_id FROM miaoshou_orders WHERE package_id IN ({marks})", ids).fetchall()}
            inserted = len([i for i in ids if i not in exist])
            cols = list(rows[0].keys())
            placeholders = ",".join("?" * len(cols))
            # 人工改过运单号的记录 (tracking_no_manual=1): 同步时保留人工值;
            # 妙手返回空运单号/空承运商时也保留库中已有值, 避免冲掉已同步/已回填的运单号与轨迹
            updates = ",".join(
                ("tracking_no=CASE WHEN miaoshou_orders.tracking_no_manual=1 "
                 "OR IFNULL(excluded.tracking_no,'')='' "
                 "THEN miaoshou_orders.tracking_no ELSE excluded.tracking_no END"
                 if c == "tracking_no" else
                 "tracking_company=CASE WHEN IFNULL(excluded.tracking_company,'')='' "
                 "THEN miaoshou_orders.tracking_company ELSE excluded.tracking_company END"
                 if c == "tracking_company" else
                 "receiver_city=CASE WHEN IFNULL(excluded.receiver_city,'')='' "
                 "THEN IFNULL(miaoshou_orders.receiver_city,'') ELSE excluded.receiver_city END"
                 if c == "receiver_city" else f"{c}=excluded.{c}")
                for c in cols if c != "package_id")
            sql = (f"INSERT INTO miaoshou_orders ({','.join(cols)}) VALUES ({placeholders}) "
                   f"ON CONFLICT(package_id) DO UPDATE SET {updates}")
            conn.executemany(sql, [[r.get(c) for c in cols] for r in rows])
            conn.commit()
            return inserted, len(rows) - inserted
        finally:
            conn.close()

    @staticmethod
    def _ids_by_package_ids(package_ids: List[str]) -> List[int]:
        """按 package_id 批量取订单 id (分块查询, 去重保序)"""
        uniq = list(dict.fromkeys([str(p) for p in package_ids if p]))
        if not uniq:
            return []
        out: List[int] = []
        conn = get_db_connection()
        try:
            for i in range(0, len(uniq), 500):
                chunk = uniq[i:i + 500]
                marks = ",".join("?" * len(chunk))
                for row in conn.execute(
                        f"SELECT id FROM miaoshou_orders WHERE package_id IN ({marks})", chunk):
                    out.append(int(row["id"]))
        finally:
            conn.close()
        return out

    # ─────────────────── 运单轨迹 (与运单管理同源, 初道 gettrack) ───────────────────


    @staticmethod
    def _filter_open_order_ids(order_ids: List[int], include_final: bool = False) -> tuple:
        """过滤终态订单 id; 返回 (可刷新 ids, 跳过数量)

        include_final=False: 跳过「派送妥投 / 标记送达」(自动采集默认, 避免重复查询)
        include_final=True:  仅跳过「标记送达」, 「派送妥投」仍参与刷新 (手动自定义同步用)
        """
        uniq = [int(x) for x in dict.fromkeys(order_ids or [])]
        if not uniq:
            return [], 0
        conn = get_db_connection()
        try:
            status_map: Dict[int, str] = {}
            for i in range(0, len(uniq), 500):
                chunk = uniq[i:i + 500]
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT id, IFNULL(track_status_name, '') AS st "
                    f"FROM miaoshou_orders WHERE id IN ({marks})", chunk).fetchall()
                for r in rows:
                    status_map[int(r["id"])] = str(r["st"] or "")
        finally:
            conn.close()
        open_ids: List[int] = []
        skipped = 0
        for oid in uniq:
            st = status_map.get(oid, "")
            blocked = (st == MARK_DELIVERED_STATUS) if include_final else (st in FINAL_TRACK_STATUSES)
            if blocked:
                skipped += 1
            else:
                open_ids.append(oid)
        return open_ids, skipped

    @staticmethod
    def _save_latest_track_text(order_id: int, desc: str, track_time: str) -> str:
        """只更新「最新轨迹」两列 (列表展示用), 不动运单状态与人工标记"""
        now = _now_local()
        conn = get_db_connection()
        try:
            conn.execute(
                "UPDATE miaoshou_orders SET track_desc = ?, track_time = ?, "
                "track_refreshed_at = ?, updated_at = ? WHERE id = ?",
                (desc, track_time, now, now, int(order_id)))
            conn.commit()
        finally:
            conn.close()
        return now

    @staticmethod
    def _save_delivered_by_sagawa(order_id: int, desc: str, track_time: str) -> str:
        """佐川确认「配達完了」: 状态置为派送妥投, 并写人工送达标记

        写 manual=1 是为了让后续初岛同步不再把状态改回「运输中」;
        同时 _save_track_snapshot 有「不允许时间回退」保护, 旧的初岛轨迹也覆盖不了它。
        """
        now = _now_local()
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT order_sn FROM miaoshou_orders WHERE id = ?",
                               (int(order_id),)).fetchone()
            conn.execute(
                "UPDATE miaoshou_orders SET track_status_name = '派送妥投', track_status_manual = 1, "
                "track_desc = ?, track_time = ?, track_refreshed_at = ?, updated_at = ? WHERE id = ?",
                (desc or "配達完了", track_time or "", now, now, int(order_id)))
            # 同步履约包裹表, 避免两表轨迹时间不一致
            if row and row["order_sn"]:
                conn.execute(
                    "UPDATE fm_packages SET track_status_name = '派送妥投', track_desc = ?, "
                    "track_time = ?, updated_at = ? WHERE order_sn = ?",
                    (desc or "配達完了", track_time or "", now, row["order_sn"]))
            conn.commit()
        finally:
            conn.close()
        return now

    @staticmethod
    def _save_track_snapshot(order_id: int, summary: Dict[str, Any]) -> str:
        """回写轨迹快照

        规则:
        - 人工标记送达 (track_status_manual=1): 只有真实「派送妥投/签收」状态才允许覆盖运单状态,
          其它状态一律不更新状态列, 只刷新最新轨迹与时间
        - 轨迹有变化且未人工标记 → 状态与轨迹全部按真实物流覆盖
        - 来料时间比库里更旧 (如佐川已签收后初岛又回放旧轨迹) → 不回退, 只刷新时间
        """
        now = _now_local()
        new_status = summary.get("track_status_name", "") or ""
        new_desc = summary.get("last_track_desc", "") or ""
        new_time = summary.get("last_track_time", "") or ""
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT track_desc, track_time, track_status_manual, track_status_name "
                "FROM miaoshou_orders WHERE id = ?",
                (int(order_id),)).fetchone()
            if row and str(row["track_status_name"] or "") == MARK_DELIVERED_STATUS:
                return now          # 人工标记送达: 后续轨迹同步不再覆盖状态/轨迹
            stored_time = (row["track_time"] or "") if row else ""
            manual = bool(row) and int(row["track_status_manual"] or 0) == 1
            # 已是派送妥投但轨迹还没统一成「配達完了」(如初岛签收成功/人工輸送中):
            # 收到真实妥投轨迹时强制覆盖, 不受回退/人工标记保护限制
            fix_delivered = (bool(row)
                             and str(row["track_status_name"] or "") == "派送妥投"
                             and "配達完了" not in str(row["track_desc"] or "")
                             and bool(new_desc)
                             and ("配達完了" in new_desc
                                  or bool(_REAL_DELIVERED_RE.search(new_desc))
                                  or bool(_REAL_DELIVERED_RE.search(new_status))))
            # 已统一为「派送妥投 + 配達完了」: 初岛返回的「xxx営業所,签收成功」等旧文案不再覆盖
            keep_final = (bool(row)
                          and str(row["track_status_name"] or "") == "派送妥投"
                          and "配達完了" in str(row["track_desc"] or "")
                          and "配達完了" not in new_desc)
            regressed = bool(row) and bool(new_time) and _is_newer(stored_time, new_time)
            same = bool(row) and (row["track_desc"] or "") == new_desc \
                and (row["track_time"] or "") == new_time
            if fix_delivered:
                conn.execute(
                    "UPDATE miaoshou_orders SET track_status_name = ?, track_desc = ?, "
                    "track_time = ?, track_refreshed_at = ? WHERE id = ?",
                    ("派送妥投", new_desc or "配達完了",
                     new_time or (row["track_time"] or ""), now, int(order_id)))
            elif regressed or keep_final:
                conn.execute("UPDATE miaoshou_orders SET track_refreshed_at = ? WHERE id = ?",
                             (now, int(order_id)))
            elif manual and not _REAL_DELIVERED_RE.search(new_status):
                # 标记送达后: 非妥投状态不覆盖状态列; 查不到轨迹时也不能把已有轨迹清空
                if new_desc or new_time:
                    conn.execute(
                        "UPDATE miaoshou_orders SET track_desc = ?, track_time = ?, "
                        "track_refreshed_at = ? WHERE id = ?",
                        (new_desc or (row["track_desc"] or ""),
                         new_time or (row["track_time"] or ""), now, int(order_id)))
                else:
                    conn.execute(
                        "UPDATE miaoshou_orders SET track_refreshed_at = ? WHERE id = ?",
                        (now, int(order_id)))
            elif same and manual:
                conn.execute("UPDATE miaoshou_orders SET track_refreshed_at = ? WHERE id = ?",
                             (now, int(order_id)))
            else:
                conn.execute(
                    "UPDATE miaoshou_orders SET track_status_name = ?, track_desc = ?, "
                    "track_time = ?, track_refreshed_at = ? WHERE id = ?",
                    (new_status, new_desc, new_time, now, int(order_id)))
            # 轨迹已流转: 清除「未在线登记 / 在线缺信息」标记 (避免刷新后仍红字)
            try:
                online = bool(new_status) and new_status not in ("", "-", "未上网", "未收寄", "待揽收")
                if online or "作业中心" in new_desc:
                    conn.execute(
                        "UPDATE fm_orders SET online_registered = -1, online_unreg_ignored = 0, "
                        "online_registered_at = ? WHERE order_sn = "
                        "(SELECT order_sn FROM miaoshou_orders WHERE id = ?)",
                        (now, int(order_id)))
            except Exception:
                pass
            # 履约包裹同步: 列表读包裹轨迹, 否则手动/自动刷新后显示不一致
            try:
                conn.execute(
                    "UPDATE fm_packages SET "
                    " track_status_name = (SELECT track_status_name FROM miaoshou_orders WHERE id = ?),"
                    " track_desc = (SELECT track_desc FROM miaoshou_orders WHERE id = ?),"
                    " track_time = (SELECT track_time FROM miaoshou_orders WHERE id = ?),"
                    " updated_at = ?"
                    " WHERE order_sn = (SELECT order_sn FROM miaoshou_orders WHERE id = ?)",
                    (int(order_id), int(order_id), int(order_id), now, int(order_id)))
            except Exception:
                pass
            conn.commit()
        finally:
            conn.close()
        return now

    @staticmethod
    def mark_delivered(order_id: int, delivered_date: str = "") -> Dict[str, Any]:
        """人工标记已送达 (临时状态): 可登记送达日期 (默认今天)

        物流未回传时先标记; 后续轨迹同步仍会按真实物流覆盖状态与轨迹。
        送达日期写入 track_time (YYYY-MM-DD 00:00:00), 轨迹记为「标记送达」。
        """
        import re as _re
        from datetime import date as _date
        d = str(delivered_date or "").strip()[:10]
        if not d:
            d = _date.today().isoformat()
        if not _re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            raise ValueError("送达日期格式应为 YYYY-MM-DD")
        try:
            _date.fromisoformat(d)
        except Exception:
            raise ValueError("送达日期无效")
        when = f"{d} 00:00:00"
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT id, order_sn FROM miaoshou_orders WHERE id = ?", (int(order_id),)).fetchone()
            if not row:
                raise ValueError("订单不存在")
            conn.execute(
                "UPDATE miaoshou_orders SET track_status_name = ?, track_status_manual = 1, "
                "track_desc = ?, track_time = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (MARK_DELIVERED_STATUS, MARK_DELIVERED_STATUS, when, int(order_id)))
            if row["order_sn"]:
                # 履约包裹快照同步更新, 履约列表读包裹状态时也一致
                conn.execute(
                    "UPDATE fm_packages SET track_status_name = ?, track_desc = ?, track_time = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE order_sn = ?",
                    (MARK_DELIVERED_STATUS, MARK_DELIVERED_STATUS, when, row["order_sn"]))
                # 已人工确认送达: 清除未在线登记提醒
                conn.execute(
                    "UPDATE fm_orders SET online_registered = -1, online_unreg_ignored = 0, "
                    "online_registered_at = ? WHERE order_sn = ?",
                    (_now_local(), row["order_sn"]))
            conn.commit()
        finally:
            conn.close()
        return {"id": int(order_id), "track_status_name": MARK_DELIVERED_STATUS,
                "track_status_manual": 1, "delivered_date": d, "track_time": when}

    @staticmethod
    def _track_candidates(order_sn: str, tail_no: str) -> List[str]:
        """解析可查询的初道单号 (与运单管理页同源)

        妙手订单上的 tracking_no 是尾程承运商单号, 初道 gettrack 首选初道运单号
        (如 XM2GUJ7010011)。解析顺序:
        1) 运单库按平台订单号 (reference_no) 命中 → 初道运单号
        2) 运单库按尾程号/渠道单号/运单号命中 → 初道运单号
        3) 初道批量反查 (gettrackingnumberbatch)
        4) 兜底: 订单尾程号本身 (实测初道对尾程号同样命中)
        """
        tail = (tail_no or "").strip()
        sn = (order_sn or "").strip()
        cands: List[str] = []

        def push(value) -> None:
            v = str(value or "").strip()
            if v and v not in cands:
                cands.append(v)

        conn = get_db_connection()
        try:
            hits: List[Any] = []
            if sn:
                hits = conn.execute(
                    "SELECT tracking_number FROM forwarder_waybills WHERE reference_no = ? "
                    "ORDER BY datetime(updated_at) DESC LIMIT 5", (sn,)).fetchall()
            if tail:
                hits = hits + conn.execute(
                    "SELECT tracking_number FROM forwarder_waybills WHERE tracking_number = ? "
                    "OR server_hawbcode = ? OR channel_hawbcode = ? "
                    "ORDER BY datetime(updated_at) DESC LIMIT 5", (tail, tail, tail)).fetchall()
        except Exception:
            hits = []
        finally:
            conn.close()
        for row in hits:
            push(row["tracking_number"])

        ref = tail or sn
        if ref:
            try:
                info = (ChudaoService.get_tracking_numbers_batch([ref]) or {}).get(ref) or {}
            except Exception:
                info = {}
            push(info.get("shipping_method_no"))
            push(info.get("channel_hawbcode"))
        push(tail)
        return cands

    @staticmethod
    def _query_track(order_sn: str, tail_no: str) -> tuple:
        """按候选单号依次查询轨迹; 返回 (track, 命中单号, 最后一个异常)"""
        track, used, last_err = None, "", None
        for number in OrderService._track_candidates(order_sn, tail_no):
            try:
                track = ChudaoService.get_track(number)
            except Exception as exc:
                last_err = exc
                continue
            if track:
                used = number
                break
        return track, used, last_err

    @staticmethod
    def _track_for_order(order_sn: str, tail_no: str, manual: bool = False) -> tuple:
        """取订单轨迹: 人工修改过运单号时直接按该号查询, 否则走运单库反查"""
        if manual and (tail_no or "").strip():
            try:
                return ChudaoService.get_track(tail_no), tail_no, None
            except Exception as exc:
                return None, "", exc
        return OrderService._query_track(order_sn, tail_no)

    @staticmethod
    def update_supplement(order_id: int, purchase_date: str = "",
                          domestic_package_count: int = 0,
                          domestic_tracking_no: str = "",
                          purchase_price: Optional[str] = None,
                          purchase_link: Optional[str] = None) -> Dict[str, Any]:
        """补录信息: 采购日期 / 国内包裹数量 / 国内单号 / 采购价 (人工录入, 同步不覆盖)

        purchase_price: None=不修改; ""=清空; 数字字符串=保存
        """
        date_str = (purchase_date or "").strip()[:10]
        if not date_str:
            raise ValueError("请填写采购日期")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
            raise ValueError("采购日期格式应为 YYYY-MM-DD")
        try:
            count = int(domestic_package_count or 0)
        except (TypeError, ValueError):
            raise ValueError("国内包裹数量必须是数字")
        if count <= 0:
            raise ValueError("请填写国内包裹数量 (大于 0)")
        if count > 9999:
            raise ValueError("国内包裹数量需在 1 ~ 9999 之间")
        tracking = re.sub(r"[\s]+", "", str(domestic_tracking_no or ""))
        if not tracking:
            raise ValueError("请填写国内单号")
        if len(tracking) > 200:
            raise ValueError("国内单号过长")
        # 「待补录」允许保存: 人工标记补录完成但暂无单号, 文档回补时会自动覆盖
        if tracking != "待补录" and not re.fullmatch(r"[A-Za-z0-9,\-_/;]+", tracking):
            raise ValueError("国内单号仅支持字母、数字及 , - _ / ;")

        link_val = None
        if purchase_link is not None:
            raw = str(purchase_link or "").strip()
            if raw:
                m = re.search(r"https?://[^\s，,。;；、<>\"']+", raw, re.I)
                link_val = m.group(0) if m else raw
                if len(link_val) > 2000:
                    raise ValueError("采购链接过长（最多 2000 字符）")
                if not re.match(r"^https?://", link_val, re.I):
                    raise ValueError("采购链接需以 http:// 或 https:// 开头")
            else:
                link_val = ""
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT id FROM miaoshou_orders WHERE id = ?",
                               (int(order_id),)).fetchone()
            if not row:
                raise ValueError("订单不存在")
            if price_val_none := (purchase_price is None):
                conn.execute(
                    "UPDATE miaoshou_orders SET purchase_date = ?, domestic_package_count = ?, "
                    "domestic_tracking_no = ?, purchase_link = COALESCE(?, purchase_link), "
                    "updated_at = ? WHERE id = ?",
                    (date_str, count, tracking, link_val, _now_local(), int(order_id)))
                cur = conn.execute(
                    "SELECT IFNULL(purchase_price,'') p, IFNULL(purchase_link,'') l "
                    "FROM miaoshou_orders WHERE id = ?", (int(order_id),)).fetchone()
                price_val, link_final = cur["p"], cur["l"]
            else:
                price_val = _norm_purchase_price(purchase_price)
                conn.execute(
                    "UPDATE miaoshou_orders SET purchase_date = ?, domestic_package_count = ?, "
                    "domestic_tracking_no = ?, purchase_price = ?, "
                    "purchase_link = COALESCE(?, purchase_link), updated_at = ? WHERE id = ?",
                    (date_str, count, tracking, price_val, link_val, _now_local(), int(order_id)))
                link_final = link_val if link_val is not None else conn.execute(
                    "SELECT IFNULL(purchase_link,'') l FROM miaoshou_orders WHERE id = ?",
                    (int(order_id),)).fetchone()["l"]
            conn.commit()
        finally:
            conn.close()
        return {"id": int(order_id), "purchase_date": date_str,
                "domestic_package_count": count, "domestic_tracking_no": tracking,
                "purchase_price": price_val, "purchase_link": link_final}

    @staticmethod
    def update_purchase_price(order_id: int, purchase_price: str = "") -> Dict[str, Any]:
        """列表内联编辑采购价 (可清空); 与补录弹窗共用同一字段"""
        price = _norm_purchase_price(purchase_price)
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT id FROM miaoshou_orders WHERE id = ?",
                               (int(order_id),)).fetchone()
            if not row:
                raise ValueError("订单不存在")
            conn.execute(
                "UPDATE miaoshou_orders SET purchase_price = ?, updated_at = ? WHERE id = ?",
                (price, _now_local(), int(order_id)))
            conn.commit()
        finally:
            conn.close()
        return {"id": int(order_id), "purchase_price": price}

    @staticmethod
    def update_tracking_no(order_id: int, tracking_no: str,
                           tracking_company: str = "") -> Dict[str, Any]:
        """人工修改运单号

        - 旧单号写入 prev_tracking_no (仅保留上一次, 多次修改会被覆盖)
        - 单号变更后旧的轨迹快照作废, 立即按新单号重查一次并回写
        """
        new_no = re.sub(r"\s+", "", str(tracking_no or ""))
        if not new_no:
            raise ValueError("运单号不能为空")
        if len(new_no) > 64 or not re.fullmatch(r"[A-Za-z0-9\-_/]+", new_no):
            raise ValueError("运单号格式不正确 (仅支持字母、数字及 - _ /)")

        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT id, tracking_no, tracking_company FROM miaoshou_orders WHERE id = ?",
                (int(order_id),)).fetchone()
            if not row:
                raise ValueError("订单不存在")
            old_no = (row["tracking_no"] or "").strip()
            old_company = (row["tracking_company"] or "").strip()
            company = (tracking_company or "").strip() or old_company
            if old_no == new_no and company == old_company:
                raise ValueError("运单号未发生变化")
            conn.execute(
                "UPDATE miaoshou_orders SET prev_tracking_no = ?, tracking_no = ?, tracking_company = ?, "
                "tracking_no_manual = 1, "
                "track_status_name = '', track_desc = '', track_time = '', track_refreshed_at = '', "
                "updated_at = ? WHERE id = ?",
                (old_no, new_no, company, _now_local(), int(order_id)))
            conn.commit()
        finally:
            conn.close()

        # 按新单号立刻查一次轨迹 (查询失败不影响单号修改本身)
        found = False
        summary: Dict[str, Any] = {}
        refreshed_at = ""
        try:
            track = ChudaoService.get_track(new_no)
            if track:
                summary = WaybillService._track_summary(track)
                refreshed_at = OrderService._save_track_snapshot(order_id, summary)
                found = True
        except Exception:
            found = False

        return {
            "id": int(order_id), "tracking_no": new_no,
            "prev_tracking_no": old_no, "tracking_company": company,
            "found": found,
            "track_status_name": summary.get("track_status_name", ""),
            "track_desc": summary.get("last_track_desc", ""),
            "track_time": summary.get("last_track_time", ""),
            "track_refreshed_at": refreshed_at,
        }

    @staticmethod
    def refresh_track(order_id: int, include_final: bool = False) -> Dict[str, Any]:
        """刷新单个订单的运单轨迹 (失败抛 ValueError, 供路由转 400)

        include_final=True 时「派送妥投」也刷新最新轨迹 (手动自定义同步用);
        「标记送达」始终跳过。
        """
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT id, order_sn, tracking_no, tracking_no_manual, tracking_company, "
                "track_status_name, track_desc, track_time, track_refreshed_at "
                "FROM miaoshou_orders WHERE id = ?",
                (int(order_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            raise ValueError("订单不存在")
        st_name = str(row["track_status_name"] or "")
        skip_final = (st_name == MARK_DELIVERED_STATUS
                      or (st_name == "派送妥投" and not include_final))
        if skip_final or (st_name in FINAL_TRACK_STATUSES and not include_final):
            # 已终态(派送妥投/标记送达): 自动刷新时跳过, 状态与轨迹保持不变
            return {"id": int(order_id), "tracking_no": row["tracking_no"] or "",
                    "chudao_no": "", "track_status_name": row["track_status_name"],
                    "track_desc": row["track_desc"] or "",
                    "track_time": row["track_time"] or "",
                    "track_refreshed_at": row["track_refreshed_at"] or "",
                    "found": False, "skipped": st_name}
        number = (row["tracking_no"] or "").strip()
        if not number and not (row["order_sn"] or "").strip():
            raise ValueError("该订单没有运单号，无法查询轨迹")
        track, used, last_err = OrderService._track_for_order(
            row["order_sn"], number, int(row["tracking_no_manual"] or 0) == 1)
        if track is None and last_err is not None:
            raise ValueError(f"轨迹查询失败: {last_err}")
        if track is None:
            # 接口未返回轨迹(查无数据/业务未命中): 保留库中已有状态与轨迹快照, 仅更新刷新时间;
            # 避免自动采集批量刷新轨迹时把历史轨迹信息和运单状态清空。
            now = _now_local()
            conn = get_db_connection()
            try:
                conn.execute(
                    "UPDATE miaoshou_orders SET track_refreshed_at = ? WHERE id = ?",
                    (now, int(order_id)))
                conn.commit()
            finally:
                conn.close()
            summary = {}
        else:
            summary = WaybillService._track_summary(track)
            now = OrderService._save_track_snapshot(order_id, summary)
        # 返回库里最终值: 佐川已签收(派送妥投)时, 初岛旧轨迹不会把状态改回去
        conn = get_db_connection()
        try:
            cur = conn.execute(
                "SELECT track_status_name, track_desc, track_time FROM miaoshou_orders WHERE id = ?",
                (int(order_id),)).fetchone()
        finally:
            conn.close()
        if cur:
            summary = {"track_status_name": cur["track_status_name"] or "",
                       "last_track_desc": cur["track_desc"] or "",
                       "last_track_time": cur["track_time"] or ""}
        return {
            "id": int(order_id), "tracking_no": number, "chudao_no": used,
            "track_status_name": summary.get("track_status_name", ""),
            "track_desc": summary.get("last_track_desc", ""),
            "track_time": summary.get("last_track_time", ""),
            "track_refreshed_at": now, "found": bool(track),
        }

    @staticmethod
    def suggest_sync_days() -> Dict[str, Any]:
        """按最早「未配达」订单估算需要同步的时间范围 (默认选择仍是近 1 天, 仅给提示)

        口径与订单列表默认一致: 排除已取消/关闭/已退还/已退款 (否则已退还的旧单会拉大估算)
        """
        from datetime import date
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT order_sn, gmt_order FROM miaoshou_orders "
                "WHERE IFNULL(track_status_name, '') NOT IN ('派送妥投', '标记送达') "
                "  AND IFNULL(order_status, '') NOT IN ('cancelled', 'closed', 'returned', 'refunded') "
                "  AND IFNULL(gmt_order, '') <> '' "
                "ORDER BY gmt_order ASC, id ASC LIMIT 1").fetchone()
            cnt = conn.execute(
                "SELECT COUNT(1) c FROM miaoshou_orders "
                "WHERE IFNULL(track_status_name, '') NOT IN ('派送妥投', '标记送达') "
                "  AND IFNULL(order_status, '') NOT IN ('cancelled', 'closed', 'returned', 'refunded')").fetchone()["c"]
        finally:
            conn.close()
        if not row:
            return {"earliest_order_sn": "", "earliest_date": "", "undelivered_count": 0,
                    "suggested_days": 1, "suggested_option": 1,
                    "options_hint": "最近 1 天", "message": "当前没有未配达的订单"}
        earliest = str(row["gmt_order"])[:10]
        try:
            d0 = date.fromisoformat(earliest)
            delta = (date.today() - d0).days
        except Exception:
            delta = 0
        # 按实际情况给出精确天数 (+1 覆盖下单当天, 保证能同步到最早那单), 不再套固定档位
        days = max(1, min(3650, delta + 1))
        label = f"最近 {days} 天"
        msg = (f"最早未配达订单 {row['order_sn']}（{earliest} 下单），"
               f"共 {cnt} 单未配达 → 建议选「{label}」")
        return {"earliest_order_sn": row["order_sn"], "earliest_date": earliest,
                "undelivered_count": int(cnt), "suggested_days": days,
                "suggested_option": days,
                "options_hint": label, "message": msg}

    @staticmethod
    def _fallback_track_ids(days: int = 30, limit: int = 300) -> List[int]:
        """兜底: 近 N 天未签收的订单 id (妙手同步返回 0 条时仍能刷轨迹)"""
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT id FROM miaoshou_orders "
                "WHERE IFNULL(track_status_name, '') NOT LIKE '%签收%' "
                "  AND IFNULL(track_status_name, '') NOT IN ('派送妥投', '标记送达') "
                "  AND IFNULL(gmt_order, '') >= date('now', ?) "
                "ORDER BY id DESC LIMIT ?",
                (f"-{max(1, int(days))} days", max(1, int(limit)))).fetchall()
            return [int(r["id"]) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()

    @staticmethod
    def refresh_tracks(order_ids: List[int], on_progress=None,
                       include_final: bool = False) -> Dict[str, Any]:
        """批量刷新运单轨迹 (逐单查询, 单个失败不影响其余)

        order_ids 为空时自动兜底: 近 30 天未签收订单
        include_final=True: 「派送妥投」也刷新 (手动自定义同步)；默认跳过全部终态
        on_progress: 可选回调, 逐单回传进度 (供同步任务详细日志滚动展示)
        """
        def emit(msg: str) -> None:
            if on_progress:
                try:
                    on_progress(msg)
                except Exception:               # noqa: BLE001
                    pass

        skipped_final = 0
        if not order_ids and not include_final:
            order_ids = OrderService._fallback_track_ids()
            emit(f"未指定订单，兜底刷新近 30 天未签收订单 {len(order_ids)} 单")
        open_ids, skipped_final = OrderService._filter_open_order_ids(
            order_ids, include_final=include_final)
        if skipped_final:
            emit(f"跳过已终态订单 {skipped_final} 单，仅刷新剩余 {len(open_ids)} 单")
        order_ids = open_ids
        refreshed: List[Dict[str, Any]] = []
        failed: List[Dict[str, str]] = []
        total = len(order_ids or [])
        for idx, oid in enumerate(order_ids or [], 1):
            try:
                item = OrderService.refresh_track(int(oid), include_final=include_final)
                refreshed.append(item)
                st = str(item.get("track_status_name") or "无状态")
                desc = str(item.get("track_desc") or "").replace("\n", " ")[:44]
                no = str(item.get("tracking_no") or oid)
                emit(f"轨迹 [{idx}/{total}] {no}: {st}" + (f" · {desc}" if desc else ""))
            except Exception as exc:
                failed.append({"id": str(oid), "reason": str(exc)})
                emit(f"轨迹 [{idx}/{total}] {oid} 失败：{str(exc)[:140]}")
            time.sleep(0.2)  # 轻微限速, 避免初道接口频控
        return {"refreshed": refreshed, "failed": failed, "total": total,
                "skipped_final": skipped_final}

    @staticmethod
    def _waybill_channel_no(tail_no: str, order_sn: str = "") -> str:
        """从运单库取跨境运单号 (channel_hawbcode): 按尾程号/初岛号/渠道号或参考号命中, 无则空串"""
        tail = (tail_no or "").strip()
        sn = (order_sn or "").strip()
        if not tail and not sn:
            return ""
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT channel_hawbcode FROM forwarder_waybills WHERE "
                "IFNULL(channel_hawbcode, '') != '' AND ("
                "  (? != '' AND (tracking_number = ? OR server_hawbcode = ? OR channel_hawbcode = ?))"
                "  OR (? != '' AND reference_no = ?)) "
                "ORDER BY datetime(updated_at) DESC, id DESC LIMIT 1",
                (tail, tail, tail, tail, sn, sn)).fetchone()
        except Exception:
            row = None
        finally:
            conn.close()
        return (row["channel_hawbcode"] or "").strip() if row else ""

    # ─────────────────── 佐川官网轨迹 (补全/回写) ───────────────────

    @staticmethod
    def _apply_sagawa_merge(order_id: int, number: str, company: str, dest_country: str,
                            summary: Dict[str, Any],
                            details: List[Dict[str, Any]],
                            sg: Optional[Dict[str, Any]] = None) -> tuple:
        """把佐川官网轨迹并入订单并回写状态/最新轨迹

        返回 (details, sagawa_info, saved_at); saved_at 非空表示有落库, 供调用方刷新时间。
        - 单号像佐川就查 (已派送妥投/手标记送达也查, 否则详情页看不到佐川段)
        - 佐川「配達完了」→ 运单状态置「派送妥投」
        - 否则佐川最新一条比库里新 → 只更新最新轨迹列
        """
        info: Dict[str, Any] = {"found": False, "status": "", "status_zh": "",
                                "message": "", "error": ""}
        if not looks_like_sagawa(number, company, dest_country):
            return details, info, ""
        if sg is None:
            try:
                sg = sagawa_track(number)
            except Exception as exc:      # 佐川查询失败不影响初岛轨迹展示
                sg = {"found": False, "error": f"{exc.__class__.__name__}: {exc}"}
        info = {"found": bool(sg.get("found")), "status": sg.get("status", ""),
                "status_zh": sg.get("status_zh", ""),
                "message": sg.get("message", "") or sg.get("error", ""),
                "error": sg.get("error", "")}
        if sg.get("details"):
            details = _merge_details(details, sg["details"])
        latest = details[0] if details else None
        desc = str((latest or {}).get("track_description") or "").strip()
        when = str((latest or {}).get("track_occur_date") or "")[:19]
        if sg.get("status") == "配達完了":
            summary["track_status_name"] = "派送妥投"
            if desc:
                summary["last_track_desc"] = desc
                summary["last_track_time"] = when
            saved = OrderService._save_delivered_by_sagawa(order_id, desc or "配達完了", when)
            return details, info, saved
        if desc and _is_newer(when, summary.get("last_track_time")):
            summary["last_track_desc"] = desc
            summary["last_track_time"] = when
            saved = OrderService._save_latest_track_text(order_id, desc, when)
            return details, info, saved
        return details, info, ""

    @staticmethod
    def _sagawa_candidates(order_ids: List[int], limit: int = 200):
        """筛选需要查佐川的单 (跳过已终态/非佐川单号) → (candidates, stats)"""
        stats: Dict[str, Any] = {"checked": 0, "queried": 0, "delivered": 0,
                                 "updated": 0, "missing": 0, "failed": 0, "skipped": 0}
        ids = [int(i) for i in (order_ids or [])][:max(1, int(limit or 200))]
        if not ids:
            return [], stats
        rows: List[Dict[str, Any]] = []
        conn = get_db_connection()
        try:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                rows += [dict(r) for r in conn.execute(
                    f"SELECT id, tracking_no, tracking_company, dest_country, track_status_name, "
                    f"track_desc, track_time FROM miaoshou_orders WHERE id IN ({marks})", chunk)]
        finally:
            conn.close()
        candidates = []
        for r in rows:
            no = str(r["tracking_no"] or "").strip()
            st_name = str(r["track_status_name"] or "")
            st_desc = str(r.get("track_desc") or "")
            already_final = bool(_REAL_DELIVERED_RE.search(st_name)) and "配達完了" in st_desc
            if (not no
                    or st_name in FINAL_TRACK_STATUSES
                    or already_final
                    or not looks_like_sagawa(no, r["tracking_company"] or "",
                                             r["dest_country"] or "")):
                stats["skipped"] += 1
                continue
            candidates.append(r)
        stats["checked"] = len(candidates)
        return candidates, stats

    @staticmethod
    def start_sagawa_prefetch(order_ids: List[int], limit: int = 200,
                              on_progress=None) -> Dict[str, Any]:
        """启动佐川官网批量查询 (后台线程), 立即返回句柄 → 可与初岛轨迹刷新并行

        只做网络查询, 不写库; 写库统一在 finish_sagawa_prefetch 里串行完成。
        """
        candidates, stats = OrderService._sagawa_candidates(order_ids, limit)
        plan: Dict[str, Any] = {"candidates": candidates, "stats": stats,
                                "future": None, "pool": None, "limit": limit}
        if not candidates:
            return plan
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sagawa-prefetch")
        fut = pool.submit(sagawa_track_many,
                          [str(r["tracking_no"]).strip() for r in candidates],
                          on_progress=on_progress)
        plan["pool"] = pool
        plan["future"] = fut
        return plan

    @staticmethod
    def finish_sagawa_prefetch(plan: Optional[Dict[str, Any]],
                               on_progress=None) -> Dict[str, Any]:
        """等待后台佐川结果并按最新库状态回写 (派送妥投 / 更新最新轨迹)"""
        if not plan:
            return {"checked": 0, "queried": 0, "delivered": 0,
                    "updated": 0, "missing": 0, "failed": 0, "skipped": 0}
        stats = plan.get("stats") or {"checked": 0, "queried": 0, "delivered": 0,
                                      "updated": 0, "missing": 0, "failed": 0, "skipped": 0}
        fut, pool = plan.get("future"), plan.get("pool")
        if not fut:
            return stats
        try:
            results = fut.result()
        except Exception as exc:        # noqa: BLE001
            stats["failed"] += len(plan.get("candidates") or [])
            results = {}
            if on_progress:
                try:
                    on_progress(None, {"error": f"佐川批量查询失败: {type(exc).__name__}: {exc}"})
                except Exception:      # noqa: BLE001
                    pass
        finally:
            try:
                pool.shutdown(wait=False)
            except Exception:          # noqa: BLE001
                pass
        # 重新读当前库行: 初岛刷新可能刚写入新状态, 需要以最新值为准避免旧结果覆盖新轨迹
        cand_ids = [int(r["id"]) for r in (plan.get("candidates") or [])]
        if not cand_ids:
            return stats
        fresh: Dict[int, Any] = {}
        conn = get_db_connection()
        try:
            for i in range(0, len(cand_ids), 400):
                chunk = cand_ids[i:i + 400]
                marks = ",".join("?" * len(chunk))
                for r in conn.execute(
                        f"SELECT id, tracking_no, tracking_company, dest_country, track_status_name, "
                        f"track_desc, track_time FROM miaoshou_orders WHERE id IN ({marks})", chunk):
                    fresh[int(r["id"])] = r
        finally:
            conn.close()
        for cid in cand_ids:
            r = fresh.get(cid)
            if not r:
                continue
            no = str(r["tracking_no"] or "").strip()
            sg = results.get(no) or {}
            if sg.get("error"):
                stats["failed"] += 1
                continue
            if not sg.get("found"):
                stats["missing"] += 1
                continue
            # 二次过滤: 初岛刚确认终态(派送妥投 + 配達完了)则不再被佐川结果覆盖
            st_name = str(r["track_status_name"] or "")
            st_desc = str(r["track_desc"] or "")
            if st_name in FINAL_TRACK_STATUSES or (
                    bool(_REAL_DELIVERED_RE.search(st_name)) and "配達完了" in st_desc):
                stats["skipped"] += 1
                continue
            stats["queried"] += 1
            latest = (sg.get("details") or [{}])[0]
            desc = str(latest.get("track_description") or "").strip()
            when = str(latest.get("track_occur_date") or "")[:19]
            if sg.get("status") == "配達完了":
                OrderService._save_delivered_by_sagawa(cid, desc or "配達完了", when)
                stats["delivered"] += 1
            elif desc and _is_newer(when, r["track_time"]):
                OrderService._save_latest_track_text(cid, desc, when)
                stats["updated"] += 1
        return stats

    @staticmethod
    def apply_sagawa_tracks(order_ids: List[int], limit: int = 200,
                            on_progress=None) -> Dict[str, Any]:
        """批量: 未签收的佐川订单拉官网轨迹并回写 (串行版, 保留兼容)"""
        plan = OrderService.start_sagawa_prefetch(order_ids, limit=limit,
                                                  on_progress=on_progress)
        return OrderService.finish_sagawa_prefetch(plan, on_progress=on_progress)

    @staticmethod
    def get_track_detail(order_id: int) -> Dict[str, Any]:
        """轨迹详情: 实时查询并回写快照; 接口无数据时回退库中快照"""
        conn = get_db_connection()
        try:
            row = conn.execute(
                "SELECT id, order_sn, tracking_no, tracking_no_manual, tracking_company, "
                "dest_country, track_status_manual, track_status_name, track_desc, "
                "track_time, track_refreshed_at, IFNULL(receiver_city, '') AS receiver_city "
                "FROM miaoshou_orders WHERE id = ?",
                (int(order_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            raise ValueError("订单不存在")
        if str(row["track_status_name"] or "") == MARK_DELIVERED_STATUS:
            # 人工标记送达: 不碰外部接口, 直接返回库内已登记内容
            try:
                ch = OrderService._waybill_channel_no(
                    (row["tracking_no"] or "").strip(), row["order_sn"] or "")
            except Exception:
                ch = ""
            return {
                "id": int(order_id),
                "tracking_no": (row["tracking_no"] or "").strip(),
                "chudao_no": "",
                "channel_hawbcode": ch,
                "tracking_company": row["tracking_company"] or "",
                "track_status_name": row["track_status_name"] or "",
                "last_track_desc": row["track_desc"] or "",
                "last_track_time": row["track_time"] or "",
                "track_refreshed_at": row["track_refreshed_at"] or "",
                "receiver_city": row["receiver_city"] or "",
                "details": [],
                "sagawa": None,
            }
        number = (row["tracking_no"] or "").strip()
        if not number and not (row["order_sn"] or "").strip():
            raise ValueError("该订单没有运单号，无法查询轨迹")
        # 初岛与佐川官网并行查询: 佐川放后台线程先发起 (只发请求, 合并/写库仍在本线程串行)
        sg_pre: Optional[Dict[str, Any]] = None
        sg_pool = None
        sg_fut = None
        if number and looks_like_sagawa(number, row["tracking_company"] or "",
                                        row["dest_country"] or ""):
            sg_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sagawa-track")
            sg_fut = sg_pool.submit(sagawa_track, number)
        track, used, last_err = OrderService._track_for_order(
            row["order_sn"], number, int(row["tracking_no_manual"] or 0) == 1)
        channel_no = ""
        if track:
            summary = WaybillService._track_summary(track)
            channel_no = (summary.get("channel_hawbcode") or "").strip()
            refreshed_at = OrderService._save_track_snapshot(order_id, summary)
            # 返回库中最终值: 人工标记且轨迹无变化时, 状态会保留为「标记送达」
            conn = get_db_connection()
            try:
                cur = conn.execute(
                    "SELECT track_status_name, track_desc, track_time FROM miaoshou_orders WHERE id = ?",
                    (int(order_id),)).fetchone()
            finally:
                conn.close()
            if cur:
                summary = dict(summary)
                summary["track_status_name"] = (cur["track_status_name"]
                                                or summary.get("track_status_name", ""))
                summary["last_track_desc"] = (cur["track_desc"]
                                              or summary.get("last_track_desc", ""))
                summary["last_track_time"] = (cur["track_time"]
                                              or summary.get("last_track_time", ""))
        elif last_err:
            # 接口调用失败 (网络/单号解析失败): 不改库, 让前端明确提示失败原因
            raise ValueError(f"轨迹查询失败: {last_err}")
        else:
            # 实时接口未返回轨迹: 保留库中已有轨迹/状态快照, 不把历史信息清空
            summary = {"track_status_name": row["track_status_name"] or "",
                       "last_track_desc": row["track_desc"] or "",
                       "last_track_time": row["track_time"] or ""}
            refreshed_at = row["track_refreshed_at"] or ""
        # 跨境运单号: 优先用轨迹返回, 缺失时从运单库补齐 (无则不展示)
        if not channel_no:
            channel_no = OrderService._waybill_channel_no(number, row["order_sn"])
        # ── 佐川补轨迹: 真实未送达的订单 (含人工「标记送达」) 都拉官网轨迹并与初岛拼接 ──
        if sg_fut is not None:
            try:
                sg_pre = sg_fut.result()
            except Exception as exc:        # noqa: BLE001
                sg_pre = {"found": False, "error": f"{type(exc).__name__}: {exc}"}
            finally:
                try: sg_pool.shutdown(wait=False)
                except Exception: pass
        details = list((track or {}).get("details") or [])
        details, sagawa_info, sagawa_saved_at = OrderService._apply_sagawa_merge(
            order_id, number, row["tracking_company"] or "", row["dest_country"] or "",
            summary, details, sg=sg_pre)
        if sagawa_saved_at:
            refreshed_at = sagawa_saved_at
        return {
            "id": int(order_id),
            "tracking_no": number,
            "chudao_no": used,
            "channel_hawbcode": channel_no,
            "tracking_company": row["tracking_company"] or "",
            "track_status_name": summary.get("track_status_name", ""),
            "last_track_desc": summary.get("last_track_desc", ""),
            "last_track_time": summary.get("last_track_time", ""),
            "track_refreshed_at": refreshed_at,
            "receiver_city": row["receiver_city"] or "",
            "details": details,
            "sagawa": sagawa_info,
        }

    # ─────────────────── 商品标识识别 (WorkBuddy 大模型) ───────────────────

    @staticmethod
    def _title_of(items_json: str, raw_json: str = "") -> str:
        """取该包裹的商品标题 (首个非空 item title; 兜底妙手原始报文字段)"""
        titles: List[str] = []
        try:
            for it in json.loads(items_json or "[]") or []:
                t = str(it.get("title") or "").strip()
                if t:
                    titles.append(t)
        except (ValueError, TypeError):
            pass
        if titles:
            return titles[0][:500]
        try:
            raw = json.loads(raw_json or "{}") or {}
            order = raw.get("orderInfo") or {}
            return str(order.get("itemTitle") or raw.get("packageName") or "").strip()[:500]
        except (ValueError, TypeError):
            return ""

    @staticmethod
    def tag_missing_product_labels(limit: int = LABEL_LIMIT_PER_SYNC) -> Dict[str, Any]:
        """为尚无商品标识的订单批量调用 WorkBuddy 识别"这是什么商品"并落库

        - 只处理 product_label 为空且尝试次数 < LABEL_MAX_ATTEMPTS 的订单
        - 同一标题只识别一次 (去重), 单批失败仅跳过该批
        返回 {"tagged": 成功单数, "failed": 失败单数, "titles": 参与识别的标题数}
        """
        stats = {"tagged": 0, "failed": 0, "titles": 0}
        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT id, product_label, product_label_short, items_json, raw_json FROM miaoshou_orders "
                "WHERE (IFNULL(product_label,'') = '' OR IFNULL(product_label_short,'') = '') "
                "AND IFNULL(label_attempts,0) < ? "
                "ORDER BY datetime(IFNULL(gmt_order,'')) DESC, id DESC LIMIT ?",
                (LABEL_MAX_ATTEMPTS, max(1, int(limit)))).fetchall()
            if not rows:
                return stats

            title_to_ids: Dict[str, List[int]] = {}
            no_title_ids: List[int] = []
            for r in rows:
                title = OrderService._title_of(r["items_json"], r["raw_json"])
                if title:
                    title_to_ids.setdefault(title, []).append(r["id"])
                else:
                    no_title_ids.append(r["id"])

            # 无标题的包裹无法识别, 直接计一次尝试避免反复扫描
            if no_title_ids:
                marks = ",".join("?" * len(no_title_ids))
                conn.execute(
                    f"UPDATE miaoshou_orders SET label_attempts = IFNULL(label_attempts,0) + 1 "
                    f"WHERE id IN ({marks})", no_title_ids)
                conn.commit()

            if not title_to_ids:
                return stats

            stats["titles"] = len(title_to_ids)
            mapping = identify_products(list(title_to_ids.keys()))
            now = _now_local()
            for title, ids in title_to_ids.items():
                item = mapping.get(title) or {}
                label = item.get("product") or ""
                short = item.get("short") or (label[:5] if label else "")
                marks = ",".join("?" * len(ids))
                if label:
                    conn.execute(
                        f"UPDATE miaoshou_orders SET product_label = ?, product_label_short = ?, "
                        f"label_attempts = IFNULL(label_attempts,0) + 1, updated_at = ? "
                        f"WHERE id IN ({marks})", [label, short, now, *ids])
                    stats["tagged"] += len(ids)
                else:
                    conn.execute(
                        f"UPDATE miaoshou_orders SET label_attempts = IFNULL(label_attempts,0) + 1 "
                        f"WHERE id IN ({marks})", ids)
                    stats["failed"] += len(ids)
            conn.commit()
        finally:
            conn.close()
        return stats

    @staticmethod
    def sync_orders(statuses: Optional[List[str]] = None, days: int = 0,
                    max_packages: int = 20000,
                    on_progress=None,
                    budget_s: int = 60,
                    max_retries: int = 1,
                    latest_only: bool = False) -> Dict[str, Any]:
        """从妙手分状态翻页拉取订单包裹并入库

        - statuses: 状态列表, 默认全部 8 种
        - days: >0 时按妙手创建时间取最近 N 天 (gmtCreateFrom)
        - latest_only: True 时每个状态只拉最新 1 页（最新 200 单），不翻历史页
        - on_progress: 可选回调 (msg) 用于同步过程日志
        返回 {fetched, inserted, updated, pages, by_status, failed, ids, total_ids, skipped_final}
        """
        statuses = statuses or DEFAULT_STATUSES
        gmt_from = ""
        if days and days > 0:
            gmt_from = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d 00:00:00")

        fetched = inserted = updated = pages = 0
        by_status: Dict[str, int] = {}
        failed: List[Dict[str, str]] = []
        deadline = (time.time() + budget_s) if budget_s and budget_s > 0 else None
        # DNS 卡住时 getaddrinfo 要 30s 才失败；先花最多 5s 探测，不通就直接报错，避免整次同步拖十几分钟
        ok, detail = MiaoshouService.check_reachable(timeout=5)
        if not ok:
            raise MiaoshouApiError(f"妙手接口不可达（{detail}），请检查本机 DNS / 网络后重试")
        first_call = True
        synced_pkg_ids: List[str] = []   # 本次同步涉及的包裹 (供批量更新轨迹用)

        max_pages = 1 if latest_only else MAX_PAGES_PER_STATUS

        def _fetch_page(body: Dict[str, Any], label: str, page_no: int):
            """请求一页妙手列表; 无数据返回 None; 其它错误记录 failed 并返回 None"""
            nonlocal first_call
            if not first_call:
                time.sleep(CALL_INTERVAL)  # 妙手限频
            first_call = False
            print(f"[OrderSync] 拉取 {label} 第{page_no}页 ...", flush=True)
            if on_progress:
                try:
                    on_progress(f"拉取 {label} 第 {page_no} 页…")
                except Exception:               # noqa: BLE001
                    pass
            try:
                resp = MiaoshouService.call(
                    "/open/v1/order/package/fetch/search_package_list", body,
                    max_retries=max_retries)
            except MiaoshouApiError as exc:
                msg = str(exc)
                if "没有符合条件" in msg:
                    return None
                failed.append({"status": label, "page": str(page_no), "reason": msg})
                if on_progress:
                    try:
                        on_progress(f"{label} 第 {page_no} 页失败：{msg[:140]}")
                    except Exception:           # noqa: BLE001
                        pass
                return None
            return resp.get("data") or {}

        if len(statuses) > 1:
            # 多状态合并为一次查询: 不传 appPackageStatus 返回全部状态, 本地按所选状态过滤
            # 避免 8 个状态串行 8 次请求 + 1.1s 限频等待
            status_set = set(statuses)
            page = 1
            while page <= max_pages and fetched < max_packages:
                if deadline and time.time() > deadline:
                    failed.append({"status": "all", "page": str(page),
                                   "reason": f"超出本次同步时间预算 {budget_s}s，已中止后续翻页"})
                    break
                body = {"page": page, "pageSize": PAGE_SIZE}
                if gmt_from:
                    body["gmtCreateFrom"] = gmt_from
                data = _fetch_page(body, "所选状态", page)
                if data is None:
                    break
                packages = data.get("orderPackageList") or []
                if not packages:
                    break
                picked = []
                for p in packages:
                    st = str(((p.get("orderInfo") or {}).get("appOrderStatus")) or "").strip()
                    if st in status_set:
                        picked.append(p)
                rows = [OrderService._row_from_package(p) for p in picked]
                synced_pkg_ids += [r["package_id"] for r in rows if r.get("package_id")]
                if rows:
                    print(f"[OrderSync] 落库 {len(rows)} 条 ...", flush=True)
                    ins, upd = OrderService._upsert_rows(rows)
                    inserted += ins
                    updated += upd
                    fetched += len(rows)
                    for p in picked:
                        st = str(((p.get("orderInfo") or {}).get("appOrderStatus")) or "").strip()
                        by_status[st] = by_status.get(st, 0) + 1
                    if on_progress:
                        on_progress(f"所选状态 第{page}页: 命中 {len(rows)} 条"
                                    f" (新增{ins}/更新{upd})")
                elif on_progress:
                    on_progress(f"所选状态 第{page}页: 0 条命中 (跳过 {len(packages)} 条其它状态)")
                pages += 1
                total = int(data.get("total") or 0)
                if total and page * PAGE_SIZE >= total:
                    break
                if len(packages) < PAGE_SIZE and not total:
                    break
                page += 1
        else:
            for status in statuses:
                if fetched >= max_packages:
                    break
                if deadline and time.time() > deadline:
                    failed.append({"status": status, "page": "-",
                                   "reason": f"超出本次同步时间预算 {budget_s}s，已跳过"})
                    continue
                page = 1
                while page <= max_pages and fetched < max_packages:
                    if deadline and time.time() > deadline:
                        failed.append({"status": status, "page": str(page),
                                       "reason": f"超出本次同步时间预算 {budget_s}s，已中止后续翻页"})
                        break
                    body = {"page": page, "pageSize": PAGE_SIZE, "appPackageStatus": status}
                    if gmt_from:
                        body["gmtCreateFrom"] = gmt_from
                    data = _fetch_page(body, status, page)
                    if data is None:
                        break
                    packages = data.get("orderPackageList") or []
                    if not packages:
                        break
                    rows = [OrderService._row_from_package(p) for p in packages]
                    synced_pkg_ids += [r["package_id"] for r in rows if r.get("package_id")]
                    print(f"[OrderSync] 落库 {len(rows)} 条 ...", flush=True)
                    ins, upd = OrderService._upsert_rows(rows)
                    inserted += ins
                    updated += upd
                    fetched += len(rows)
                    pages += 1
                    by_status[status] = by_status.get(status, 0) + len(rows)
                    if on_progress:
                        on_progress(f"{status} 第{page}页: {len(rows)} 条 (新增{ins}/更新{upd})")
                    total = int(data.get("total") or 0)
                    if total and page * PAGE_SIZE >= total:
                        break
                    if len(packages) < PAGE_SIZE and not total:
                        break
                    page += 1

        # 首次同步进来的订单 (以及历史缺漏) 自动识别商品标识; 大模型异常不影响同步结果
        try:
            label_stats = OrderService.tag_missing_product_labels()
        except Exception as exc:  # 兜底: 识别失败只记录, 不中断同步
            label_stats = {"tagged": 0, "failed": 0, "titles": 0, "error": str(exc)}
        if on_progress and (label_stats.get("tagged") or label_stats.get("failed")):
            on_progress(f"商品识别: 成功 {label_stats['tagged']} 单 / 失败 {label_stats['failed']} 单")

        # 本次同步涉及的订单 id (前端据此批量更新运单轨迹)
        # 已「派送妥投/标记送达」的终态订单不再参与后续轨迹刷新, 只返回未终态订单 ids
        try:
            all_ids = OrderService._ids_by_package_ids(synced_pkg_ids)
            ids, skipped_final = OrderService._filter_open_order_ids(all_ids)
        except Exception:
            all_ids, ids, skipped_final = [], [], 0

        return {"fetched": fetched, "inserted": inserted, "updated": updated,
                "pages": pages, "by_status": by_status, "failed": failed,
                "product": label_stats, "ids": ids, "all_ids": all_ids,
                "total_ids": len(all_ids), "skipped_final": skipped_final}

    # ─────────────────────────── 查询 ───────────────────────────

    @staticmethod
    def list_orders(keyword: str = "", status: str = "", shop_id: str = "",
                    platform: str = "", date_from: str = "", date_to: str = "",
                    page: int = 1, page_size: int = 20,
                    include_closed: bool = False, sku: str = "") -> Dict[str, Any]:
        """分页查询 (keyword 匹配订单号/妙手包裹号/运单号/店铺名; sku 单独按 SKU 模糊匹配)

        默认排除「已关闭」(cancelled) 的订单; 显式筛选该状态时正常返回。
        """
        where, params = [], []
        if keyword:
            kw = f"%{keyword.strip()}%"
            where.append("(IFNULL(order_sn,'') LIKE ? OR IFNULL(app_package_no,'') LIKE ? "
                         "OR IFNULL(tracking_no,'') LIKE ? OR IFNULL(shop_name,'') LIKE ? "
                         "OR IFNULL(product_label,'') LIKE ?)")
            params += [kw, kw, kw, kw, kw]
        if sku.strip():
            where.append("IFNULL(sku, '') LIKE ?")
            params.append(f"%{sku.strip()}%")
        if status:
            where.append("package_status = ?")
            params.append(status)
        elif not include_closed:
            where.append("IFNULL(package_status,'') <> ?")
            params.append(CLOSED_STATUS)
        if shop_id:
            where.append("shop_id = ?")
            params.append(shop_id)
        if platform:
            where.append("platform = ?")
            params.append(platform)
        if date_from:
            where.append("gmt_order >= ?")
            params.append(date_from)
        if date_to:
            where.append("gmt_order <= ?")
            params.append(f"{date_to} 23:59:59")
        clause = (" WHERE " + " AND ".join(where)) if where else ""

        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or 20), 200))
        conn = get_db_connection()
        try:
            total = conn.execute(f"SELECT COUNT(*) AS c FROM miaoshou_orders{clause}", params).fetchone()["c"]
            rows = conn.execute(
                "SELECT id, package_id, order_sn, app_package_no, platform, platform_name, site, "
                "shop_id, shop_name, order_status_text, package_status, package_status_text, currency, "
                "order_amount, pay_amount, gmt_order, gmt_delivery, dest_country, dest_country_name, "
                "receiver_state, tracking_no, prev_tracking_no, tracking_company, "
                "purchase_date, domestic_package_count, domestic_tracking_no, purchase_price, "
                "items_count, product_label, "
                "product_label_short, track_status_name, track_desc, track_time, track_refreshed_at, "
                "sync_time, items_json "
                f"FROM miaoshou_orders{clause} ORDER BY datetime(gmt_order) DESC, id DESC LIMIT ? OFFSET ?",
                params + [page_size, (page - 1) * page_size]).fetchall()
        finally:
            conn.close()
        # 列表首图: items[0] 的 picUrl (缩略) / originalPicUrl (放大)
        out = []
        for r in rows:
            d = dict(r)
            items_raw = d.pop("items_json", None)
            thumb = big = sku = ""
            try:
                arr = json.loads(items_raw or "[]")
                if arr:
                    it = arr[0]
                    thumb = it.get("picUrl") or it.get("originalPicUrl") or ""
                    big = it.get("originalPicUrl") or it.get("picUrl") or ""
                    sku = (it.get("platformOuterSkuId") or it.get("platformItemId")
                           or it.get("platformSkuId") or "")
            except (ValueError, TypeError):
                pass
            d["cover_img"] = thumb
            d["cover_img_big"] = big or thumb
            d["sku"] = sku
            out.append(d)
        # 合单标记: 共用同一运单号的其他订单 (按当前运单号比较, 人工修改后即用新值)
        tails = sorted({(d.get("tracking_no") or "").strip() for d in out
                        if (d.get("tracking_no") or "").strip()})
        groups: Dict[str, List[Dict[str, Any]]] = {}
        if tails:
            conn = get_db_connection()
            try:
                for i in range(0, len(tails), 400):
                    chunk = tails[i:i + 400]
                    marks = ",".join("?" * len(chunk))
                    for r in conn.execute(
                            f"SELECT id, tracking_no, order_sn FROM miaoshou_orders "
                            f"WHERE tracking_no IN ({marks})", chunk):
                        groups.setdefault((r["tracking_no"] or "").strip(), []).append(
                            {"id": int(r["id"]), "order_sn": r["order_sn"] or ""})
            finally:
                conn.close()
        for d in out:
            tail = (d.get("tracking_no") or "").strip()
            others = [g["order_sn"] for g in groups.get(tail, [])
                      if g["id"] != d["id"] and g["order_sn"]]
            d["merged_orders"] = others
            d["merged_count"] = len(others)

        # 单据附件份数 (采购单/采购发票/发货单/签收单/物流发票/清关证明)
        counts = OrderDocService.doc_counts([d["id"] for d in out])
        for d in out:
            d["docs"] = counts.get(d["id"], {})
        # 店小秘时限: 发货截止 (orderTimeoutTime) / 亚马逊最迟送达日期 (latestDeliveryDateStr)
        dl_map: Dict[str, Dict[str, str]] = {}
        sns = sorted({str(d.get("order_sn") or "").strip() for d in out if d.get("order_sn")})
        if sns:
            conn = get_db_connection()
            try:
                for i in range(0, len(sns), 400):
                    chunk = sns[i:i + 400]
                    marks = ",".join("?" * len(chunk))
                    for r in conn.execute(
                            f"SELECT order_no, deadline_at, latest_delivery_at FROM dxm_order_deadlines "
                            f"WHERE order_no IN ({marks})", chunk):
                        dl_map[r["order_no"]] = {"deadline_at": r["deadline_at"] or "",
                                                 "latest_delivery_at": r["latest_delivery_at"] or ""}
            except Exception:
                pass
            finally:
                conn.close()
        for d in out:
            row = dl_map.get(str(d.get("order_sn") or "").strip()) or {}
            d["ship_deadline_at"] = (
                row.get("deadline_at", "") if d.get("package_status") == "wait_seller_send" else "")
            d["latest_delivery_at"] = row.get("latest_delivery_at", "")
        return {"rows": out, "total": total,
                "page": page, "page_size": page_size,
                "pages": (total + page_size - 1) // page_size,
                "doc_types": DOC_TYPES}

    @staticmethod
    def get_order(order_id: int) -> Optional[Dict[str, Any]]:
        """订单详情 (含商品明细/原始报文)"""
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT * FROM miaoshou_orders WHERE id = ?", (order_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        d = dict(row)
        for key in ("items_json", "raw_json"):
            try:
                d[key.replace("_json", "")] = json.loads(d.pop(key) or "[]")
            except (ValueError, TypeError):
                d[key.replace("_json", "")] = [] if key == "items_json" else {}
        d["docs"] = OrderDocService.list_docs(order_id)
        d["doc_types"] = DOC_TYPES
        d["latest_delivery_at"] = ""
        d["ship_deadline_at"] = ""
        try:
            conn = get_db_connection()
            try:
                row = conn.execute(
                    "SELECT deadline_at, latest_delivery_at FROM dxm_order_deadlines WHERE order_no = ?",
                    (d.get("order_sn") or "",)).fetchone()
                if row:
                    d["ship_deadline_at"] = row["deadline_at"] or ""
                    d["latest_delivery_at"] = row["latest_delivery_at"] or ""
            finally:
                conn.close()
        except Exception:
            pass
        return d

    @staticmethod
    def filter_options(include_closed: bool = False) -> Dict[str, Any]:
        """筛选项: 店铺 / 平台 / 状态 (按库中已有数据生成)

        计数默认排除「已关闭」订单, 与列表默认视图保持一致。
        """
        stat_where = "" if include_closed else f" WHERE IFNULL(package_status,'') <> '{CLOSED_STATUS}'"
        conn = get_db_connection()
        try:
            shops = [dict(r) for r in conn.execute(
                "SELECT DISTINCT shop_id, shop_name FROM miaoshou_orders "
                "WHERE IFNULL(shop_id,'') <> '' ORDER BY shop_name").fetchall()]
            platforms = [r["platform"] for r in conn.execute(
                "SELECT DISTINCT platform FROM miaoshou_orders "
                "WHERE IFNULL(platform,'') <> '' ORDER BY platform").fetchall()]
            stats = {r["package_status"]: r["c"] for r in conn.execute(
                f"SELECT package_status, COUNT(*) AS c FROM miaoshou_orders{stat_where} "
                "GROUP BY package_status").fetchall()}
            total = conn.execute(f"SELECT COUNT(*) AS c FROM miaoshou_orders{stat_where}").fetchone()["c"]
            last = conn.execute("SELECT MAX(sync_time) AS t FROM miaoshou_orders").fetchone()["t"] or ""
        finally:
            conn.close()
        return {"shops": shops, "platforms": platforms, "stats": stats,
                "total": total, "last_sync": last, "status_options": STATUS_OPTIONS,
                "doc_types": DOC_TYPES}
