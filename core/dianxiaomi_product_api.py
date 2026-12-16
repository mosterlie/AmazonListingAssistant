"""店小秘 · 亚马逊产品新建 直连接口（完全脱离前端页面）

抓包结论（2026-12，/web/amazon/add 页面「保存」按钮，真实报文）：
    前端把整份表单 JSON 序列化 → 压成 zip（内含单个 amazonSave.txt）
    → multipart/form-data POST /api/amazonProductSp/add.json
         file = (filename=blob, content-type=application/zip)
         op   = 1                 # 1 = 保存(新建)；表单数据里的 op 字段不进 zip
    成功返回 {"code":0,"msg":"","msgCode":null,"data":"<产品ID>"}
    业务失败 code=-1，msg 形如「重复的sku:xxx」

鉴权：优先环境变量 DXM_COOKIE（完全无浏览器），否则从 9222 调试浏览器读 Cookie。
全程不打开、不操作任何页面。

用法（一条命令跑完）：
    python3 -m core.dianxiaomi_product_api --spec my_product.json
    python3 -m core.dianxiaomi_product_api --spec my_product.json --dry-run
    python3 -m core.dianxiaomi_product_api --sku MY-SKU-1 --check     # 查 SKU 是否已存在
"""
from __future__ import annotations

import io
import json
import mimetypes
import os
import sys
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import requests

DEFAULT_BASE = "https://www.dianxiaomi.com"
ADD_PATH = "/api/amazonProductSp/add.json"
SKU_CHECK_PATH = "/api/amazonProduct/getProductBySku.json"
ALBUM_URL_PATH = "/api/album/toUploadPicFromNet.json"
SIGN_PATH = "/api/cos/getSign.json"
ZIP_ENTRY = "amazonSave.txt"
DEFAULT_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
COS_APPID = "10001658"          # COS 桶后缀，来自前端上传组件 imgUpload-*.js
ALBUM_CDN = "https://wxalbum10001658.dianxiaomi.com"


# ─────────────────────────── 鉴权 ───────────────────────────

def fetch_cookie_ua(port: int = 9222) -> Tuple[str, str]:
    """取店小秘 Cookie 头与 UA：优先 DXM_COOKIE 环境变量，其次 9222 浏览器存储。"""
    env_cookie = os.environ.get("DXM_COOKIE", "").strip()
    if env_cookie:
        return env_cookie, os.environ.get("DXM_UA", "").strip() or DEFAULT_UA
    try:
        from server.services.dxm_order_service import _cdp_cookie_and_ua  # 既有实现，含浏览器级/页面级回落
        return _cdp_cookie_and_ua()
    except Exception:
        pass
    try:
        import urllib.request

        import websocket
        info = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5))
        ws = websocket.create_connection(info["webSocketDebuggerUrl"], max_size=16 * 1024 * 1024)
        try:
            ws.send(json.dumps({"id": 1, "method": "Storage.getCookies"}))
            for _ in range(20):
                msg = json.loads(ws.recv())
                if msg.get("id") != 1:
                    continue
                cks = ((msg.get("result") or {}).get("cookies")) or []
                pairs = [f"{c['name']}={c['value']}" for c in cks
                         if "dianxiaomi.com" in (c.get("domain") or "")]
                return "; ".join(pairs), info.get("User-Agent") or DEFAULT_UA
        finally:
            ws.close()
    except Exception:
        return "", ""


def _headers(cookie: str, ua: str, base: str, referer: str = "/web/amazon/add") -> Dict[str, str]:
    return {
        "Cookie": cookie,
        "Origin": base,
        "Referer": base + referer,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": ua or DEFAULT_UA,
    }


def _post_form(path: str, data: Dict[str, Any], cookie: str = "", ua: str = "",
               base: str = DEFAULT_BASE, timeout: int = 60) -> Dict[str, Any]:
    """店小秘 postForm：application/x-www-form-urlencoded"""
    if not cookie:
        cookie, auto_ua = fetch_cookie_ua()
        ua = ua or auto_ua
    if not cookie:
        return {"code": -2, "msg": "未取到店小秘登录 Cookie"}
    resp = requests.post(base + path, data=data, headers=_headers(cookie, ua, base), timeout=timeout)
    try:
        return resp.json()
    except Exception:
        return {"code": resp.status_code, "msg": resp.text[:300]}


# ─────────────────────────── 建品 ───────────────────────────

def build_zip(data: Dict[str, Any]) -> bytes:
    """表单 dict → zip 字节流（单文件 amazonSave.txt，deflate）"""
    body = {k: v for k, v in data.items() if k != "op"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(ZIP_ENTRY, json.dumps(body, ensure_ascii=False, separators=(",", ":")))
    return buf.getvalue()


def add_product(data: Dict[str, Any], op: int = 1, cookie: str = "", ua: str = "",
                base: str = DEFAULT_BASE, timeout: int = 60) -> Dict[str, Any]:
    """新建亚马逊产品；data 结构见 docs/店小秘_亚马逊产品新建接口.md

    返回店小秘原始 JSON：{"code":0,...} 成功时 data 为产品 ID。
    """
    if not cookie:
        cookie, auto_ua = fetch_cookie_ua()
        ua = ua or auto_ua
    if not cookie:
        return {"code": -2, "msg": "未取到店小秘登录 Cookie（请确认 9222 浏览器已登录店小秘）", "data": None}

    resp = requests.post(
        base + ADD_PATH,
        files={"file": ("blob", build_zip(data), "application/zip")},
        data={"op": str(op)},
        headers=_headers(cookie, ua, base),
        timeout=timeout,
    )
    try:
        return resp.json()
    except Exception:
        return {"code": resp.status_code, "msg": resp.text[:500], "data": None}


def sku_exists(sku: str, shop_id: str, market_place_id: str, cookie: str = "",
               ua: str = "", base: str = DEFAULT_BASE) -> Optional[bool]:
    """服务端查 SKU 是否已存在；实测 ret=-1 已存在，ret=1 可用；取不到返回 None"""
    res = _post_form(SKU_CHECK_PATH, {"sku": sku, "id": "", "shopId": shop_id,
                                      "marketPlaceId": market_place_id},
                     cookie=cookie, ua=ua, base=base)
    data = res.get("data") or {}
    if res.get("code") == 0 and isinstance(data, dict) and "ret" in data:
        return data["ret"] == -1
    return None


def apply_sku(data: Dict[str, Any], parent_sku: str,
              variant_skus: Optional[List[str]] = None) -> Dict[str, Any]:
    """就地替换父 SKU / 变体 SKU（变体 SKU 缺省为 父SKU-1..n），返回同一 dict"""
    data["sku"] = parent_sku
    variants = json.loads(data["variationString"]) if data.get("variationString") else []
    for i, v in enumerate(variants):
        v["sku"] = variant_skus[i] if variant_skus and i < len(variant_skus) else f"{parent_sku}-{i + 1}"
    if variants:
        data["variationString"] = json.dumps(variants, ensure_ascii=False, separators=(",", ":"))
    return data


def _sync_product_attr(data: Dict[str, Any], spec: Dict[str, Any]) -> None:
    """顶层字段同步进 productAttr（Amazon 属性里也带标题/五点/描述/品牌/主图）"""
    raw = data.get("productAttr")
    if not raw:
        return
    try:
        attrs = json.loads(raw)
    except Exception:
        return

    def wrap(old, value):
        base = {"value": value}
        if old and isinstance(old, list) and old:
            for k in ("language_tag", "marketplace_id"):
                if old[0].get(k):
                    base[k] = old[0][k]
        return [base]

    if spec.get("title"):
        attrs["item_name"] = wrap(attrs.get("item_name"), spec["title"])
    if spec.get("brand"):
        attrs["brand"] = wrap(attrs.get("brand"), spec["brand"])
    if spec.get("manufacturer"):
        attrs["manufacturer"] = wrap(attrs.get("manufacturer"), spec["manufacturer"])
    if spec.get("description"):
        attrs["product_description"] = wrap(attrs.get("product_description"), spec["description"])
    if spec.get("bullet_points"):
        old = attrs.get("bullet_point") or []
        attrs["bullet_point"] = [wrap(old, t)[0] for t in spec["bullet_points"]]
    if spec.get("main_image"):
        old = attrs.get("main_product_image_locator") or []
        item = {"media_location": spec["main_image"]}
        if old and old[0].get("marketplace_id"):
            item["marketplace_id"] = old[0]["marketplace_id"]
        attrs["main_product_image_locator"] = [item]
    data["productAttr"] = json.dumps(attrs, ensure_ascii=False, separators=(",", ":"))


def apply_spec(data: Dict[str, Any], spec: Dict[str, Any]) -> Dict[str, Any]:
    """把「业务规格」落到表单模板上（就地修改并返回）

    spec 支持键：
        sku, variant_skus, title, brand, manufacturer, description,
        bullet_points (list[str]), search_terms,
        price, quantity, ean (list, 变体条码),
        main_image, extra_images (list[str]), variant_images (list[str], 缺省用主图+附图),
        shop_id, market_place_id
    """
    if spec.get("shop_id"):
        data["shopId"] = str(spec["shop_id"])
    if spec.get("market_place_id"):
        data["marketPlaceId"] = spec["market_place_id"]
    if spec.get("sku"):
        apply_sku(data, spec["sku"], spec.get("variant_skus"))
    for form_key, spec_key in (("title", "title"), ("brand", "brand"),
                               ("manufacturer", "manufacturer"), ("description", "description"),
                               ("searchTerms", "search_terms")):
        if spec.get(spec_key) not in (None, ""):
            data[form_key] = spec[spec_key]
    if spec.get("bullet_points"):
        data["bulletPoint"] = "±".join(spec["bullet_points"])

    main_image = spec.get("main_image")
    extra_images = spec.get("extra_images") or []
    if main_image:
        data["mainImage"] = main_image
    if extra_images:
        data["extraImagesStr"] = ";".join(extra_images)

    price, quantity = spec.get("price"), spec.get("quantity")
    if price is not None:
        data["standardPrice"] = price
    if quantity is not None:
        data["quantity"] = quantity

    _sync_product_attr(data, spec)

    variants = json.loads(data["variationString"]) if data.get("variationString") else []
    eans = spec.get("ean") or []
    for i, v in enumerate(variants):
        if price is not None:
            v["standardPrice"] = str(price)
        if quantity is not None:
            v["quantity"] = str(quantity)
        if i < len(eans) and eans[i]:
            v["standardProductType"] = "ean"
            v["standardProductId"] = str(eans[i])
        if main_image:
            v["mainImage"] = main_image
        if extra_images:
            v["extraImagesStr"] = ";".join(extra_images)
    if variants:
        data["variationString"] = json.dumps(variants, ensure_ascii=False, separators=(",", ":"))
    return data


def create_product(spec: Dict[str, Any], template: Optional[Dict[str, Any]] = None,
                   template_path: str = "", cookie: str = "", ua: str = "") -> Dict[str, Any]:
    """一条链路建品：模板 + 业务规格 → add.json。返回店小秘原始响应。"""
    if template is None:
        template = json.load(open(template_path or "docs/examples/dxm_amazon_add_payload.json",
                                  encoding="utf-8"))
    data = apply_spec(json.loads(json.dumps(template)), spec)
    return add_product(data, cookie=cookie, ua=ua)


# ─────────────────────── 图片（受相册配额限制） ───────────────────────

def upload_image_from_url(img_url: str, cookie: str = "", ua: str = "",
                          base: str = DEFAULT_BASE) -> Dict[str, Any]:
    """网络图片转存到店小秘相册，成功返回相册 CDN 地址。

    实测：本账号相册空间已满（314.7MB/314.5MB），该接口一律返回
    「图片空间不足」；清理空间或扩容后才能验证成功路径。
    """
    return _post_form(ALBUM_URL_PATH, {"urls": img_url}, cookie=cookie, ua=ua, base=base)


def get_sign(bucket: str, region: str, file_name: str, cookie: str = "", ua: str = "",
             base: str = DEFAULT_BASE, **extra: Any) -> Dict[str, Any]:
    """取 COS 直传签名。bucket/region 取自前端 imgUpload-*.js：
       album(wxalbum/ap-shanghai)、product(productimage/ap-guangzhou)、wxtemp(wxtemp/ap-shanghai)…
    """
    payload = {"bucket": bucket, "region": region, "fileName": file_name}
    payload.update({k: v for k, v in extra.items() if v is not None})
    return _post_form(SIGN_PATH, payload, cookie=cookie, ua=ua, base=base)


def upload_local_image(path: str, bucket: str = "wxalbum", region: str = "ap-shanghai",
                       cookie: str = "", ua: str = "", base: str = DEFAULT_BASE) -> Dict[str, Any]:
    """本地图片直传 COS（getSign → PUT → 返回 CDN 地址）。

    注意：wxalbum 桶走相册配额（当前账号已满，未验证成功路径）；
    wxtemp 桶签名可用，但该桶地址能否直接用于产品图片尚未验证。
    """
    res = get_sign(bucket, region, os.path.basename(path), cookie=cookie, ua=ua, base=base)
    data = res.get("data") or {}
    if isinstance(data, dict) and data.get("data") is not None:   # 相册桶把签名再包一层
        data = data.get("data") or {}
    if not isinstance(data, dict) or not data.get("sign"):
        return {"code": -1, "msg": (res.get("msg") or (data or {}).get("msg") or "取签名失败"), "data": None}

    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    headers = {"Authorization": data["sign"], "Content-Type": mime}
    if data.get("securityToken"):
        headers["x-cos-security-token"] = data["securityToken"]
    host = f"https://{bucket}-{COS_APPID}.cos.{region}.myqcloud.com"
    with open(path, "rb") as fh:
        put = requests.put(host + data["fileId"], data=fh, headers=headers, timeout=300)
    if put.status_code not in (200, 204):
        return {"code": put.status_code, "msg": put.text[:300], "data": None}

    cdn = (data.get("url") or "").replace("//", "https://", 1)
    return {"code": 0, "msg": "ok", "data": cdn or (ALBUM_CDN + data["fileId"]), "fileId": data["fileId"]}


# ─────────────────────────── CLI ───────────────────────────

def _main(argv: List[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="店小秘 亚马逊产品新建（直连接口，免页面）")
    ap.add_argument("--spec", help="业务规格 JSON 文件（见 docs/examples/dxm_create_spec.json）")
    ap.add_argument("--template", default="docs/examples/dxm_amazon_add_payload.json",
                    help="表单模板 JSON（默认取抓包样例）")
    ap.add_argument("--sku", help="只做 SKU 查重时使用")
    ap.add_argument("--check", action="store_true", help="只查 SKU 是否已存在")
    ap.add_argument("--dry-run", action="store_true", help="只打印要提交的 JSON，不发请求")
    args = ap.parse_args(argv)

    if args.check:
        if not args.sku:
            ap.error("--check 需要配合 --sku")
        tpl = json.load(open(args.template, encoding="utf-8"))
        print(json.dumps({"sku": args.sku,
                          "exists": sku_exists(args.sku, tpl.get("shopId"), tpl.get("marketPlaceId"))},
                         ensure_ascii=False))
        return 0

    if not args.spec:
        ap.error("需要 --spec 规格文件")

    spec = json.load(open(args.spec, encoding="utf-8"))
    tpl = json.load(open(args.template, encoding="utf-8"))
    data = apply_spec(tpl, spec)
    if args.dry_run:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    res = add_product(data)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("code") == 0 else 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
