"""
履约中心 API (独立模块, 不影响现有订单/附件接口)

页面: /fulfillment (工作台) + 采购单/包裹/发票/清关报税管理页
数据: fm_* 独立表; 订单与包裹从妙手订单缓存只读导入
"""
import json
import os
from typing import List, Optional

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from server.services.fulfillment_doc_service import (
    FM_DOC_CATEGORIES,
    FulfillmentDocService,
)
from server.services.fulfillment_service import FulfillmentService
from server.services.online_product_service import OnlineProductService
from server.dependencies import get_current_user
from server.services.rbac_service import require_perm
from server.services.sync_login_service import sync_activity_dep

router = APIRouter(prefix="/api/fulfillment", tags=["履约中心"])

READ_DEP = Depends(get_current_user)

EDIT_DEP = Depends(require_perm("fulfillment:edit"))
PARSE_DEP = Depends(require_perm("fulfillment:parse"))
DELETE_DEP = Depends(require_perm("fulfillment:delete"))


class SyncSchema(BaseModel):
    days: int = Field(7, ge=0, le=3650, description="最近 N 天; 0=不限")
    order_sn: str = Field("", max_length=80, description="只同步指定订单号")
    pull: bool = Field(False, description="是否先调用妙手在线同步刷新缓存")
    backfill_tracking: bool = Field(True, description="同步后是否用店小秘回填缺失的运单号")
    backfill_limit: int = Field(20, ge=1, le=200, description="单次最多回填多少单")
    # 已废弃: 国内单号回补与在线登记判定改由 /orders/check-registration 处理
    # (需在轨迹刷新之后调用, 否则用的是旧运单状态)
    backfill_domestic: bool = Field(False, description="(已废弃) 请改用 check-registration")
    domestic_limit: int = Field(100, ge=1, le=500, description="(已废弃)")
    task_id: str = Field("", max_length=64, description="同步任务日志 id (可选)")
    auto_registration: bool = Field(True, description="订单落库后是否后台异步刷新发货文档/在线登记 (不阻塞同步)")


class PurchaseOrderSchema(BaseModel):
    purchase_no: Optional[str] = ""
    supplier_name: Optional[str] = ""
    purchase_date: Optional[str] = ""
    currency: Optional[str] = "CNY"
    total_amount: Optional[float] = 0
    status: Optional[str] = "待付款"
    payment_status: Optional[str] = "未付款"
    note: Optional[str] = ""


class PurchaseOrderUpdateSchema(BaseModel):
    purchase_no: Optional[str] = None
    supplier_name: Optional[str] = None
    purchase_date: Optional[str] = None
    currency: Optional[str] = None
    total_amount: Optional[float] = None
    status: Optional[str] = None
    payment_status: Optional[str] = None
    note: Optional[str] = None


class LinkOrdersSchema(BaseModel):
    order_ids: List[int] = Field(default_factory=list)


class InvoiceUpdateSchema(BaseModel):
    invoice_kind: Optional[str] = None
    invoice_code: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    seller_name: Optional[str] = None
    seller_tax_id: Optional[str] = None
    buyer_name: Optional[str] = None
    buyer_tax_id: Optional[str] = None
    currency: Optional[str] = None
    amount_excl_tax: Optional[float] = None
    tax_amount: Optional[float] = None
    total_amount: Optional[float] = None
    total_in_words: Optional[str] = None
    remark: Optional[str] = None
    verified: Optional[bool] = None


class InvoiceLinkSchema(BaseModel):
    owner_type: str = Field(..., description="order/package/purchase_order")
    owner_id: int = Field(0, ge=0, description="对象内部 ID (与 owner_key 二选一)")
    owner_key: str = Field("", description="对象业务号: 亚马逊订单号 / 包裹运单号 / 采购单号")
    allocated_amount: float = 0


class TaxCertSchema(BaseModel):
    order_id: int = 0
    title: str = ""
    cert_no: str = ""
    cert_type: str = ""
    tax_period: str = ""
    country: str = ""
    amount: float = 0
    currency: str = "CNY"
    issued_date: str = ""
    note: str = ""
    status: str = "已归档"


# ═══════════════════════ 订单 / 同步 ═══════════════════════

@router.get("/meta", summary="履约中心资料分类元数据")
def get_meta(user: dict = READ_DEP):
    filters = FulfillmentService.list_order_filters()
    return {"code": 0, "msg": "success", "data": {
        "categories": FM_DOC_CATEGORIES,
        "owner_types": [
            {"key": "order", "label": "订单"},
            {"key": "package", "label": "包裹"},
            {"key": "purchase_order", "label": "采购单"},
            {"key": "tax_cert", "label": "清关报税"},
            {"key": "invoice", "label": "发票"},
        ],
        "order_statuses": filters["statuses"],
        "shops": filters["shops"],
    }}


@router.get("/word-glossary", summary="英文标识逐词翻译 (悬停提示用)")
def word_glossary(text: str = Query("", max_length=400), user: dict = READ_DEP):
    from server.services.word_glossary_service import WordGlossaryService
    return {"code": 0, "msg": "success", "data": WordGlossaryService.translate(text)}


@router.get("/online-product", summary="在线产品: 按 SKU 查父体与兄弟 SKU")
def online_product(sku: str = Query(..., min_length=1, max_length=200, description="子体 SKU"),
                   user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": OnlineProductService.lookup(sku)}


@router.post("/orders/{order_id}/mark-delivered", summary="人工标记已送达 (履约订单)")
def mark_order_delivered(order_id: int, payload: dict = Body(default={}),
                         user: dict = EDIT_DEP):
    from server.database import get_db_connection
    from server.services.order_service import OrderService

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT source_row_id FROM fm_orders WHERE id = ?",
                           (int(order_id),)).fetchone()
        if not row:
            # 容错: 若传进来的是妙手订单 id, 反查对应履约订单
            row = conn.execute("SELECT source_row_id FROM fm_orders WHERE source_row_id = ?",
                               (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="履约订单不存在")
    src_id = int(row["source_row_id"] or 0)
    if not src_id:
        raise HTTPException(status_code=400, detail="该订单未关联妙手数据，无法标记送达")
    try:
        data = OrderService.mark_delivered(
            src_id, str((payload or {}).get("delivered_date") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "已标记为送达", "data": data}


@router.post("/orders/sync", summary="从妙手同步订单/包裹并自动匹配 (可按订单号)")
def sync_orders(payload: SyncSchema, user: dict = EDIT_DEP,
                _sync_act=Depends(sync_activity_dep)):
    from server.services import sync_log_service as sl
    task_id = (payload.task_id or "").strip()

    def log(m: str) -> None:
        if task_id:
            sl.add_log(task_id, m)

    log(f"② 履约落库开始：读取妙手缓存近 {payload.days or '不限'} 天订单/包裹…")
    data = FulfillmentService.sync_from_miaoshou(
        days=payload.days, order_sn=payload.order_sn.strip(),
        pull=payload.pull, username=user.get("username", ""),
        progress=log, tag_labels=False)
    msg = f"已导入 {data['orders']} 个订单 / {data['packages']} 个包裹"
    log(f"② 履约落库完成：{data['orders']} 个订单 / {data['packages']} 个包裹"
        + (f"；商品标识识别 {data['labeled']} 单" if data.get("labeled") else ""))
    if data.get("labeled"):
        msg += f"；商品标识识别 {data['labeled']} 单"
    if data.get("label_error"):
        log(f"② 商品标识识别异常：{str(data['label_error'])[:160]}")
    if data.get("pull_error"):
        msg += f"；妙手在线同步失败: {data['pull_error']}"
        log(f"② 妙手在线同步失败：{str(data['pull_error'])[:160]}")
    # 有订单数据后立即后台异步刷新在线登记(与后续轨迹/回填并行)，不阻塞同步主流程
    if payload.auto_registration:
        try:
            from server.services.ship_doc_service import ShipDocService
            bg = ShipDocService.start_registration_refresh_background(
                task_id=task_id, backfill=True, limit=max(200, int(payload.domestic_limit or 200)))
            data["registration_background"] = bg
            if bg.get("started"):
                log("④ 在线登记检查已转后台异步刷新（不阻塞同步）")
            else:
                log("④ 在线登记检查已在后台运行，本轮结束后自动补刷")
        except Exception as exc:      # noqa: BLE001
            data["registration_background"] = {"started": False, "error": str(exc)[:200]}
            log(f"④ 在线登记后台刷新启动失败：{str(exc)[:160]}")
    # 同步完成后: 仍缺运单号的订单用店小秘按订单号查询并回填
    if payload.backfill_tracking:
        from server.services.dxm_order_service import DxmOrderService as _Dxm
        log("②-2 运单号回填：用店小秘查询缺失运单号的订单…")
        backfill = _Dxm.backfill_missing_tracking(limit=payload.backfill_limit)
        data["tracking_backfill"] = backfill
        log(f"②-2 运单号回填完成：检查 {backfill.get('checked', 0)} 单，回填 {backfill.get('filled', 0)} 单"
            + (f"，未查到 {backfill.get('not_found', 0)} 单" if backfill.get("not_found") else "")
            + (f"，异常：{str(backfill.get('error'))[:120]}" if backfill.get("error") else ""))
        if backfill.get("filled"):
            msg += f"；运单号回填 {backfill['filled']} 单"
        if backfill.get("error"):
            msg += f"；运单号回填未完成: {backfill['error']}"
    # 仅补查 latest_delivery_at 为空的订单 (已有送达日期的订单不再查询)
    try:
        missing_sns = FulfillmentService.delivery_missing_order_sns(limit=200)
        if missing_sns:
            from server.services.dxm_order_service import DxmOrderService as _Dxm
            log(f"②-3 送达日期补查：检查缺失订单 {len(missing_sns)} 单…")
            dl = _Dxm.refresh_delivery_dates(missing_sns)
            data["deadline_refresh"] = dl
            log(f"②-3 送达日期补查完成：更新 {dl.get('updated', 0)} 单"
                + (f"，异常：{str(dl.get('error'))[:120]}" if dl.get("error") else ""))
            if dl.get("updated"):
                msg += f"；送达日期更新 {dl['updated']} 单"
    except Exception as e:
        data["deadline_refresh"] = {"error": f"{type(e).__name__}: {e}"}
        log(f"②-3 发货时限刷新失败：{type(e).__name__}: {str(e)[:140]}")
    # ②-4 配送城市: 店小秘同步缺失的收货城市 (dxmPackageAddr.city)
    try:
        from server.services.dxm_order_service import DxmOrderService as _DxmCity
        log("②-4 配送城市同步：从店小秘获取缺失订单的收货城市…")
        cr = _DxmCity.refresh_receiver_cities(limit=50)
        data["receiver_city"] = cr
        log(f"②-4 配送城市同步完成：检查 {cr.get('checked', 0)} 单，更新 {cr.get('updated', 0)} 单"
            + (f"，未查到 {cr.get('not_found', 0)} 单" if cr.get("not_found") else "")
            + (f"，异常：{str(cr.get('error'))[:120]}" if cr.get("error") else ""))
        if cr.get("updated"):
            msg += f"；配送城市更新 {cr['updated']} 单"
    except Exception as e:
        data["receiver_city"] = {"error": f"{type(e).__name__}: {e}"}
        log(f"②-4 配送城市同步失败：{type(e).__name__}: {str(e)[:140]}")
    # ②-4b 待发货: 刷新店小秘剩余发货时间 (orderTimeoutTime → dxm_order_deadlines.deadline_at)
    try:
        from server.services.dxm_order_service import DxmOrderService as _DxmShipDl
        pending_dl = FulfillmentService.pending_order_sns(limit=50)
        if pending_dl:
            log(f"②-4b 剩余发货时间刷新：检查 {len(pending_dl)} 单…")
            ship_dl = _DxmShipDl.refresh_deadlines(pending_dl)
            data["ship_deadline_refresh"] = ship_dl
            log(f"②-4b 剩余发货时间刷新完成：更新 {ship_dl.get('updated', 0)} 单"
                + (f"，异常：{str(ship_dl.get('error'))[:120]}" if ship_dl.get("error") else ""))
            if ship_dl.get("updated"):
                msg += f"；剩余发货时间更新 {ship_dl['updated']} 单"
        else:
            log("②-4b 剩余发货时间刷新：无待发货订单，跳过")
    except Exception as e:
        data["ship_deadline_refresh"] = {"error": f"{type(e).__name__}: {e}"}
        log(f"②-4b 剩余发货时间刷新失败：{type(e).__name__}: {str(e)[:140]}")
    # 说明: 国内单号回补 / 在线登记判定已改由 POST /orders/check-registration 单独处理,
    #       必须在「更新运单轨迹」之后调用, 否则基于的是旧运单状态 (未上网判定会不准)。
    bg_info = data.get("registration_background") or {}
    if bg_info.get("started"):
        msg += "；在线登记检查后台异步刷新中"
    return {"code": 0, "msg": msg, "data": data}


@router.post("/orders/check-registration",
             summary="检查发货文档登记情况 (请在更新轨迹之后调用)")
def check_registration(backfill: bool = Query(True, description="是否同时回补国内单号"),
                       limit: int = Query(100, ge=1, le=500, description="最多回补多少单"),
                       task_id: str = Query("", max_length=64, description="同步任务日志 id"),
                       user: dict = EDIT_DEP,
                       _sync_act=Depends(sync_activity_dep)):
    """读取在线发货文档: ①回补空缺的国内单号 ②判定运单未上网的订单是否已登记

    必须在运单轨迹刷新之后调用 —— 只有拿到最新运单状态, 才能确定哪些订单仍属「未上网/未收寄」。
    """
    from server.services.ship_doc_service import ShipDocService
    from server.services import sync_log_service as sl

    def log(m: str) -> None:
        if task_id:
            sl.add_log(task_id, m)

    data: Dict[str, Any] = {"domestic_backfill": {}, "registration": {}}
    parts: List[str] = []
    log("④ 读取在线发货文档：回补国内单号 + 判定在线登记…")
    if backfill:
        dom = ShipDocService.backfill_domestic(limit=limit)
        data["domestic_backfill"] = dom
        if dom.get("updated"):
            parts.append(f"国内单号回补 {dom['updated']} 单")
        elif dom.get("error"):
            parts.append(f"国内单号未回补（{dom['error']}）")
    reg = ShipDocService.mark_registration()
    data["registration"] = reg
    if reg.get("error"):
        parts.append(f"登记判定未完成（{reg['error']}）")
    else:
        if reg.get("missing"):
            parts.append(f"{reg['missing']} 单未在线登记")
        if reg.get("incomplete"):
            parts.append(f"{reg['incomplete']} 单在线缺信息")
        if not reg.get("missing") and not reg.get("incomplete"):
            parts.append("已登记全部齐全")
    msg = "；".join(parts)
    log(f"④ 发货文档/登记检查完成：{msg}")
    return {"code": 0, "msg": msg, "data": data}


@router.post("/orders/backfill-tracking", summary="手动回填缺失运单号 (店小秘按订单号查询)")
def backfill_tracking(limit: int = Query(20, ge=1, le=200, description="最多回填多少单"),
                      user: dict = EDIT_DEP):
    from server.services.dxm_order_service import DxmOrderService as _Dxm
    data = _Dxm.backfill_missing_tracking(limit=limit)
    msg = f"回填 {data['filled']} 单（检查 {data['checked']} 单）"
    if data.get("error"):
        msg += f"；失败: {data['error']}"
    return {"code": 0, "msg": msg, "data": data}


@router.post("/orders/{order_id}/dismiss-unreg", summary="忽略「未在线登记」提醒")
def dismiss_unreg(order_id: int, user: dict = EDIT_DEP):
    from server.database import get_db_connection
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "UPDATE fm_orders SET online_unreg_ignored = 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?", (int(order_id),))
        conn.commit()
        if not cur.rowcount:
            raise HTTPException(status_code=404, detail="履约订单不存在")
    finally:
        conn.close()
    return {"code": 0, "msg": "已取消该提醒", "data": {"id": int(order_id)}}


@router.post("/orders/refresh-deadlines", summary="补查 latest_delivery_at 为空的订单")
def refresh_deadlines(limit: int = Query(200, ge=1, le=500, description="最多刷新多少单"),
                      user: dict = EDIT_DEP):
    from server.services.dxm_order_service import DxmOrderService as _Dxm
    nos = FulfillmentService.delivery_missing_order_sns(limit=limit)
    data = _Dxm.refresh_delivery_dates(nos)
    msg = f"更新 {data.get('updated', 0)} 单（检查 {data.get('checked', 0)} 单）"
    if data.get("error"):
        msg += f"；失败: {data['error']}"
    return {"code": 0, "msg": msg, "data": data}


@router.get("/materials-summary", summary="按订单批量汇总履约素材数量")
def materials_summary(order_ids: str = Query("", max_length=4000),
                      order_sns: str = Query("", max_length=8000),
                      user: dict = READ_DEP):
    ids = [int(x) for x in order_ids.split(",") if x.strip().isdigit()]
    sns = [x.strip() for x in order_sns.split(",") if x.strip()]
    return {"code": 0, "msg": "success",
            "data": FulfillmentService.materials_summary(ids, sns)}


@router.get("/orders", summary="履约订单列表 (逐步跟踪)")
def list_orders(keyword: str = Query("", max_length=120),
                status: str = Query("", max_length=60),
                shop: str = Query("", max_length=120),
                shop_id: str = Query("", max_length=120),
                sku: str = Query("", max_length=120),
                date_from: str = Query("", max_length=40),
                date_to: str = Query("", max_length=40),
                include_closed: bool = Query(False, description="是否包含已关闭订单 (默认排除)"),
                deadline_within_days: int = Query(0, ge=0, le=60,
                                                  description="仅待发货且发货截止 ≤ N 天内 (含超期, 0=不限)"),
                in_transit: bool = Query(False, description="仅在途订单 (轨迹状态未送达, 按订单时间升序)"),
                page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.list_orders(
        keyword, page, page_size, status=status, shop=shop, shop_id=shop_id, sku=sku,
        date_from=date_from, date_to=date_to, include_closed=include_closed,
        deadline_within_days=deadline_within_days, in_transit=in_transit)}


@router.get("/orders/{order_id}/supplement", summary="履约订单补录信息")
def get_order_supplement(order_id: int, user: dict = READ_DEP):
    return {"code": 0, "msg": "success",
            "data": FulfillmentService.get_order_supplement(order_id)}


@router.post("/orders/{order_id}/supplement", summary="保存履约订单补录信息")
def save_order_supplement(order_id: int, payload: dict = Body(...),
                          user: dict = EDIT_DEP):
    data = FulfillmentService.save_order_supplement(
        order_id,
        purchase_date=str(payload.get("purchase_date") or ""),
        domestic_package_count=int(payload.get("domestic_package_count") or 0),
        domestic_tracking_no=str(payload.get("domestic_tracking_no") or ""),
        purchase_price=(None if "purchase_price" not in payload
                        else str(payload.get("purchase_price") or "")),
        purchase_link=(None if "purchase_link" not in payload
                       else str(payload.get("purchase_link") or "")),
        product_weight_g=(None if "product_weight_g" not in payload
                          else str(payload.get("product_weight_g") or "")),
        customs_amount_usd=(None if "customs_amount_usd" not in payload
                            else str(payload.get("customs_amount_usd") or "")),
    )
    # 保存后登记到腾讯文档「发货数据」: 新订单追加一行 / 已存在则补全「待补录」单元格;
    # 处理完成才算保存成功。sync_doc=false 时仅保存本地 (由后续步骤单独写入在线文档)
    if payload.get("sync_doc") is False:
        return {"code": 0, "msg": "补录信息已保存", "data": data}
    from server.services.ship_doc_tencent_service import ShipDocTencentService
    try:
        doc = ShipDocTencentService.sync_order(order_id)
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"补录信息已保存，但登记腾讯文档「发货数据」失败: {exc}")
    data = dict(data or {})
    data["ship_doc"] = doc
    if doc.get("action") == "appended":
        doc_msg = f"，已登记腾讯文档「发货数据」第 {doc.get('row')} 行"
    elif doc.get("action") == "updated":
        cols = "、".join(doc.get("updated_cols") or [])
        doc_msg = f"，已更新腾讯文档「发货数据」（{cols}）"
    elif doc.get("action") == "in_shipped":
        doc_msg = "，订单已在腾讯文档「已发货数据」中，无需登记"
    else:
        doc_msg = "，腾讯文档「发货数据」无需更新"
    return {"code": 0, "msg": "补录信息已保存" + doc_msg, "data": data}


@router.post("/orders/{order_id}/ship-doc-sync", summary="写入腾讯文档「发货数据」(登记/更新)")
def sync_order_ship_doc(order_id: int, user: dict = EDIT_DEP):
    from server.services.ship_doc_tencent_service import ShipDocTencentService
    try:
        doc = ShipDocTencentService.sync_order(order_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"写入腾讯文档「发货数据」失败: {exc}")
    action = doc.get("action")
    if action == "appended":
        msg = f"已登记腾讯文档「发货数据」第 {doc.get('row')} 行"
    elif action == "updated":
        cols = "、".join(doc.get("updated_cols") or [])
        msg = f"已更新腾讯文档「发货数据」（{cols}）"
    elif action == "in_shipped":
        msg = "订单已在腾讯文档「已发货数据」中，无需登记"
    else:
        msg = "腾讯文档「发货数据」无需更新"
    return {"code": 0, "msg": msg, "data": doc}


@router.get("/orders/domestic-tracks/pending",
            summary="获取需要同步国内轨迹的订单 (有单号且未送达)")
def list_pending_domestic_tracks(source_ids: str = Query("", max_length=4000,
                                                         description="逗号分隔妙手订单 id (可选)"),
                                 limit: int = Query(200, ge=1, le=500),
                                 user: dict = READ_DEP):
    ids: List[int] = []
    for part in str(source_ids or "").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    items = FulfillmentService.list_pending_domestic_tracks(ids or None, limit=limit)
    return {"code": 0, "msg": "success", "data": {"items": items, "total": len(items)}}


@router.post("/orders/{order_id}/domestic-track/refresh",
             summary="同步订单国内物流轨迹 (百度搜索 + 无头浏览器)")
def refresh_order_domestic_track(order_id: int, user: dict = EDIT_DEP):
    data = FulfillmentService.refresh_order_domestic_track(order_id)
    warnings = data.get("warnings") or []
    msg = "国内轨迹已同步"
    if warnings:
        msg += f"（部分单号失败：{warnings[0]}）"
    return {"code": 0, "msg": msg, "data": data}


@router.post("/accounting/tencent-images", summary="给腾讯文档表格补商品图 (按订单号)")
def accounting_tencent_images(payload: dict = Body(default={}), user: dict = EDIT_DEP):
    from server.services.tencent_sheet_service import TencentSheetService
    month = str((payload or {}).get("month") or "").strip()[:7]
    try:
        data = TencentSheetService.backfill_images(month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"补图失败: {exc}")
    return {"code": 0, "msg": f"补图完成：{data.get('filled', 0)} 张", "data": data}


@router.get("/accounting/delivery-detail/export", summary="核算明细导出 Excel")
def accounting_delivery_detail_export(month: str = Query("", max_length=7),
                                      cols: Optional[str] = Query(
                                          None, max_length=500,
                                          description="勾选的导出列 key(逗号分隔), 未选列导出后隐藏"),
                                      sort_by: str = Query("track_time", max_length=20,
                                                           description="排序字段: track_time / gmt_order"),
                                      sort_dir: str = Query("asc", max_length=8,
                                                            description="排序方向: asc / desc"),
                                      user: dict = EDIT_DEP):
    from urllib.parse import quote

    from fastapi.responses import StreamingResponse

    from server.services.accounting_export_service import AccountingExportService
    try:
        buf, filename, _ = AccountingExportService.delivery_detail_xlsx(
            month, cols=cols, sort_by=sort_by, sort_dir=sort_dir)
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"导出失败: {exc}")
    headers = {"Content-Disposition":
               f"attachment; filename=delivery_detail.xlsx; filename*=UTF-8''{quote(filename)}"}
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers)


@router.get("/accounting/delivery-detail", summary="核算明细 (按月份列出当月送达的订单)")
def accounting_delivery_detail(month: str = Query("", max_length=7),
                               sort_by: str = Query("track_time", max_length=20,
                                                    description="排序字段: track_time / gmt_order"),
                               sort_dir: str = Query("asc", max_length=8,
                                                     description="排序方向: asc / desc"),
                               user: dict = EDIT_DEP):
    from server.services.accounting_export_service import AccountingExportService
    try:
        data = AccountingExportService.delivery_detail(month, sort_by=sort_by, sort_dir=sort_dir)
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"核算明细失败: {exc}")
    return {"code": 0, "msg": "ok", "data": data}


@router.get("/accounting/tencent-stats", summary="核算统计 (按在线表格模板口径汇总本地库)")
def accounting_tencent_stats(month: str = Query("", max_length=7), user: dict = EDIT_DEP):
    from server.services.tencent_sheet_service import TencentSheetService
    try:
        return {"code": 0, "msg": "ok", "data": TencentSheetService.stats_month(month)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"统计失败: {exc}")


@router.post("/accounting/ad-fee", summary="保存/修改某月广告费 (落库, 用于核算统计自动算利润)")
def accounting_save_ad_fee(payload: dict = Body(default={}), user: dict = EDIT_DEP):
    from server.services.tencent_sheet_service import TencentSheetService
    try:
        data = TencentSheetService.set_month_ad_fee(
            str((payload or {}).get("month") or ""),
            (payload or {}).get("amount"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "广告费已保存", "data": data}


@router.get("/accounting/tencent-url", summary="获取某月腾讯文档子表直达链接")
def accounting_tencent_url(month: str = Query("", max_length=7), user: dict = EDIT_DEP):
    from server.services.tencent_sheet_service import TencentSheetService
    try:
        return {"code": 0, "msg": "ok", "data": TencentSheetService.url_for_month(month)}
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"获取链接失败: {exc}")


@router.post("/accounting/tencent-export", summary="导出核算到腾讯文档 (按月分子表, 只追加新订单)")
def accounting_tencent_export(payload: dict = Body(default={}), user: dict = EDIT_DEP):
    from server.services.tencent_sheet_service import TencentSheetService
    month = str((payload or {}).get("month") or "").strip()[:7]
    try:
        data = TencentSheetService.export_month(month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"导出失败: {exc}")
    msg = (f"{data['month']} 已导出到腾讯文档「{data['sheet']}」："
           f"新增 {data['appended']} 行 / 更新 {data.get('updated', 0)} 行 / "
           f"未变 {data['skipped']} 行")
    return {"code": 0, "msg": msg, "data": data}


@router.post("/tencent-sync", summary="同步订单到腾讯文档在线表格 (按订单号 upsert)")
def tencent_sync(payload: dict = Body(default={}), user: dict = EDIT_DEP):
    from server.services.tencent_sheet_service import TencentSheetService
    month = str((payload or {}).get("month") or "").strip()[:7]
    try:
        data = TencentSheetService.sync_orders(month=month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"同步失败: {exc}")
    msg = (f"腾讯文档同步完成（{data['month']}）：更新 {data['updated']} 行 / "
           f"新增 {data['appended']} 行")
    return {"code": 0, "msg": msg, "data": data}


@router.get("/accounting/export", summary="导出核算表 (按月份, 参照《已sold》口径)")
def export_accounting(month: str = Query("", max_length=7,
                                        description="YYYY-MM, 留空=本月"),
                      user: dict = EDIT_DEP):
    from urllib.parse import quote

    from fastapi.responses import StreamingResponse

    from server.services.accounting_export_service import AccountingExportService
    buf, filename, meta = AccountingExportService.export_xlsx(month)
    headers = {"Content-Disposition":
               f"attachment; filename*=UTF-8''{quote(filename)}",
               "X-Export-Rows": str(meta.get("rows", 0))}
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers)


@router.post("/import-purchase-prices", summary="导入采购价 Excel (sku + 采购成本, 按 SKU 关联订单)")
async def import_purchase_prices(file: UploadFile = File(...),
                                 user: dict = EDIT_DEP):
    import os
    import tempfile
    from server.services.purchase_price_service import PurchasePriceService

    name = file.filename or "prices.xlsx"
    if not name.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx 文件")
    data = await file.read()
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件过大（>20MB）")
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        result = PurchasePriceService.import_file(tmp_path, filename=name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"解析失败: {exc}")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
    msg = (f"采购价导入完成: 更新 {result['updated_orders']} 个订单"
           f"（SKU {result['matched_skus']}/{result['unique_skus']} 命中）；"
           f"重复 SKU 跳过 {len(result['duplicate_skus'])} 个")
    return {"code": 0, "msg": msg, "data": result}


@router.post("/orders/{order_id}/bill-freight", summary="工作台列表内联编辑运费 (账单总应收)")
def update_order_bill_freight(order_id: int, payload: dict = Body(...),
                              user: dict = EDIT_DEP):
    try:
        data = FulfillmentService.update_bill_freight(
            order_id, str(payload.get("bill_freight") or ""))
    except HTTPException:
        raise
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "运费已保存", "data": data}


@router.post("/orders/{order_id}/other-fee", summary="工作台列表内联编辑其他扣费")
def update_order_other_fee(order_id: int, payload: dict = Body(...),
                           user: dict = EDIT_DEP):
    try:
        data = FulfillmentService.update_other_fee(
            order_id, str(payload.get("other_fee") or ""))
    except HTTPException:
        raise
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "其他扣费已保存", "data": data}


@router.post("/orders/{order_id}/remark", summary="工作台列表内联编辑订单备注")
def update_order_remark(order_id: int, payload: dict = Body(...),
                        user: dict = EDIT_DEP):
    try:
        data = FulfillmentService.update_remark(
            order_id, str(payload.get("remark") or ""))
    except HTTPException:
        raise
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "备注已保存", "data": data}


@router.post("/orders/{order_id}/purchase-price", summary="工作台列表内联编辑采购价")
def update_order_purchase_price(order_id: int, payload: dict = Body(...),
                                user: dict = EDIT_DEP):
    try:
        data = FulfillmentService.update_purchase_price(
            order_id, str(payload.get("purchase_price") or ""))
    except HTTPException:
        raise
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "采购价已保存", "data": data}


@router.get("/orders/{order_id}", summary="订单履约工作台聚合数据")
def get_order_workspace(order_id: int, user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.get_order_workspace(order_id)}


@router.get("/orders/{order_id}/receiver", summary="获取订单收货人信息 (实时查店小秘)")
def get_order_receiver(order_id: int, refresh: int = Query(0, description="忽略缓存强制重新查询"),
                       user: dict = READ_DEP):
    from server.database import get_db_connection

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT id, order_sn FROM fm_orders WHERE id = ?",
                           (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="订单不存在")
    order_sn = str(row["order_sn"] or "").strip()
    if not order_sn:
        return {"code": 1, "msg": "订单缺少平台订单号，无法查询收货人信息",
                "data": {"found": False, "order_sn": ""}}
    from server.services.dxm_order_service import DxmOrderService
    try:
        info = DxmOrderService.lookup_receiver_info(order_sn)
    except Exception as exc:      # noqa: BLE001
        return {"code": 1, "msg": f"获取收货人信息失败: {str(exc)[:160]}",
                "data": {"found": False, "order_sn": order_sn}}
    if not info.get("found"):
        return {"code": 1, "msg": info.get("message") or "店小秘未找到该订单", "data": info}
    return {"code": 0, "msg": "success", "data": info}


@router.post("/orders/{order_id}/dxm-submit",
             summary="提交店小秘: 收货地址城市→报关信息→物流(CH1/自动获取)→审核→申请运单号→移入待打单 (NDJSON 进度流)")
def submit_order_dxm(order_id: int, payload: dict = Body(default={}),
                     user: dict = EDIT_DEP):
    from fastapi.responses import StreamingResponse

    from server.database import get_db_connection
    from server.services.dxm_submit_service import iter_order_dxm_submit

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT id FROM fm_orders WHERE id = ?", (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="订单不存在")
    payload = payload or {}
    city = str(payload.get("city") or "").strip()
    weight = str(payload.get("product_weight_g") or "").strip()
    customs = str(payload.get("customs_amount_usd") or "").strip()
    start_step = payload.get("start_step")
    if start_step is None or str(start_step).strip() == "":
        start_step = None
    else:
        try:
            start_step = int(start_step)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="start_step 需为 1~8 的整数")
        if start_step < 1 or start_step > 8:
            raise HTTPException(status_code=400, detail="start_step 需为 1~8 的整数")

    def _gen():
        for evt in iter_order_dxm_submit(order_id, city, weight, customs,
                                         start_step=start_step):
            yield json.dumps(evt, ensure_ascii=False) + "\n"

    return StreamingResponse(
        _gen(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/orders/{order_id}/ship", summary="发货: 调店小秘 shipGoods 并核验发货成功, 更新本地已发货并消除倒计时")
def ship_order(order_id: int, payload: dict = Body(default={}), user: dict = EDIT_DEP):
    from server.database import get_db_connection
    from server.services.dxm_submit_service import ship_order_via_dxm

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT id FROM fm_orders WHERE id = ?", (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="订单不存在")
    try:
        data = ship_order_via_dxm(order_id)
    except HTTPException:
        raise
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:300])
    return {"code": 0, "msg": "发货成功，订单已更新为已发货", "data": data}


@router.get("/auto-ship/status", summary="每日自动发货任务状态 (默认每天 20:30 执行)")
def auto_ship_status(user: dict = READ_DEP):
    from server.services.auto_ship_service import AutoShipService
    return {"code": 0, "msg": "success", "data": AutoShipService.get_status()}


@router.post("/auto-ship/config", summary="保存每日自动发货配置 (开关/执行时间/剩余小时阈值)")
def auto_ship_save_config(payload: dict = Body(default={}), user: dict = EDIT_DEP):
    from server.services.auto_ship_service import AutoShipService
    try:
        data = AutoShipService.save_config(payload or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "msg": "自动发货配置已保存", "data": data}


@router.get("/auto-ship/logs", summary="每日自动发货执行日志 (每次执行汇总 + 每单结果)")
def auto_ship_logs(limit: int = Query(100, ge=1, le=500), user: dict = READ_DEP):
    from server.services.auto_ship_service import AutoShipService
    return {"code": 0, "msg": "success", "data": {
        "running": AutoShipService.get_status().get("running"),
        "runs": AutoShipService.recent_runs(min(limit, 200)),
        "logs": AutoShipService.recent_logs(limit),
    }}


@router.post("/orders/{order_id}/dxm-submit-step", summary="记录「保存并提交DXM」第 8 步保存订单结果")
def record_order_dxm_submit_step(order_id: int, payload: dict = Body(default={}),
                                 user: dict = EDIT_DEP):
    from server.database import get_db_connection
    from server.services.dxm_submit_service import record_submit_step

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT id FROM fm_orders WHERE id = ?", (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="订单不存在")
    payload = payload or {}
    try:
        data = record_submit_step(order_id, int(payload.get("step", 8)),
                                  str(payload.get("status") or "success"),
                                  str(payload.get("message") or ""))
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)[:300])
    if data:
        data.pop("steps_json", None)
    return {"code": 0, "msg": "success", "data": data}


@router.get("/orders/{order_id}/dxm-submit-log", summary="最近一次「提交店小秘」执行步骤记录")
def get_order_dxm_submit_log(order_id: int, user: dict = READ_DEP):
    from server.database import get_db_connection
    from server.services.dxm_submit_service import get_submit_run

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT id FROM fm_orders WHERE id = ?", (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="订单不存在")
    run = get_submit_run(order_id)
    if run:
        run.pop("steps_json", None)
    return {"code": 0, "msg": "success", "data": run}


@router.post("/orders/{order_id}/materials", summary="统一上传订单素材 (先暂存后一次性提交解析落库)")
def batch_upload_materials(order_id: int,
                           manifest: str = Form(..., description="素材清单 JSON 数组"),
                           files: List[UploadFile] = File(...),
                           user: dict = EDIT_DEP):
    try:
        items = json.loads(manifest)
    except ValueError:
        raise HTTPException(status_code=400, detail="素材清单格式错误")
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="素材清单必须是数组")
    data = FulfillmentService.batch_upload_materials(
        order_id, items, files, username=user.get("username", ""))
    msg = f"已处理 {data['total']} 个素材：成功 {data['success']} 个"
    if data["failed"]:
        msg += f"，失败 {data['failed']} 个"
    return {"code": 0, "msg": msg, "data": data}


# ═══════════════════════ 包裹 ═══════════════════════

@router.get("/packages", summary="包裹列表 (含关联订单与资料)")
def list_packages(keyword: str = Query("", max_length=120),
                  include_closed: bool = Query(False, description="是否包含已关闭包裹 (默认排除)"),
                  page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                  user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.list_packages(
        keyword, page, page_size, include_closed=include_closed)}


@router.post("/packages/{package_id}/link-orders", summary="包裹补充关联多个订单 (合单)")
def link_package_orders(package_id: int, payload: LinkOrdersSchema, user: dict = EDIT_DEP):
    return {"code": 0, "msg": "包裹关联已更新",
            "data": FulfillmentService.link_package_orders(package_id, payload.order_ids)}


@router.delete("/packages/{package_id}/orders/{order_id}", summary="解除包裹与订单关联")
def unlink_package_order(package_id: int, order_id: int, user: dict = EDIT_DEP):
    return {"code": 0, "msg": "已解除包裹关联",
            "data": FulfillmentService.unlink_package_order(package_id, order_id)}


# ═══════════════════════ 国内采购单 ═══════════════════════

@router.get("/purchase-orders", summary="国内采购单列表")
def list_purchase_orders(keyword: str = Query("", max_length=120),
                         page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                         user: dict = READ_DEP):
    return {"code": 0, "msg": "success",
            "data": FulfillmentService.list_purchase_orders(keyword, page, page_size)}


@router.get("/purchase-orders/{po_id}", summary="采购单详情")
def get_purchase_order(po_id: int, user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.get_purchase_order(po_id)}


@router.post("/purchase-orders", summary="新建采购单")
def create_purchase_order(payload: PurchaseOrderSchema, user: dict = EDIT_DEP):
    data = FulfillmentService.create_purchase_order(payload.dict(), username=user.get("username", ""))
    return {"code": 0, "msg": "采购单已创建", "data": data}


@router.put("/purchase-orders/{po_id}", summary="编辑采购单")
def update_purchase_order(po_id: int, payload: PurchaseOrderUpdateSchema, user: dict = EDIT_DEP):
    data = FulfillmentService.update_purchase_order(
        po_id, {k: v for k, v in payload.dict().items() if v is not None})
    return {"code": 0, "msg": "采购单已更新", "data": data}


@router.delete("/purchase-orders/{po_id}", summary="删除采购单 (需删除权限)")
def delete_purchase_order(po_id: int, user: dict = DELETE_DEP):
    return {"code": 0, "msg": "采购单已删除", "data": FulfillmentService.delete_purchase_order(po_id)}


@router.post("/purchase-orders/{po_id}/link-orders", summary="采购单关联多个亚马逊订单")
def link_purchase_orders(po_id: int, payload: LinkOrdersSchema, user: dict = EDIT_DEP):
    return {"code": 0, "msg": "关联已更新",
            "data": FulfillmentService.link_purchase_orders(po_id, payload.order_ids)}


@router.delete("/purchase-orders/{po_id}/orders/{order_id}", summary="解除采购单与订单关联")
def unlink_purchase_order(po_id: int, order_id: int, user: dict = EDIT_DEP):
    return {"code": 0, "msg": "已解除关联",
            "data": FulfillmentService.unlink_purchase_order(po_id, order_id)}


@router.post("/purchase-orders/import", summary="上传采购单截图并自动结构化建档")
def import_purchase_order(file: UploadFile = File(...),
                          order_id: int = Form(0),
                          user: dict = EDIT_DEP):
    data = FulfillmentService.import_purchase_order(
        file, order_id=order_id, username=user.get("username", ""))
    msg = "采购单已自动建档"
    if data.get("warnings"):
        msg += "；" + "；".join(data["warnings"])
    return {"code": 0, "msg": msg, "data": data}


@router.post("/purchase-orders/{po_id}/documents", summary="上传采购单截图/转账凭证并自动解析")
def upload_purchase_document(po_id: int,
                             category: str = Form(...),
                             file: UploadFile = File(...),
                             auto_parse: bool = Form(True),
                             user: dict = EDIT_DEP):
    data = FulfillmentService.add_purchase_document(
        po_id, category, file, username=user.get("username", ""), auto_parse=auto_parse)
    msg = "资料已上传"
    if data.get("warnings"):
        msg += "；" + "；".join(data["warnings"])
    return {"code": 0, "msg": msg, "data": data}


# ═══════════════════════ 清关报税 ═══════════════════════

@router.get("/tax-certs", summary="清关报税列表")
def list_tax_certs(keyword: str = Query("", max_length=120),
                   page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                   user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.list_tax_certs(keyword, page, page_size)}


@router.get("/tax-certs/{cert_id}", summary="清关报税详情")
def get_tax_cert(cert_id: int, user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.get_tax_cert(cert_id)}


@router.post("/tax-certs", summary="新建清关报税 (可选关联订单)")
def create_tax_cert(payload: TaxCertSchema, user: dict = EDIT_DEP):
    data = FulfillmentService.create_tax_cert(payload.dict(), username=user.get("username", ""))
    return {"code": 0, "msg": "清关报税已创建", "data": data}


@router.put("/tax-certs/{cert_id}", summary="编辑清关报税")
def update_tax_cert(cert_id: int, payload: TaxCertSchema, user: dict = EDIT_DEP):
    data = FulfillmentService.update_tax_cert(cert_id, payload.dict())
    return {"code": 0, "msg": "清关报税已更新", "data": data}


@router.delete("/tax-certs/{cert_id}", summary="删除清关报税 (需删除权限)")
def delete_tax_cert(cert_id: int, user: dict = DELETE_DEP):
    return {"code": 0, "msg": "清关报税已删除", "data": FulfillmentService.delete_tax_cert(cert_id)}


@router.post("/tax-certs/{cert_id}/documents", summary="上传清关报税文件")
def upload_tax_cert_document(cert_id: int, file: UploadFile = File(...),
                             note: str = Form(""), user: dict = EDIT_DEP):
    doc = FulfillmentDocService.save_upload(
        "tax_cert", cert_id, "tax_cert", file,
        username=user.get("username", ""), note=note)
    return {"code": 0, "msg": "文件已上传", "data": doc}


# ═══════════════════════ 发票 ═══════════════════════

@router.get("/invoices", summary="发票列表 (含明细与关联对象)")
def list_invoices(keyword: str = Query("", max_length=120),
                  parse_status: str = Query("", max_length=20),
                  page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=500),
                  user: dict = READ_DEP):
    return {"code": 0, "msg": "success",
            "data": FulfillmentService.list_invoices(keyword, parse_status, page, page_size)}


@router.get("/invoices/{invoice_id}", summary="发票详情")
def get_invoice(invoice_id: int, user: dict = READ_DEP):
    return {"code": 0, "msg": "success", "data": FulfillmentService.get_invoice(invoice_id)}


@router.post("/invoices", summary="上传发票并自动解析/关联")
def upload_invoice(file: UploadFile = File(...),
                   owner_type: str = Form(""),
                   owner_id: int = Form(0),
                   invoice_kind: str = Form(""),
                   auto_parse: bool = Form(True),
                   user: dict = EDIT_DEP):
    data = FulfillmentService.create_invoice(
        file, owner_type=owner_type.strip(), owner_id=owner_id,
        invoice_kind=invoice_kind, username=user.get("username", ""), auto_parse=auto_parse)
    msg = "发票已保存"
    if data.get("duplicate"):
        msg = "发票文件已存在，已复用"
    if data.get("warnings"):
        msg += "；" + "；".join(data["warnings"])
    return {"code": 0, "msg": msg, "data": data}


@router.put("/invoices/{invoice_id}", summary="人工修正发票信息")
def update_invoice(invoice_id: int, payload: InvoiceUpdateSchema, user: dict = EDIT_DEP):
    data = FulfillmentService.update_invoice(
        invoice_id, {k: v for k, v in payload.dict().items() if v is not None})
    return {"code": 0, "msg": "发票已更新", "data": data}


@router.post("/invoices/{invoice_id}/reparse", summary="重新解析发票 (需解析权限)")
def reparse_invoice(invoice_id: int, user: dict = PARSE_DEP):
    data = FulfillmentService.reparse_invoice(invoice_id, username=user.get("username", ""))
    return {"code": 0, "msg": "发票已重新解析", "data": data}


@router.delete("/invoices/{invoice_id}", summary="删除发票 (需删除权限)")
def delete_invoice(invoice_id: int, user: dict = DELETE_DEP):
    return {"code": 0, "msg": "发票已删除", "data": FulfillmentService.delete_invoice(invoice_id)}


@router.post("/invoices/{invoice_id}/links", summary="发票追加关联订单/包裹/采购单")
def add_invoice_link(invoice_id: int, payload: InvoiceLinkSchema, user: dict = EDIT_DEP):
    data = FulfillmentService.add_invoice_link(
        invoice_id, payload.owner_type, payload.owner_id, payload.allocated_amount,
        owner_key=payload.owner_key)
    return {"code": 0, "msg": "关联已添加", "data": data}


@router.delete("/invoices/{invoice_id}/links", summary="解除发票关联")
def remove_invoice_link(invoice_id: int, owner_type: str = Query(...),
                        owner_id: int = Query(...), user: dict = EDIT_DEP):
    data = FulfillmentService.remove_invoice_link(invoice_id, owner_type, owner_id)
    return {"code": 0, "msg": "关联已解除", "data": data}


# ═══════════════════════ 通用附件 ═══════════════════════

@router.get("/documents", summary="履约资料列表")
def list_documents(owner_type: str = Query(...), owner_id: int = Query(...),
                   category: str = Query(""), user: dict = READ_DEP):
    data = FulfillmentDocService.list_docs(owner_type, owner_id, category)
    return {"code": 0, "msg": "success", "data": data}


@router.post("/documents", summary="上传履约资料 (发货单/签收单/其他, 支持多文件)")
def upload_documents(owner_type: str = Form(...), owner_id: int = Form(...),
                     category: str = Form(...), note: str = Form(""),
                     files: List[UploadFile] = File(...), user: dict = EDIT_DEP):
    saved = [
        FulfillmentDocService.save_upload(owner_type, owner_id, category, f,
                                          username=user.get("username", ""), note=note)
        for f in files
    ]
    return {"code": 0, "msg": f"已上传 {len(saved)} 个文件", "data": saved}


@router.delete("/documents/{doc_id}", summary="删除履约资料 (需删除权限)")
def delete_document(doc_id: int, user: dict = DELETE_DEP):
    doc = FulfillmentDocService.get_doc(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="资料不存在")
    data = FulfillmentDocService.delete_doc(doc_id)
    # 采购单最后一素材被删掉后, 空壳采购单同步清理
    removed = False
    if doc.get("owner_type") == "purchase_order":
        removed = FulfillmentService.cleanup_purchase_order_if_empty(int(doc["owner_id"]))
    return {"code": 0, "msg": "资料已删除" + ("，对应采购单已一并删除" if removed else ""),
            "data": data}


@router.get("/documents/{doc_id}/download", summary="下载履约资料")
def download_document(doc_id: int, user: dict = READ_DEP):
    doc = FulfillmentDocService.get_doc(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文件不存在")
    path = FulfillmentDocService.get_doc_path(doc)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="文件已丢失")
    return FileResponse(path, filename=doc.get("file_name") or "file",
                        media_type=doc.get("mime_type") or None)
