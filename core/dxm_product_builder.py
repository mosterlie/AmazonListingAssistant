"""店小秘 · 按类目动态表单直接建品

解决「不同类目要填的字段不一样」：
    类目 nodePathId
      ├─ fetch_schema()        拿到该类目的属性 schema（必填/类型/枚举）
      ├─ describe_form()       给 ERP 页面渲染用的字段清单（分组 + 中文标题）
      └─ build_payload()       把用户填的值拼成 productAttr，套模板生成建品请求体
                                └─ add_product()  POST /api/amazonProductSp/add.json

规格示例见 docs/examples/dxm_category_spec.json
"""
from __future__ import annotations

import copy
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from core.dianxiaomi_product_api import add_product, apply_spec
from core.dxm_category_attr import (build_product_attr, fetch_schema, form_fields,
                                    required_attributes, suggested_fields)

DEFAULT_TEMPLATE = "docs/examples/dxm_amazon_add_payload.json"

# 站点 → 语言标签（productAttr 里的 language_tag）
SITE_LANG = {
    "JP": "ja_JP", "US": "en_US", "CA": "en_CA", "MX": "es_MX", "BR": "pt_BR",
    "GB": "en_GB", "DE": "de_DE", "FR": "fr_FR", "IT": "it_IT", "ES": "es_ES",
    "NL": "nl_NL", "SE": "sv_SE", "PL": "pl_PL", "BE": "fr_BE", "TR": "tr_TR",
    "AU": "en_AU", "IN": "en_IN", "SG": "en_SG", "AE": "ar_AE", "SA": "ar_SA",
}

# 这些属性在店小秘页面上属于「产品信息」区，值来自顶层字段，不用单独渲染
INFO_ATTRS = {"item_name", "brand", "manufacturer", "bullet_point",
              "product_description", "main_product_image_locator"}


def describe_form(node_path: str, site: str = "JP") -> Dict[str, Any]:
    """给 ERP 渲染用的字段清单

    返回：
        category  —— 类目信息（categoryId / nodePathId / productType）
        groups    —— 属性分组：{group: {title_zh, title, fields: [...]}}
                     fields 里每项含 path/type/required/options/option_labels/label...
        info      —— 由顶层字段提供的属性（标题/品牌/五点等），不用渲染成属性输入
        schema    —— 原始 schema（缓存起来即可，字段很多）
    """
    schema = fetch_schema(node_path, site)
    groups: Dict[str, Dict[str, Any]] = {}
    for item in form_fields(schema):
        g = groups.setdefault(item["group"], {
            "title": item["group_title"], "title_zh": item["group_title_zh"], "fields": []})
        g["fields"].append(item)

    info = {k: v for k, v in groups.items() if k in INFO_ATTRS}
    for k in list(info):
        groups.pop(k)
    return {
        "category": schema["category"],
        "schemaProductType": schema["schemaProductType"],
        "groups": groups,
        "info": info,
        "suggested": suggested_fields(schema),
        "required_attributes": required_attributes(schema),
        "schema": schema,
    }


def _marketplace_from_attr(attrs: Dict[str, Any]) -> str:
    """从模板 productAttr 里找 marketplace_id 作为默认值"""
    for value in attrs.values():
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict) and item.get("marketplace_id"):
                    return item["marketplace_id"]
    return ""


def build_payload(spec: Dict[str, Any], node_path: str = "", site: str = "JP",
                  template: Optional[Dict[str, Any]] = None,
                  template_path: str = DEFAULT_TEMPLATE,
                  marketplace_id: str = "", language_tag: str = "") -> Tuple[Dict[str, Any], List[str]]:
    """业务规格 → 建品请求体（尚未发送）

    spec 需要的键：
        sku, title, price, quantity, main_image, extra_images, variants 相关（见 apply_spec）
        node_path   目标类目（也可用参数传）
        marketplace_id / language_tag  一般从模板或站点推断
        attrs       {属性路径或顶层属性名: 值}
    返回 (payload, missing_required)
    """
    node_path = node_path or spec.get("node_path") or ""
    if not node_path:
        raise ValueError("缺少 node_path（类目 nodePathId），不知道用哪套属性表单")

    schema = fetch_schema(node_path, site)
    template = copy.deepcopy(template or json.load(open(template_path, encoding="utf-8")))

    # 1) 顶层字段（标题/价格/图片/变体…）以及 productAttr 里的标题/品牌等同步
    payload = apply_spec(template, spec)

    # 2) 类目信息
    payload["categoryId"] = schema["category"]["categoryId"]
    payload["categoryBrowsePath"] = schema["category"]["nodePathId"]

    # 3) productAttr：模板已有值为底，用户填的值覆盖；系统字段自动补
    base_attr = json.loads(payload.get("productAttr") or "{}")
    mid = marketplace_id or spec.get("marketplace_id") or _marketplace_from_attr(base_attr)
    lang = language_tag or spec.get("language_tag") or SITE_LANG.get(site, "")
    attrs, missing = build_product_attr(schema, spec.get("attrs") or {}, base=base_attr,
                                        marketplace_id=mid, language_tag=lang)
    payload["productAttr"] = json.dumps(attrs, ensure_ascii=False, separators=(",", ":"))
    return payload, missing


def create_from_category(spec: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
    """一条链路：类目 schema → 拼 productAttr → add.json 建品"""
    payload, missing = build_payload(spec, **kwargs)
    res = add_product(payload)
    res["_missing_required"] = missing
    return res


def _main(argv: List[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="按类目动态表单建品（免页面）")
    ap.add_argument("--node-path", help="类目 nodePathId，如 2016930051/4117581051/10328995051/10329001051")
    ap.add_argument("--site", default="JP")
    ap.add_argument("--show-form", action="store_true", help="只打印该类目需要填的字段")
    ap.add_argument("--all", action="store_true", help="--show-form 时输出全部可编辑字段（默认只输出必填）")
    ap.add_argument("--spec", help="业务规格 JSON（含 attrs）")
    ap.add_argument("--template", default=DEFAULT_TEMPLATE)
    ap.add_argument("--dry-run", action="store_true", help="只打印建品请求体")
    args = ap.parse_args(argv)

    if args.show_form:
        if not args.node_path:
            ap.error("--show-form 需要 --node-path")
        form = describe_form(args.node_path, args.site)
        keep = None if args.all else {f["path"] for f in form["suggested"]}
        groups = {}
        for name, group in form["groups"].items():
            fields = [f for f in group["fields"] if keep is None or f["path"] in keep]
            if not fields:
                continue
            groups[name] = {
                "title_zh": group["title_zh"] or group["title"],
                "fields": [{"path": f["path"], "label_zh": f["label_zh"] or f["label"],
                            "type": f["type"], "required": f["required"],
                            "options": f["options"][:8]} for f in fields],
            }
        out = {"category": form["category"], "schemaProductType": form["schemaProductType"],
               "info": {k: [f["label_zh"] or f["label"] for f in v["fields"]]
                        for k, v in form["info"].items()},
               "groups": groups}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    if not args.spec:
        ap.error("需要 --spec 或 --show-form")
    spec = json.load(open(args.spec, encoding="utf-8"))
    payload, missing = build_payload(spec, node_path=args.node_path or "", site=args.site,
                                     template_path=args.template)
    if missing:
        print("⚠️ 以下必填属性未提供:", json.dumps(missing, ensure_ascii=False), file=sys.stderr)
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 0
    print(json.dumps(add_product(payload), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
