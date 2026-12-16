"""直连接口上件：本地商品 → 店小秘 add.json（不打开页面）

流程：
    1. 读 product_items（父商品 + 变体 + category_attrs）
    2. userIn.json 取 shopMap：店铺名 → shopId / marketPlaceId
    3. 本地图片上传店小秘相册（COS 直传），拿到 CDN 地址
    4. 类目 schema + 已存属性 → productAttr
    5. 组装 add.json 的 zip 请求体并提交

异常一律抛 RuntimeError，由调用方转成上件日志。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.dianxiaomi_product_api import (DEFAULT_BASE, DEFAULT_UA, add_product,
                                         fetch_cookie_ua, sku_exists, upload_local_image)
from core.dxm_category_attr import build_product_attr, fetch_schema
from server.services.file_service import FileService
from server.services.product_service import ProductService

TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "docs", "examples", "dxm_amazon_add_payload.json")

# 站点 → (店小秘站点码, 币种, 语言标签)
SITE_MAP: Dict[str, Tuple[str, str, str]] = {
    "日本": ("JP", "JPY", "ja_JP"),
    "美国": ("US", "USD", "en_US"),
    "英国": ("GB", "GBP", "en_GB"),
    "德国": ("DE", "EUR", "de_DE"),
    "法国": ("FR", "EUR", "fr_FR"),
    "意大利": ("IT", "EUR", "it_IT"),
    "西班牙": ("ES", "EUR", "es_ES"),
    "加拿大": ("CA", "CAD", "en_CA"),
    "墨西哥": ("MX", "MXN", "es_MX"),
    "澳大利亚": ("AU", "AUD", "en_AU"),
}

# 页面上的变体主题 → 店小秘 variationTheme 代码
THEME_MAP = {
    "カラー/サイズ": "COLOR/SIZE",
    "カラー": "COLOR",
    "サイズ": "SIZE",
}

_SHOP_CACHE: Dict[str, Any] = {"ts": 0.0, "map": {}}
_SHOP_TTL = 600
_LOCK = threading.Lock()


def _headers(referer: str = "/web/amazon/add") -> Dict[str, str]:
    cookie, ua = fetch_cookie_ua()
    return {"Cookie": cookie, "User-Agent": ua or DEFAULT_UA,
            "Origin": DEFAULT_BASE, "Referer": DEFAULT_BASE + referer}


def get_shop_map() -> Dict[str, Dict[str, Any]]:
    """店铺名 → {id, marketPlaceId}（userIn.json 的 shopMap，缓存 10 分钟）"""
    with _LOCK:
        if _SHOP_CACHE["map"] and time.time() - _SHOP_CACHE["ts"] < _SHOP_TTL:
            return _SHOP_CACHE["map"]
    resp = requests.get(DEFAULT_BASE + "/api/userIn.json", headers=_headers(), timeout=45)
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"读取店小秘账号信息失败: {data.get('msg')}")
    shops = (data.get("data") or {}).get("shopMap") or {}
    out = {v.get("name"): {"id": v.get("id"),
                           "marketPlaceId": v.get("marketPlaceId"),
                           "merchantId": v.get("merchantId")}
           for v in shops.values() if v.get("name") and v.get("marketPlaceId")}
    with _LOCK:
        _SHOP_CACHE["map"] = out
        _SHOP_CACHE["ts"] = time.time()
    return out


def _abs_image(rel: str) -> str:
    if not rel:
        return ""
    try:
        return FileService.resolve_image_path(rel) or ""
    except Exception:
        return ""


def _normalize_url(url: str) -> str:
    if not url:
        return ""
    # 统一成店小秘 CDN 域名（COS 直链也能访问，但页面/后续处理用 CDN 域名更稳）
    url = url.replace("wxalbum-10001658.cos.ap-shanghai.myqcloud.com",
                      "wxalbum-10001658-file.dianxiaomi.com")
    url = url.replace("wxalbum10001658", "wxalbum-10001658-file")
    if url.startswith("//"):
        url = "https:" + url
    return url


def upload_image(abs_path: str, log) -> str:
    """单张图片上传相册，返回 CDN 地址（失败直接抛错）"""
    if not abs_path or not os.path.isfile(abs_path):
        raise RuntimeError(f"本地图片不存在: {abs_path}")
    res = upload_local_image(abs_path, bucket="wxalbum", region="ap-shanghai")
    if res.get("code") != 0:
        raise RuntimeError(
            f"图片上传失败（{os.path.basename(abs_path)}）: {res.get('msg')}。"
            f"若提示「图片空间不足」，请先在店小秘清理相册或扩容"
        )
    url = _normalize_url(res["data"])
    log(f"      🖼️ 已上传 {os.path.basename(abs_path)} → {url}")
    return url


def _price(value: Any) -> str:
    try:
        num = float(value or 0)
    except Exception:
        return "0"
    return str(int(num)) if abs(num - int(num)) < 1e-9 else f"{num:.2f}"


def build_payload(product: Dict[str, Any], log,
                  dry_run: bool = False) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """组装 add.json 请求体（不发送）"""
    title = (product.get("title") or "").strip()
    if not title:
        raise RuntimeError("商品标题为空，无法上件")
    node_path = (product.get("category_node_path") or "").strip()
    if not node_path:
        raise RuntimeError("该商品没有类目节点：请在录入页填写「产品分类」并保存后再上件")

    shop_name = (product.get("store_account") or "").strip()
    shops = get_shop_map()
    shop = shops.get(shop_name)
    if not shop:
        raise RuntimeError(f"店小秘里找不到店铺「{shop_name}」，可选：{'、'.join(shops) or '无'}")
    shop_id, mp = str(shop["id"]), shop["marketPlaceId"]

    site_name = (product.get("site") or "日本").strip()
    site_code, currency, lang = SITE_MAP.get(site_name, ("JP", "JPY", "ja_JP"))

    variants = product.get("variations") or []
    if not variants:
        raise RuntimeError("该商品没有子变体，无法上件")

    # ── 1. 图片：本地文件 → 相册 CDN（按绝对路径去重）
    log("⏳ [1/4] 正在上传图片到店小秘相册 ...")
    url_cache: Dict[str, str] = {}

    def image_url(rel: str, fallback: str = "") -> str:
        abs_path = _abs_image(rel) or _abs_image(fallback)
        if not abs_path:
            raise RuntimeError(f"图片路径无效: {rel or fallback}")
        if abs_path not in url_cache:
            url_cache[abs_path] = f"local://{abs_path}" if dry_run else upload_image(abs_path, log)
        return url_cache[abs_path]

    main_url = image_url(product.get("main_image") or "")
    extra_urls = [image_url(p) for p in (product.get("extra_images") or []) if p]

    # ── 2. 类目属性
    log("⏳ [2/4] 正在按类目生成产品属性 ...")
    schema = fetch_schema(node_path, site_code)
    template = json.load(open(TEMPLATE_PATH, encoding="utf-8"))
    tpl_attr = json.loads(template.get("productAttr") or "{}")
    base_attr = {k: v for k, v in tpl_attr.items()
                 if k in schema["fields"] or k in ("variation_theme", "fulfillment_availability")}

    bullets = [b for b in (product.get("bullet_points") or []) if b]
    values: Dict[str, Any] = dict(product.get("category_attrs") or {})
    values.update({
        "item_name.0.value": title,
        "brand.0.value": product.get("brand") or "",
        "manufacturer.0.value": product.get("manufacturer") or product.get("brand") or "",
        "product_description.0.value": product.get("description") or "",
        "bullet_point": bullets,
    })
    attrs, missing = build_product_attr(schema, values, base=base_attr,
                                        marketplace_id=mp, language_tag=lang)

    # 变体主题写进 productAttr
    theme_jp = (product.get("variation_theme") or "カラー/サイズ").strip()
    theme = THEME_MAP.get(theme_jp, "COLOR/SIZE")
    attrs["variation_theme"] = [{"name": theme}]

    if missing:
        labels = []
        for path in missing[:8]:
            meta = schema["metadata"].get(path) or {}
            labels.append(meta.get("tTitle") or meta.get("title") or path)
        log(f"   ⚠️ 以下必填属性没有值（服务端可能拒绝）: {'、'.join(labels)}")

    # ── 3. 变体
    log("⏳ [3/4] 正在组装变体明细 ...")
    is_single = (product.get("sale_type") or "variation") == "single" or len(variants) <= 1
    theme_keys = [k.strip().lower() for k in theme.split("/")]  # color / size

    # Amazon 一张主图 + 最多 8 张附图；附图过多时变体只取前 8 张，避免请求体膨胀
    variant_extras = ";".join(extra_urls[:8])
    if len(extra_urls) > 8:
        log(f"   ⚠️ 商品附图 {len(extra_urls)} 张，子变体只带前 8 张（Amazon 上限）")

    var_list: List[Dict[str, Any]] = []
    for v in variants:
        v_img = v.get("variant_image") or product.get("main_image") or ""
        item: Dict[str, Any] = {
            "sku": v.get("sku") or "",
            "title": None,
            "titleDifferentiation": None,
            "skuTitle": 0,
            "standardProductType": "ean" if (v.get("ean") or "").strip() else None,
            "standardProductId": (v.get("ean") or "").strip() or None,
            "conditionType": "new_new",
            "conditionValue": "",
            "standardPrice": _price(v.get("price_jpy")),
            "saleSalePrice": None,
            "quantity": str(int(v.get("quantity") or 0)),
            "mainImage": image_url(v_img) if v_img else main_url,
            # 商品级附图同步给每个子变体（店小秘变体附图字段与商品级一致，; 分隔）
            "extraImagesStr": variant_extras,
        }
        if "color" in theme_keys:
            item["color.0.value"] = v.get("color") or ""
        if "size" in theme_keys:
            item["size.0.value"] = v.get("size") or ""
        var_list.append(item)

    first = variants[0]
    payload = dict(template)
    payload.update({
        "shopId": shop_id,
        "marketPlaceId": mp,
        "currency": currency,
        "title": title,
        "categoryId": node_path.split("/")[-1],
        "categoryBrowsePath": node_path,
        "isVariation": 0 if is_single else 1,
        "sku": product.get("parent_sku") or product.get("sku") or "",
        "brand": product.get("brand") or "",
        "manufacturer": product.get("manufacturer") or product.get("brand") or "",
        "standardPrice": _price(first.get("price_jpy")),
        "quantity": str(int(first.get("quantity") or 0)),
        "mainImage": main_url,
        "extraImagesStr": ";".join(extra_urls),
        "variationTheme": theme if not is_single else "",
        "variationString": json.dumps([] if is_single else var_list, ensure_ascii=False, separators=(",", ":")),
        "description": product.get("description") or "",
        "bulletPoint": "±".join(bullets),
        "searchTerms": product.get("search_terms") or title,
        "productAttr": json.dumps(attrs, ensure_ascii=False, separators=(",", ":")),
        "switchFulfillmentTo": "MFN" if (product.get("fulfillment_channel") or "FBM").upper() == "FBM" else "AFN",
    })

    meta = {"shop": shop_name, "shop_id": shop_id, "product_type": schema["schemaProductType"],
            "variants": len(var_list), "images": len(url_cache), "missing": missing,
            "theme": theme, "category": schema["category"]}
    return payload, meta


def publish_product_via_api(product_id: int, log_callback=None, dry_run: bool = False) -> Dict[str, Any]:
    """商品 → 店小秘 add.json。dry_run=True 只组装不提交（返回 payload 供检查）"""
    logs: List[str] = []

    def log(line: str):
        logs.append(line)
        if log_callback and callable(log_callback):
            try:
                log_callback(line)
            except Exception:
                pass

    product = ProductService.get_product_by_id(product_id)
    if not product:
        return {"success": False, "msg": f"未找到商品 ID: {product_id}", "logs": logs}

    log(f"🚀 [直连模式] 商品 #{product_id} {product.get('parent_sku') or ''} 开始上件（不打开页面）")
    ProductService.update_product_status(product_id, "publishing", "🚀 开始直连店小秘保存接口上件...")

    # 0. SKU 预检：店小秘已存在就直接停，避免白传图片
    parent_sku = (product.get("parent_sku") or product.get("sku") or "").strip()
    try:
        shop = get_shop_map().get((product.get("store_account") or "").strip())
        if parent_sku and shop and sku_exists(parent_sku, str(shop["id"]),
                                              shop["marketPlaceId"]) is True:
            msg = f"SKU「{parent_sku}」在店小秘已存在，请修改 SKU 或先删除店小秘旧品"
            log(f"❌ {msg}")
            ProductService.update_product_status(product_id, "failed", "\n".join(logs))
            return {"success": False, "msg": msg, "logs": logs}
    except Exception as exc:  # noqa: BLE001 - 预检失败不阻断，交给 add.json 判定
        log(f"   ⚠️ SKU 预检跳过: {exc}")

    try:
        payload, meta = build_payload(product, log, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 - 组装失败即业务失败
        msg = str(exc)
        log(f"❌ {msg}")
        ProductService.update_product_status(product_id, "failed", "\n".join(logs))
        return {"success": False, "msg": msg, "logs": logs}

    log(f"✅ [4/4] 已生成请求体：类目 {meta['category'].get('name')} / {meta['product_type']}，"
        f"{meta['variants']} 个变体，{meta['images']} 张图片")

    if dry_run:
        return {"success": True, "msg": "dry-run：仅组装未提交", "logs": logs,
                "payload": payload, "meta": meta}

    log("📤 正在调用店小秘保存接口 /api/amazonProductSp/add.json ...")
    res = add_product(payload)
    if res.get("code") == 0 and res.get("data"):
        pid = res["data"]
        msg = f"上件成功，店小秘产品 ID: {pid}"
        log(f"🎉 {msg}")
        ProductService.update_product_status(product_id, "published", "\n".join(logs))
        return {"success": True, "msg": msg, "logs": logs, "dxm_product_id": pid, "meta": meta}

    msg = res.get("msg") or f"店小秘返回异常: {json.dumps(res, ensure_ascii=False)[:200]}"
    log(f"❌ 上件失败: {msg}")
    ProductService.update_product_status(product_id, "failed", "\n".join(logs))
    return {"success": False, "msg": msg, "logs": logs, "raw": res}
