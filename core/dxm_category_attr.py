"""店小秘 · 亚马逊类目属性 Schema（必填项/类型/选项）获取

链路（2026-12 实测）：
    类目 nodePath → getCategoryBySiteNodePath.json  得到 productType + 内部 id
                 → getAttrJsUrl.json                 得到按产品类型下发的 schema JS（签名 COS 地址，约 1 小时有效）
                 → 下载 JS，Node 执行 UMD 包，取 getFieldMap() / VirtualForm
    getFieldMap() 每个字段形如：
        {"name":"brand.0.value","required":true,"maxItems":1,"fieldType":"string"}
        {"name":"batteries_required.0.value","required":true,"fieldType":"boolean",
         "options":[false,true],"optionLabels":{"false":"いいえ","true":"はい"}}
    VirtualForm.metadata 提供标题/描述（日文 title + 中文 tTitle）。

为什么必须解析 JS：必填标记不在任何 JSON 接口里，只存在于这个 schema 包。
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional

import requests

from core.dianxiaomi_product_api import DEFAULT_BASE, DEFAULT_UA, fetch_cookie_ua

CATEGORY_BY_PATH = "/api/amazonProductSp/getCategoryBySiteNodePath.json"
ATTR_JS_URL = "/api/amazonProductSp/getAttrJsUrl.json"

_NODE_EXTRACT = r"""
const fs = require('fs');
const mod = {exports: {}};
new Function('module', 'exports', fs.readFileSync(process.env.ATTR_JS, 'utf8'))(mod, mod.exports);
const V = mod.exports.VirtualForm;
const fields = mod.exports.getFieldMap();
process.stdout.write(JSON.stringify({
  schemaProductType: V.productType,
  fields: fields,
  metadata: V.metadata,
  affected: V.affected,
  variation: Object.keys(V.variation || {})
}));
"""


def _headers(referer: str = "/web/amazon/edit") -> Dict[str, str]:
    cookie, ua = fetch_cookie_ua()
    return {"Cookie": cookie, "User-Agent": ua or DEFAULT_UA,
            "Origin": DEFAULT_BASE, "Referer": DEFAULT_BASE + referer}


def get_category(site: str, node_path: str, base: str = DEFAULT_BASE) -> Dict[str, Any]:
    """按 nodePathId（如 2016930051/.../10329001051）取类目，含 productType、内部 id"""
    r = requests.post(base + CATEGORY_BY_PATH, data={"site": site, "nodePath": node_path},
                      headers=_headers(), timeout=60).json()
    if r.get("code") != 0 or not r.get("data"):
        raise RuntimeError(f"getCategory 失败: {json.dumps(r, ensure_ascii=False)[:300]}")
    return r["data"]


def get_attr_js_url(site: str, product_type: str, category_id: Any,
                    base: str = DEFAULT_BASE) -> str:
    """取 schema JS 的签名下载地址（URL 带签名，约 1 小时内有效，不要缓存地址）"""
    r = requests.post(base + ATTR_JS_URL,
                      data={"site": site, "productType": product_type, "id": str(category_id)},
                      headers=_headers(), timeout=60).json()
    if r.get("code") != 0 or not r.get("data"):
        raise RuntimeError(f"getAttrJsUrl 失败: {json.dumps(r, ensure_ascii=False)[:300]}")
    return r["data"]


# 店小秘前端对 schema 的字段级覆盖（assets/form-*.js 里的 Tr 表，2026-12 抓取）
# 页面渲染前会用它覆盖 schema 的 required/hidden/forbidden，所以「schema 的 required」≠「页面必填」
# 典型例子：merchant_suggested_asin 在 schema 里 required=true，页面却强制改为非必填并收进「更多属性」
PAGE_FIELD_OVERRIDES: Dict[str, Dict[str, Any]] = {
    "merchant_suggested_asin.0.value": {"required": False},
    "variation_theme.0.name": {"editable": False},
    "condition_type.0.value": {"required": True, "default_": "new_new"},
    "parentage_level.0.value": {"forbidden": True},
    "child_parent_sku_relationship.0.child_relationship_type": {"forbidden": True},
    "child_parent_sku_relationship.0.parent_sku": {"required": True, "maxLength": 40},
    "externally_assigned_product_identifier.0.value": {"required": True, "maxLength": 20},
    "fulfillment_availability.0.is_inventory_available": {"required": False},
    "item_type_keyword.0.value": {"hidden": True},
    "recommended_browse_nodes.0.value": {"hidden": True},
    "brand.0.value": {"required": True, "maxLength": 50},
    "supplier_declared_has_product_identifier_exemption.0.value": {"required": True, "default_": False},
    "fulfillment_availability.0.lead_time_to_ship_max_days": {"fieldType": "number", "minimum": 0},
    "product_description.0.value": {"required": True},
    "bullet_point.0.value": {"required": True},
}


def _apply_page_overrides(schema: Dict[str, Any]) -> Dict[str, Any]:
    """把页面级覆盖合并进 schema（只改已存在的字段，不凭空造字段）"""
    fields = schema.get("fields") or {}
    metadata = schema.get("metadata") or {}
    meta_keys = {"editable", "default_"}   # 这两项属于展示元数据，页面也是写在 meta 上
    for path, override in PAGE_FIELD_OVERRIDES.items():
        field = fields.get(path)
        if not field:
            continue
        meta = metadata.setdefault(path, {})
        for key, value in override.items():
            if key in meta_keys:
                meta[key] = value
            else:
                field[key] = value
    return schema


def _eval_schema_v8(blob: bytes) -> Dict[str, Any]:
    """用 quickjs 直接执行 schema 包（不需要 Node）"""
    import quickjs

    ctx = quickjs.Context()
    ctx.eval(blob.decode("utf-8", "replace"))
    out = ctx.eval("""JSON.stringify({
        schemaProductType: FormSchema.VirtualForm.productType,
        fields: FormSchema.getFieldMap(),
        metadata: FormSchema.VirtualForm.metadata,
        affected: FormSchema.VirtualForm.affected,
        variation: Object.keys(FormSchema.VirtualForm.variation || {})
    })""")
    return json.loads(out)


def _eval_schema_blob(blob: bytes, schema_id: str = "") -> Dict[str, Any]:
    """优先 quickjs（跨平台、无需 Node），其次 Node 子进程"""
    last_err: Optional[Exception] = None
    try:
        return _eval_schema_v8(blob)
    except Exception as exc:  # noqa: BLE001 - 未装 quickjs 或执行异常时尝试 Node
        last_err = exc

    if shutil.which("node"):
        return _eval_schema_blob_node(blob)
    raise RuntimeError(
        "解析类目属性 schema 需要 JS 引擎：请 pip install quickjs（推荐），或安装 Node.js。"
        + (f" 最近错误: {last_err}" if last_err else "")
    )


def _eval_schema_blob_node(blob: bytes) -> Dict[str, Any]:
    if not shutil.which("node"):
        raise RuntimeError("需要 Node.js 解析 schema 包（未找到 node 命令）")
    with tempfile.NamedTemporaryFile(suffix=".js", delete=False) as fh:
        fh.write(blob)
        path = fh.name
    try:
        out = subprocess.run(["node", "-e", _NODE_EXTRACT], capture_output=True, text=True,
                             timeout=180, env={**os.environ, "ATTR_JS": path})
        if out.returncode != 0:
            raise RuntimeError("schema 解析失败: " + out.stderr[:400])
        return json.loads(out.stdout)
    finally:
        os.unlink(path)


def _download(url: str, retries: int = 4) -> bytes:
    """下载 schema 包（体积几百 KB，偶发断流，做几次重试）"""
    import time

    last: Optional[Exception] = None
    for i in range(retries):
        try:
            resp = requests.get(url, timeout=180)
            resp.raise_for_status()
            return resp.content
        except Exception as exc:  # noqa: BLE001 - 网络抖动统一重试
            last = exc
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"schema 包下载失败（重试 {retries} 次）: {last}")


def fetch_schema(node_path: str, site: str = "JP", base: str = DEFAULT_BASE) -> Dict[str, Any]:
    """类目属性完整 schema

    返回：{
      category: {id, categoryId, name, productType, nodePathId},
      schemaProductType: "9445779.JP.BUCKET",
      fields: {字段全路径: {name, required, fieldType, options?, optionLabels?, maxLength?...}},
      metadata: {字段全路径: {title, tTitle, description, tDescription, editable, examples}},
      affected: {字段: [联动清空的字段]},
      variation: [可选变体主题]
    }
    """
    cat = get_category(site, node_path, base)
    url = get_attr_js_url(site, cat["productType"], cat["id"], base)
    m = re.search(r"/([^/]+?)\.umd\.js", url)
    schema = _apply_page_overrides(_eval_schema_blob(_download(url), m.group(1) if m else ""))
    schema["category"] = {"id": cat["id"], "categoryId": cat["categoryId"],
                          "name": cat.get("categoryName"), "productType": cat["productType"],
                          "nodePathId": cat.get("nodePathId") or node_path}
    return schema


def required_attributes(schema: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按顶层属性归并必填项（页面上一行一个属性，schema 里一个属性可能有多个子字段）"""
    grouped: Dict[str, Dict[str, Any]] = {}
    for name, field in schema["fields"].items():
        if not field.get("required"):
            continue
        top = name.split(".")[0]
        meta = schema["metadata"].get(name) or schema["metadata"].get(top) or {}
        item = grouped.setdefault(top, {
            "attr": top,
            "title": meta.get("title") or "",
            "title_zh": meta.get("tTitle") or "",
            "fields": [],
        })
        item["fields"].append(name)
    return sorted(grouped.values(), key=lambda x: x["attr"])


def form_fields(schema: Dict[str, Any]) -> List[Dict[str, Any]]:
    """可编辑字段清单（供 ERP 动态渲染表单）

    每个元素：
        path / group / group_title / label / label_zh / type / required /
        options / option_labels / min / max / max_length / kind / unit_of
    kind='unit' 表示这是某个数值字段的单位选择；unit_of 指向数值字段的路径。
    """
    out: List[Dict[str, Any]] = []
    for path, field in schema["fields"].items():
        meta = schema["metadata"].get(path) or {}
        if field.get("hidden") or field.get("forbidden"):
            continue
        if meta.get("editable") is not True or not field.get("fieldType"):
            continue
        group = path.split(".")[0]
        gmeta = schema["metadata"].get(group) or {}
        kind = "unit" if path.endswith(".unit") else "value"
        out.append({
            "path": path,
            "group": group,
            "group_title": gmeta.get("title") or group,
            "group_title_zh": gmeta.get("tTitle") or "",
            "label": meta.get("title") or path,
            "label_zh": meta.get("tTitle") or "",
            "type": field["fieldType"],
            "required": bool(field.get("required")),
            "options": field.get("options") or [],
            "option_labels": field.get("optionLabels") or {},
            "min": field.get("minimum"),
            "max": field.get("maximum"),
            "max_length": field.get("maxLength"),
            "kind": kind,
            "unit_of": (path[:-5] + ".value") if kind == "unit" else None,
        })
    return out


def suggested_fields(schema: Dict[str, Any]) -> List[Dict[str, Any]]:
    """建议让用户填的字段：必填 + 无默认值（单位/语言/marketplace 由系统自动补）"""
    md = schema["metadata"]
    out = []
    for item in form_fields(schema):
        if not item["required"] or item["kind"] == "unit":
            continue
        default = (md.get(item["path"]) or {}).get("default_")
        if default not in (None, ""):
            continue
        out.append(item)
    return out


_TRUE_WORDS = {"true", "1", "はい", "是", "y", "yes", "需要"}
_FALSE_WORDS = {"false", "0", "いいえ", "否", "n", "no", "不需要"}


def _convert(field_type: str, value: Any) -> Any:
    """按字段类型转换输入值（productAttr 里的数值沿用页面习惯存字符串）"""
    if field_type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _TRUE_WORDS:
            return True
        if text in _FALSE_WORDS:
            return False
        raise ValueError(f"布尔字段无法识别: {value!r}")
    if field_type in ("number", "integer"):
        return str(value).strip()
    return str(value)


def _set_path(root: Dict[str, Any], path: str, value: Any) -> None:
    """按 a.0.b.value 路径写入嵌套 dict/list（容器类型看下一段是否为数字）"""
    parts = path.split(".")
    cur: Any = root
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part.isdigit():
            idx = int(part)
            if not isinstance(cur, list):
                raise TypeError(f"路径 {path} 期望数组")
            while len(cur) <= idx:
                cur.append(None)
            if last:
                cur[idx] = value
                return
            if not isinstance(cur[idx], dict):
                cur[idx] = {}
            cur = cur[idx]
        else:
            if last:
                cur[part] = value
                return
            want_list = parts[i + 1].isdigit()
            node = cur.get(part)
            if not isinstance(node, (list if want_list else dict)):
                node = [] if want_list else {}
                cur[part] = node
            cur = node


def build_product_attr(schema: Dict[str, Any], values: Dict[str, Any],
                       base: Optional[Dict[str, Any]] = None,
                       marketplace_id: str = "", language_tag: str = "",
                       strict: bool = False) -> tuple:
    """把「用户填的值」拼成建品 zip 里的 productAttr

    values 支持三种写法：
        {"item_package_weight.0.value": "1"}                完整路径
        {"item_package_weight": "1"}                        顶层简写 → attr.0.value
        {"bullet_point": ["五点1", "五点2"]}                多值属性 → 逐个 index
    base:   模板里已有的 productAttr（保留 variation_theme / fulfillment_availability 等）
    返回 (attrs, missing_paths)；strict=True 时缺必填直接抛异常

    注意：schema 的 required 是「表单必填」，不等于服务端强校验；默认不阻断，交给 add.json 判定。
    """
    attrs = copy.deepcopy(base or {})
    fields, md = schema["fields"], schema["metadata"]

    # 1) 多值属性：values[top] 是 list 时展开成 attr.0.* / attr.1.* / ...
    expanded: Dict[str, Any] = {}
    for path, field in fields.items():
        parts = path.split(".")
        if len(parts) < 3 or parts[1] != "0" or not parts[-1]:
            continue
        top, suffix = parts[0], ".".join(parts[2:])
        seq = values.get(top)
        if not isinstance(seq, list):
            continue
        for i, item in enumerate(seq):
            if isinstance(item, dict):
                for k, v in item.items():
                    expanded[f"{top}.{i}.{k}"] = v
            else:
                expanded[f"{top}.{i}.{suffix}"] = item
    if expanded:
        values = {**values, **expanded}

    def lookup(path: str) -> Any:
        if path in values:
            return values[path]
        top = path.split(".")[0]
        if path.endswith(".value") and top in values and not isinstance(values[top], list):
            return values[top]
        return None

    # 2) schema 已知叶子逐项写入（forbidden 表示该类目不适用，跳过）
    for path, field in fields.items():
        ftype = field.get("fieldType")
        if not ftype or field.get("forbidden") or path.endswith((".marketplace_id", ".language_tag")):
            continue
        value = lookup(path)
        if value not in (None, ""):
            _set_path(attrs, path, _convert(ftype, value))
            continue
        # 页面级覆盖/默认值（如 GTIN 豁免=false、商品状况=new_new）
        default = (md.get(path) or {}).get("default_")
        if default not in (None, ""):
            _set_path(attrs, path, _convert(ftype, default))

    # 3) 多值属性里 index>0 的字段（schema 只声明了 .0）
    for path, value in values.items():
        if path in fields or value in (None, ""):
            continue
        parts = path.split(".")
        if len(parts) < 3 or not parts[1].isdigit() or parts[1] == "0":
            continue
        proto = fields.get(f"{parts[0]}.0.{'.'.join(parts[2:])}")
        if proto and proto.get("fieldType"):
            _set_path(attrs, path, _convert(proto["fieldType"], value))

    # 4) 只为「已存在的属性节点」补 marketplace_id / language_tag
    _fill_system_fields(attrs, schema, marketplace_id, language_tag)

    # 5) 统计缺失的必填（仅可编辑项，系统字段已自动补）
    missing: List[str] = []
    for path, field in fields.items():
        meta = md.get(path) or {}
        if not field.get("required") or field.get("forbidden"):
            continue
        if meta.get("editable") is not True:
            continue
        if path.endswith((".marketplace_id", ".language_tag")):
            continue
        if not _path_exists(attrs, path):
            missing.append(path)

    if strict and missing:
        raise ValueError("缺少必填属性: " + ", ".join(missing))
    return attrs, missing


def _path_exists(root: Any, path: str) -> bool:
    cur = root
    for part in path.split("."):
        if part.isdigit():
            idx = int(part)
            if not isinstance(cur, list) or idx >= len(cur):
                return False
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or part not in cur:
                return False
            cur = cur[part]
    return True


def _fill_system_fields(node: Any, schema: Dict[str, Any], marketplace_id: str,
                        language_tag: str, path: str = "") -> None:
    """给每个属性项补 marketplace_id / language_tag（取 schema 默认值）"""
    fields, md = schema["fields"], schema["metadata"]
    if isinstance(node, dict):
        for key, child in list(node.items()):
            _fill_system_fields(child, schema, marketplace_id, language_tag,
                                f"{path}.{key}" if path else key)
        is_element = bool(re.search(r"\.\d+$", path))
        if is_element or "value" in node or "unit" in node or "media_location" in node:
            proto = re.sub(r"\.\d+", ".0", path)
            for suffix, fallback in (("marketplace_id", marketplace_id),
                                     ("language_tag", language_tag)):
                sp = f"{proto}.{suffix}"
                if suffix in node or sp not in fields:
                    continue
                meta = md.get(sp) or {}
                default = meta.get("default_") or (fields[sp].get("tipsOptions") or [None])[0]
                auto = fallback or default
                if auto:
                    node[suffix] = auto
    elif isinstance(node, list):
        for i, child in enumerate(node):
            _fill_system_fields(child, schema, marketplace_id, language_tag, f"{path}.{i}")


if __name__ == "__main__":
    import sys

    node_path = sys.argv[1] if len(sys.argv) > 1 else "2016930051/4117581051/10328995051/10329001051"
    site = sys.argv[2] if len(sys.argv) > 2 else "JP"
    s = fetch_schema(node_path, site)
    req = required_attributes(s)
    print(json.dumps({"category": s["category"], "schemaProductType": s["schemaProductType"],
                      "fields": len(s["fields"]), "requiredFields":
                      sum(1 for f in s["fields"].values() if f.get("required")),
                      "requiredAttributes": req}, ensure_ascii=False, indent=1))
