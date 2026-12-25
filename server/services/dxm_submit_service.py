"""履约订单 → 店小秘 串行提交流程

按固定顺序逐接口调用店小秘 (上一个成功才执行下一个):
1. 填写收货地址（城市）
2. 填写报关信息（中文名 / 英文名 / 申报金额 / 申报重量）
3. 填写物流信息（获取方式 自动获取 + 物流方式默认 CH1日本佐川小包）
4. 审核
5. 申请运单号
6. 移入待打单

以 NDJSON 事件流返回进度，前端弹框实时展示。
每个步骤的数据均从本单在店小秘的详情 (list.json + detail.json) 与本地补录数据解析。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote

import requests

from server.database import get_db_connection
from server.services.dxm_order_service import (
    DXM_DETAIL_URL,
    DXM_LIST_URL,
    _LIST_POST_TPL,
    DxmOrderService,
    _cookie_accounts,
    _load_cookie,
)

DXM_BASE = "https://www.dianxiaomi.com"
URL_ADDR_UPDATE = DXM_BASE + "/api/dxmPackageAddr/update.json"
URL_CUSTOMS_UPDATE = DXM_BASE + "/api/customsForm/updateCustomForm.json"
URL_UPLOAD_TRACK = DXM_BASE + "/api/package/uploadTrackNum.json"
URL_AUDIT = DXM_BASE + "/api/package/audit.json"
URL_MOVE_PROCESSED = DXM_BASE + "/api/package/moveProcessed.json"
URL_MOVE_ALLOCATED = DXM_BASE + "/api/package/moveAllocated.json"
URL_COMM_SEARCH = DXM_BASE + "/api/package/commSearchList.json"

# 默认物流方式: 义乌初岛-CH1日本佐川小包(CH) (实测 authId)
DEFAULT_CH1_AUTH_ID = "220114593250234742"
# 相邻两步之间的间隔秒数 (每个步骤完成后等待 3s 再执行下一步)
STEP_INTERVAL_SECONDS = 3.0
DEFAULT_AGENT_NAME_TYPE = "797"
_PLACEHOLDER_NAMES = {"", "1", "0", "null", "none", "None"}


def _ev_step(index: int, status: str, message: str = "", **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"type": "step", "index": index, "status": status, "message": message}
    out.update(extra)
    return out


def _num_str(raw: Any) -> str:
    """数字字符串规范化: '6000.0' → '6000', '1.50' → '1.5'"""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return ""
    try:
        f = float(s)
    except (TypeError, ValueError):
        return s
    if f.is_integer():
        return str(int(f))
    return ("%.6f" % f).rstrip("0").rstrip(".")


class _DxmClient:
    """直连店小秘 (Cookie + form-urlencoded), 登录态失效自动重读/换账号重试一次"""

    def __init__(self) -> None:
        self.accounts: List[Dict[str, str]] = _cookie_accounts()
        self.idx = 0
        self.cookie = ""
        self.ua = ""
        ck, ua = _load_cookie(force=True)
        if ck:
            self.cookie, self.ua = ck, ua or ""
        if not self.cookie and self.accounts:
            self.cookie = self.accounts[0].get("cookie") or ""
            self.ua = self.accounts[0].get("ua") or ""

    def _next_account(self) -> bool:
        if self.accounts and self.idx + 1 < len(self.accounts):
            self.idx += 1
            self.cookie = self.accounts[self.idx].get("cookie") or ""
            self.ua = self.accounts[self.idx].get("ua") or ""
            return True
        return False

    def call(self, url: str, data: Any) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for attempt in range(3):
            if not self.cookie:
                ck, ua = _load_cookie(force=True)
                if ck:
                    self.cookie, self.ua = ck, ua or ""
            if not self.cookie:
                raise RuntimeError("未取到店小秘登录 cookie，请先在店小秘登录一次")
            body: Optional[Dict[str, Any]] = None
            try:
                resp = requests.post(
                    url, data=data,
                    headers=DxmOrderService._http_headers(self.cookie, self.ua),
                    timeout=25)
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                body = resp.json()
            except Exception as exc:      # noqa: BLE001
                last_err = RuntimeError(f"店小秘请求失败: {str(exc)[:140]}")
            if body is not None:
                if body.get("code") == 0:
                    return body
                msg = str(body.get("msg") or "").strip()
                code = body.get("code")
                if not (code == 2001 or "验证" in msg or "登录" in msg or "失效" in msg):
                    raise RuntimeError(msg or f"店小秘返回失败 code={code}")
                last_err = RuntimeError(msg or f"店小秘登录态失效 code={code}")
            if attempt == 0:
                ck, ua = _load_cookie(force=True)
                if ck:
                    self.cookie, self.ua = ck, ua or ""
                    continue
            if self._next_account():
                continue
            break
        raise last_err or RuntimeError("店小秘接口调用失败")


def _load_local_order(order_id: int) -> Dict[str, Any]:
    conn = get_db_connection()
    try:
        row = conn.execute("""
            SELECT o.id, o.order_sn, o.source_row_id,
                   IFNULL(m.product_label, '') AS product_label,
                   IFNULL(m.product_label_short, '') AS product_label_short
            FROM fm_orders o
            LEFT JOIN miaoshou_orders m ON m.id = o.source_row_id
            WHERE o.id = ?
        """, (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        raise RuntimeError("订单不存在")
    return dict(row)


def _load_dxm_context(client: _DxmClient, order_sn: str) -> Dict[str, Any]:
    """按订单号取店小秘列表行 (packageId/地址) + detail.json (报关/物流/商品)"""
    tpl = _LIST_POST_TPL.format(page=1, timeout=0)
    tpl = tpl.replace("isSearch=0", "isSearch=1")
    tpl = tpl.replace("&orderId=&", f"&orderId={quote(order_sn)}&")
    body = client.call(DXM_LIST_URL, tpl)
    lst = ((body.get("data") or {}).get("page") or {}).get("list") or []
    if not lst:
        raise RuntimeError(f"店小秘未找到该订单 ({order_sn})")
    item = lst[0] or {}
    pid = str(item.get("id") or "").strip()
    if not pid:
        raise RuntimeError("店小秘订单缺少 packageId")
    detail_body = client.call(DXM_DETAIL_URL, f"packageId={pid}&history=")
    detail = detail_body.get("data") or {}
    return {"item": item, "detail": detail, "package_id": pid}


def _valid_name(raw: Any) -> str:
    s = str(raw if raw is not None else "").strip()
    return "" if s in _PLACEHOLDER_NAMES else s


def _online_labels_for_products(products: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """取本单商品标识的中文与英文翻译 (在线产品库 online_products → translations)"""
    skus: List[str] = []
    for p in products or []:
        for k in ("productSubSku", "productDisplaySku", "productSku"):
            sku = str(p.get(k) or "").strip()
            if sku:
                skus.append(sku)
    lmap: Dict[str, Dict[str, str]] = {}
    if skus:
        try:
            from server.services.online_product_service import OnlineProductService
            lmap = OnlineProductService.labels_for_skus(skus) or {}
        except Exception:      # noqa: BLE001
            lmap = {}
    out: List[Dict[str, str]] = []
    for p in products or []:
        zh = en = ""
        for k in ("productSubSku", "productDisplaySku", "productSku"):
            sku = str(p.get(k) or "").strip()
            if not sku:
                continue
            lb = lmap.get(sku) or {}
            if not zh:
                zh = str(lb.get("zh") or "").strip()
            if not en:
                en = str(lb.get("en") or "").strip()
            if zh and en:
                break
        out.append({"zh": zh, "en": en})
    return out


def _resolve_ch1_auth_id(client: _DxmClient, detail: Dict[str, Any], item: Dict[str, Any]) -> str:
    """解析物流方式 CH1日本佐川小包 的 authId: 先看本单当前渠道, 再查账号渠道列表, 最后用实测默认 id"""
    for ap in (detail.get("apAuth") or {}, (detail.get("parentOrder") or {}).get("apAuth") or {}):
        if str(ap.get("smtServiceKey") or "").upper() == "CH1" and ap.get("id"):
            return str(ap["id"])
    try:
        data = (client.call(
            URL_COMM_SEARCH,
            "isOversea=-1&commitPlatform=&state=&isVoided=0&prefixCount=200"
            "&newVersion=0&history=&isBatch=0&isFree=0").get("data") or {})
        raw = data.get("authList")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:      # noqa: BLE001
                raw = []
        for a in raw or []:
            if not isinstance(a, dict):
                continue
            pn = str(a.get("providerName") or "")
            if "CH1" in pn and ("佐川" in pn or "日本" in pn):
                if a.get("id"):
                    return str(a["id"])
    except Exception:      # noqa: BLE001
        pass
    return DEFAULT_CH1_AUTH_ID


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_submit_run(order_id: int) -> Optional[Dict[str, Any]]:
    """读取订单最近一次「提交店小秘」执行记录 (steps 已解析为 dict)"""
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM fm_dxm_submit_runs WHERE order_id = ?",
                           (int(order_id),)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        steps = json.loads(d.get("steps_json") or "{}")
    except Exception:      # noqa: BLE001
        steps = {}
    d["steps"] = steps if isinstance(steps, dict) else {}
    return d


def _save_submit_run(order_id: int, order_sn: str, status: str, failed_step: int,
                     steps: Dict[str, Any], error_message: str = "",
                     started_at: str = "") -> None:
    now = _now()
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO fm_dxm_submit_runs
                (order_id, order_sn, status, failed_step, steps_json, error_message, started_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_id) DO UPDATE SET
                order_sn = excluded.order_sn,
                status = excluded.status,
                failed_step = excluded.failed_step,
                steps_json = excluded.steps_json,
                error_message = excluded.error_message,
                updated_at = excluded.updated_at
        """, (int(order_id), order_sn, status, int(failed_step or 0),
              json.dumps(steps, ensure_ascii=False), error_message or "",
              started_at or now, now))
        conn.commit()
    finally:
        conn.close()


def iter_order_dxm_submit(order_id: int, city: str = "", product_weight_g: str = "",
                          customs_amount_usd: str = "",
                          start_step: Optional[int] = None) -> Iterator[Dict[str, Any]]:
    """生成 NDJSON 事件: init(含上次步骤记录) → 逐步骤 running/success/error → done。
    记录每步结果到 fm_dxm_submit_runs。
    start_step: None=按记录自动从首个未成功步骤续跑; 1=从头开始; 2~6=从指定步骤开始; 7=仅继续保存订单。"""
    step = 1
    order_sn = ""
    states_db: Dict[str, Dict[str, Any]] = {}
    started_at = ""
    mark_enabled = False

    def _mark(idx: int, status: str, message: str,
              overall: str = "running", failed_step: int = 0, err: str = "") -> None:
        if not mark_enabled:
            return
        states_db[str(idx)] = {"status": status, "message": message, "updated_at": _now()}
        _save_submit_run(order_id, order_sn, overall, failed_step, states_db, err, started_at)

    try:
        local = _load_local_order(order_id)
        order_sn = str(local.get("order_sn") or "").strip()
        if not order_sn:
            raise RuntimeError("订单缺少平台订单号，无法提交店小秘")
        label_cn = (str(local.get("product_label_short") or "").strip()
                    or str(local.get("product_label") or "").strip())

        # ── 读取上次执行记录, 计算默认续跑步骤(首个未成功步骤) ──
        run = get_submit_run(order_id) or {}
        raw_steps = run.get("steps") or {}
        prev_steps: Dict[str, Dict[str, str]] = {}
        for i in range(1, 7):
            st = raw_steps.get(str(i))
            if isinstance(st, dict) and st.get("status"):
                prev_steps[str(i)] = {"status": str(st.get("status") or ""),
                                      "message": str(st.get("message") or "")}
        auto_start = 1
        for i in range(1, 7):
            if (prev_steps.get(str(i)) or {}).get("status") != "success":
                auto_start = i
                break
        else:
            auto_start = 7
        explicit = start_step is not None
        if explicit:
            try:
                req_step = int(start_step)
            except (TypeError, ValueError):
                raise RuntimeError("无效的开始步骤")
            if req_step < 1 or req_step > 7:
                raise RuntimeError("无效的开始步骤")
            # 不允许跳过前面未成功的步骤: 指定步骤晚于首个未成功步骤时收敛到首个未成功步骤
            start_step = req_step if req_step <= auto_start else auto_start
        else:
            start_step = auto_start
        started_at = (_now() if explicit and start_step == 1
                      else (str(run.get("started_at") or "") or _now()))

        # 6 步均已成功: 不再调用店小秘, 直接通知前端继续保存订单
        if start_step > 6:
            yield {"type": "init", "resumed": True, "start_step": 7,
                   "steps": {str(i): prev_steps.get(str(i), {"status": "success", "message": ""})
                             for i in range(1, 7)}}
            yield {"type": "done", "ok": True,
                   "data": {"order_id": int(order_id), "order_sn": order_sn,
                            "already_done": True}}
            return

        init_steps: Dict[str, Dict[str, str]] = {}
        for i in range(1, 7):
            if i < start_step:
                init_steps[str(i)] = dict(prev_steps.get(str(i)) or {"status": "success", "message": ""})
            else:
                init_steps[str(i)] = {"status": "pending", "message": ""}
        if explicit:
            resumed = start_step > 1
        else:
            resumed = start_step > 1 or any(
                (prev_steps.get(str(i)) or {}).get("status") in ("error", "running")
                for i in range(1, 7))
        states_db = {str(i): {"status": init_steps[str(i)]["status"],
                              "message": init_steps[str(i)]["message"]} for i in range(1, 7)}
        mark_enabled = True
        _save_submit_run(order_id, order_sn, "running", 0, states_db, "", started_at)
        yield {"type": "init", "resumed": resumed, "start_step": start_step, "steps": init_steps}

        # 先读本单在店小秘的数据 (列表行 + 详情)
        step = start_step
        r_msg = ("从第 %d 步继续执行，读取店小秘订单信息…" % start_step) if resumed else "读取店小秘订单信息…"
        yield _ev_step(step, "running", r_msg)
        _mark(step, "running", r_msg)
        client = _DxmClient()
        ctx = _load_dxm_context(client, order_sn)
        item, detail, pid = ctx["item"], ctx["detail"], ctx["package_id"]
        city_val = ""
        submitted_weight = ""
        submitted_amount = ""
        auth_id = ""

        # ── 1. 收货地址: 只填写城市 ──
        if start_step <= 1:
            step = 1
            yield _ev_step(1, "running", "填写收货地址城市…")
            _mark(1, "running", "填写收货地址城市…")
            addr = DxmOrderService._parse_package_addr(item)
            if not addr:
                addr = detail.get("address") or {}
            elif detail.get("address"):
                merged = dict(detail.get("address") or {})
                merged.update({k: v for k, v in addr.items() if v not in (None, "")})
                addr = merged
            cur_city = str(addr.get("city") or "").strip()
            city_val = str(city or "").strip() or cur_city or DxmOrderService._city_from_address(
                str(addr.get("detailAddress") or ""), str(addr.get("province") or ""))
            if not city_val:
                raise RuntimeError("城市为空，无法填写收货地址")
            m1 = f"填写收货地址城市：{city_val}"
            yield _ev_step(1, "running", m1)
            _mark(1, "running", m1)
            client.call(URL_ADDR_UPDATE, {
                "packageId": pid,
                "zip": addr.get("zip") or "",
                "phone": addr.get("phoneNumber") or "",
                "country": addr.get("country") or "",
                "province": addr.get("province") or "",
                "city": city_val,
                "contact": addr.get("contactPerson") or "",
                "mobile": addr.get("mobile") or "",
                "detailAddr": addr.get("detailAddress") or "",
                "address2": addr.get("address2") or "",
                "companyName": addr.get("companyName") or "",
                "apartmentNumber": addr.get("apartmentNumber") or "",
                "taxNumber": addr.get("taxNumber") or "",
                "district": addr.get("district") or "",
                "shortAddress": addr.get("shortAddress") or "",
            })
            m1_ok = f"收货地址已填写城市「{city_val}」"
            _mark(1, "success", m1_ok)
            yield _ev_step(1, "success", m1_ok)
            time.sleep(STEP_INTERVAL_SECONDS)

        # ── 2. 报关信息: 中文名称 / 英文名称 / 申报金额 / 申报重量 ──
        if start_step <= 2:
            step = 2
            yield _ev_step(2, "running", "填写报关信息（中文名称 / 英文名称 / 申报金额 / 申报重量）…")
            _mark(2, "running", "填写报关信息（中文名称 / 英文名称 / 申报金额 / 申报重量）…")
            products = detail.get("productList") or []
            if not products:
                raise RuntimeError("店小秘订单缺少商品明细，无法填写报关信息")
            online_labels = _online_labels_for_products(products)
            updated_names: List[str] = []
            for _pi, p in enumerate(products):
                cf = p.get("customsForm") or {}
                # 报关中文/英文名称: 取本单商品标识的中文与英文翻译 (在线产品库); 缺失再兜底店小秘原值/本地标识
                olab = online_labels[_pi] if _pi < len(online_labels) else {}
                name_ch = (str(olab.get("zh") or "").strip()
                           or _valid_name(cf.get("nameCh")) or label_cn)
                name_en = (str(olab.get("en") or "").strip()
                           or _valid_name(cf.get("nameEn")))
                if not name_ch:
                    raise RuntimeError(f"商品 {p.get('productSku') or ''} 缺少中文名称（商品标识中文）")
                if not name_en:
                    raise RuntimeError(
                        f"商品 {p.get('productSku') or ''} 缺少英文名称（未找到商品标识的英文翻译）")
                w_raw = str(product_weight_g or "").strip() or str(cf.get("weight") or "").strip()
                d_raw = str(customs_amount_usd or "").strip() or str(cf.get("declaredValue") or "").strip()
                try:
                    w_val = float(w_raw)
                except (TypeError, ValueError):
                    raise RuntimeError("申报重量需为数字（g）")
                try:
                    d_val = float(d_raw)
                except (TypeError, ValueError):
                    raise RuntimeError("申报金额需为数字（USD）")
                if w_val <= 0:
                    raise RuntimeError("缺少申报重量（请填写补录弹窗的商品重量 g）")
                if d_val <= 0:
                    raise RuntimeError("缺少申报金额（请填写补录弹窗的报关金额 USD）")
                w_s, d_s = _num_str(w_raw), _num_str(d_raw)
                sub_sku = str(cf.get("subSku") or p.get("productSubSku") or p.get("productDisplaySku") or "").strip()
                display_sku = str(cf.get("displaySku") or p.get("productDisplaySku") or sub_sku).strip()
                payload = {
                    "orderId": pid,
                    "sku": str(cf.get("sku") or p.get("productSku") or "").strip(),
                    "subSku": sub_sku,
                    "displaySku": display_sku,
                    "nameCh": name_ch,
                    "nameEn": name_en,
                    "weight": w_s,
                    "declaredValue": d_s,
                    "exportDeclaredValue": "" if cf.get("exportDeclaredValue") is None else str(cf.get("exportDeclaredValue")),
                    "isAddProduct": "0",
                    "material": str(cf.get("material") or ""),
                    "purpose": str(cf.get("purpose") or ""),
                    "hsCode": str(cf.get("hsCode") or ""),
                    "inHsCode": str(cf.get("inHsCode") or ""),
                    "mid": str(cf.get("mid") or ""),
                    "cpscTemplateId": str(cf.get("cpscTemplateId") or ""),
                    "cpscTemplateName": str(cf.get("cpscTemplateName") or ""),
                    "mpid": str(cf.get("mpid") or ""),
                    "nspid": str(cf.get("nspid") or ""),
                    "spid": str(cf.get("spid") or ""),
                    "isBattery": "1" if int(cf.get("isBattery") or 0) else "0",
                    "isAneroidMarkup": "1" if int(cf.get("isAneroidMarkup") or 0) else "0",
                    "isSpecialGoods": "1" if int(cf.get("isSpecialGoods") or 0) else "0",
                }
                client.call(URL_CUSTOMS_UPDATE, payload)
                updated_names.append(f"{name_ch}/{name_en}")
                submitted_weight, submitted_amount = w_s, d_s
            m2_ok = f"报关信息已填写：{'、'.join(updated_names)}，申报金额 {submitted_amount} USD，申报重量 {submitted_weight} g"
            _mark(2, "success", m2_ok)
            yield _ev_step(2, "success", m2_ok)
            time.sleep(STEP_INTERVAL_SECONDS)

        # ── 3. 物流信息: 自动获取 + 默认 CH1日本佐川小包 ──
        if start_step <= 3:
            step = 3
            yield _ev_step(3, "running", "填写物流信息（获取方式：自动获取 / 物流方式：CH1日本佐川小包）…")
            _mark(3, "running", "填写物流信息（自动获取 / CH1日本佐川小包）…")
            auth_id = _resolve_ch1_auth_id(client, detail, item)
            agent_name_type = str((detail.get("agent") or {}).get("agentNameType")
                                  or item.get("agentNameType") or DEFAULT_AGENT_NAME_TYPE)
            client.call(URL_UPLOAD_TRACK, {
                "authId": auth_id,
                "packageId": pid,
                "expressName": "",
                "trackNum": "",
                "expressTrack": "",
                "length": "",
                "width": "",
                "height": "",
                "lengthUnit": "",
                "weight": "",
                "weightUnit": "",
                "warehouseId": "",
                "warehouseName": "",
                "isHomeAddr": "0",
                "agentNameType": agent_name_type or DEFAULT_AGENT_NAME_TYPE,
                "wishCountry": "",
                "codAmount": "",
                "pack": "0",
                "fProductCode": "",
                "fProductCodeName": "",
                "agentPackageCount": "1",
                "currencyCode": "",
                "invoiceKey": "",
                "goodsCurrency": "CNY",
            })
            m3_ok = "物流信息已填写：获取方式 自动获取，物流方式 CH1日本佐川小包(CH)"
            _mark(3, "success", m3_ok)
            yield _ev_step(3, "success", m3_ok)
            time.sleep(STEP_INTERVAL_SECONDS)

        # ── 4. 审核 ──
        if start_step <= 4:
            step = 4
            yield _ev_step(4, "running", "审核订单…")
            _mark(4, "running", "审核订单…")
            client.call(URL_AUDIT, {"packageId": pid})
            _mark(4, "success", "审核成功")
            yield _ev_step(4, "success", "审核成功")
            time.sleep(STEP_INTERVAL_SECONDS)

        # ── 5. 申请运单号 ──
        if start_step <= 5:
            step = 5
            yield _ev_step(5, "running", "申请运单号…")
            _mark(5, "running", "申请运单号…")
            client.call(URL_MOVE_PROCESSED, {"packageId": pid})
            _mark(5, "success", "申请运单号成功")
            yield _ev_step(5, "success", "申请运单号成功")
            time.sleep(STEP_INTERVAL_SECONDS)

        # ── 6. 移入待打单 ──
        if start_step <= 6:
            step = 6
            yield _ev_step(6, "running", "移入待打单…")
            _mark(6, "running", "移入待打单…")
            client.call(URL_MOVE_ALLOCATED, {"packageId": pid})
            _mark(6, "success", "已移入待打单（有货）", overall="success", failed_step=0, err="")
            yield _ev_step(6, "success", "已移入待打单（有货）")
            time.sleep(STEP_INTERVAL_SECONDS)

        yield {"type": "done", "ok": True, "resumed": resumed, "start_step": start_step,
               "data": {"order_id": int(order_id), "order_sn": order_sn, "package_id": pid,
                        "city": city_val, "weight": submitted_weight,
                        "declared_value": submitted_amount, "auth_id": auth_id}}
    except Exception as exc:      # noqa: BLE001
        msg = str(exc) or "提交店小秘失败"
        try:
            _mark(step, "error", msg, overall="failed", failed_step=step, err=msg)
        except Exception:      # noqa: BLE001
            pass
        yield _ev_step(step, "error", msg)
        yield {"type": "done", "ok": False, "error": msg, "failed_step": step}
