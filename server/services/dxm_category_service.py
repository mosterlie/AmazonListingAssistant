"""店小秘类目属性服务：分类名 → 类目节点 → 动态属性表单

给 ERP 录入页使用：
    describe("産業・研究開発用品›物流・保管用品›はしご・脚立›はしご")
    -> {"category": {...}, "groups": [...], "info": [...]}

解析优先级：
    1) 纯数字路径（2016930051/4117581051/...）→ 直接按 nodePath 查
    2) 名称路径（› / > / / 分隔）→ searchCategory 搜索末级，再按 nodePath 逐段比对
    3) 单个中文/日文词 → 搜索并挑叶子
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.dianxiaomi_product_api import DEFAULT_BASE, DEFAULT_UA, fetch_cookie_ua
from core.dxm_category_attr import fetch_schema
from core.dxm_product_builder import INFO_ATTRS, describe_form

_SEARCH = "/api/amazonProductSp/searchCategory.json"
_BY_PATH = "/api/amazonProductSp/getCategoryBySiteNodePath.json"

_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CACHE_TTL = 1800
_LOCK = threading.Lock()
_SPLIT_RE = re.compile(r"[›>＞»/／\\＼]+")


def _headers() -> Dict[str, str]:
    cookie, ua = fetch_cookie_ua()
    return {"Cookie": cookie, "User-Agent": ua or DEFAULT_UA,
            "Origin": DEFAULT_BASE, "Referer": DEFAULT_BASE + "/web/amazon/edit"}


def _post(path: str, data: Dict[str, Any]) -> Dict[str, Any]:
    resp = requests.post(DEFAULT_BASE + path, data=data, headers=_headers(), timeout=45)
    try:
        return resp.json()
    except Exception:
        raise RuntimeError(f"店小秘返回非 JSON（HTTP {resp.status_code}），可能登录态失效")


def _segments(text: str) -> List[str]:
    return [s.strip() for s in _SPLIT_RE.split(text or "") if s.strip()]


_PUNCT_RE = re.compile(r"[\s　・·･、，,。．.&＆/／\\|｜\-－―—~～()（）\[\]【】]+")


def _norm(text: str) -> str:
    """宽松归一：去括号内容、去标点空格、统一全角与大小写"""
    t = re.sub(r"[（(][^）)]*[）)]", "", text or "")
    return _PUNCT_RE.sub("", t).lower()


def _name_match(want: str, got: str) -> int:
    """0=不匹配 1=包含 2=完全一致（至少 4 个字才做包含判断，避免误命中）"""
    if not want or not got:
        return 0
    if want == got:
        return 2
    if len(want) >= 4 and len(got) >= 4 and (want in got or got in want):
        return 1
    return 0


def _split_bilingual(part: str) -> Tuple[str, str]:
    """把 'DIY・工具・ガーデン(DIY工具花园)' 拆成 (日文名, 中文名)"""
    m = re.match(r"^(.*?)[（(](.*)[)）]\s*$", part)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return part.strip(), ""


def _by_node_path(node_path: str, site: str) -> Dict[str, Any]:
    res = _post(_BY_PATH, {"site": site, "nodePath": node_path})
    if res.get("code") != 0 or not res.get("data"):
        raise ValueError(f"类目路径不存在: {node_path}")
    return res["data"]


def resolve_category(text: str, site: str = "JP") -> Dict[str, Any]:
    """分类文本 → 类目信息（含 nodePathId / categoryId / productType）"""
    text = (text or "").strip()
    if not text:
        raise ValueError("请先填写产品分类")

    # 1) 纯数字路径
    if re.fullmatch(r"[\d/]+", text):
        cat = _by_node_path(text, site)
        return {"id": cat.get("id"), "categoryId": cat.get("categoryId"),
                "name": cat.get("categoryName") or cat.get("chineseName"),
                "productType": cat.get("productType"),
                "nodePathId": cat.get("nodePathId") or text}

    segs = _segments(text)
    keyword = _split_bilingual(segs[-1])[0]
    res = _post(_SEARCH, {"site": site, "category": keyword})
    if res.get("code") != 0:
        raise ValueError(f"类目搜索失败: {res.get('msg')}")
    hits = res.get("data") or []
    if not hits:
        raise ValueError(f"没搜到分类「{keyword}」，请检查分类名称")

    want_segs = [_split_bilingual(x)[0] for x in segs]
    want_leaf = _norm(want_segs[-1])
    want_parents = [_norm(x) for x in want_segs[:-1]]

    scored: List[Tuple[int, int, int, Dict[str, Any]]] = []
    for hit in hits:
        parts = [p for p in (hit.get("nodePath") or "").split("/") if p]
        if not parts:
            continue
        bil = [_split_bilingual(p) for p in parts]
        leaf_score = max(_name_match(want_leaf, _norm(bil[-1][0])),
                         _name_match(want_leaf, _norm(bil[-1][1])))
        full = _norm("".join(x[0] for x in bil) + "".join(x[1] for x in bil))
        parent_hit = sum(1 for x in want_parents if len(x) >= 2 and x in full)
        score = leaf_score * 100 + parent_hit * 10 + (1 if hit.get("leafCategory") == 1 else 0)
        scored.append((score, leaf_score, parent_hit, hit))

    if not scored:
        raise ValueError(f"没搜到分类「{keyword}」")

    best = max(x[0] for x in scored)
    top = [x for x in scored if x[0] == best]
    if top[0][1] == 0:
        names = "、".join((h.get("categoryName") or "") for _, _, _, h in scored[:3])
        raise ValueError(
            f"分类「{text}」与搜索结果对不上（候选：{names}）。"
            f"请确认类目名，或用 › 分隔填写上级类目"
        )

    # 同分时优先精确命中，再优先叶子
    exact = [x for x in top if x[1] == 2]
    if exact:
        top = exact
    if len({h.get("nodePathId") for _, _, _, h in top}) > 1:
        leaves = [x for x in top if x[3].get("leafCategory") == 1]
        if len({h.get("nodePathId") for _, _, _, h in leaves}) == 1:
            top = leaves
        else:
            names = "、".join((h.get("categoryName") or "") for _, _, _, h in top[:3])
            raise ValueError(f"分类「{text}」匹配到多个类目（{names} 等），请填写更完整的层级")

    hit = top[0][3]
    return {"id": hit.get("id"), "categoryId": hit.get("categoryId"),
            "name": hit.get("categoryName"),
            "productType": hit.get("publishProductType") or hit.get("productType"),
            "nodePathId": hit.get("nodePathId"),
            "leaf": hit.get("leafCategory") == 1}


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        item = _CACHE.get(key)
    if not item:
        return None
    ts, data = item
    if time.time() - ts > _CACHE_TTL:
        return None
    return data


def _cache_set(key: str, data: Dict[str, Any]) -> None:
    with _LOCK:
        _CACHE[key] = (time.time(), data)


def category_from_node(node_path: str, site: str = "JP") -> Dict[str, Any]:
    """直接按 nodePathId 取类目（编辑商品时用，避免再按名称猜）"""
    c = _by_node_path(node_path, site)
    return {"id": c.get("id"), "categoryId": c.get("categoryId"),
            "name": c.get("categoryName") or c.get("chineseName"),
            "productType": c.get("productType"),
            "nodePathId": c.get("nodePathId") or node_path,
            "leaf": True}


def describe(text: str, site: str = "JP", node_path: str = "") -> Dict[str, Any]:
    """分类文本/节点 → 前端渲染用的动态属性表单（带缓存）

    node_path 优先：编辑商品时直接按库里的 nodePathId 取，不再依赖名称匹配。
    """
    if node_path:
        cat = category_from_node(node_path, site)
    else:
        cat = resolve_category(text, site)
    node_path = cat["nodePathId"]
    cache_key = f"{site}:{node_path}"

    cached = _cache_get(cache_key)
    if cached:
        return {**cached, "category": cat}

    form = describe_form(node_path, site)
    groups = []
    for name, group in form["groups"].items():
        fields = []
        for f in group["fields"]:
            fields.append({
                "path": f["path"], "label": f["label"], "label_zh": f["label_zh"],
                "type": f["type"], "required": f["required"],
                "options": f["options"], "option_labels": f["option_labels"],
                "kind": f["kind"], "unit_of": f["unit_of"],
                "max_length": f["max_length"],
            })
        groups.append({"group": name,
                       "title": group["title_zh"] or group["title"],
                       "title_en": group["title"],
                       "fields": fields})

    data = {
        "node_path": node_path,
        "schema_product_type": form["schemaProductType"],
        "required_attributes": [a["attr"] for a in form["required_attributes"]],
        # 顶部「产品信息」区的属性由标题/品牌/五点等字段提供，不算在类目属性卡片里
        "suggested": [f["path"] for f in form["suggested"]
                      if f["path"].split(".")[0] not in INFO_ATTRS],
        "groups": groups,
        "info": sorted(INFO_ATTRS),
    }
    _cache_set(cache_key, data)
    return {**data, "category": cat}


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


_SCHEMA_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def schema_of(node_path: str, site: str = "JP") -> Dict[str, Any]:
    """取类目 schema（带缓存；详情页展示属性标签用）"""
    key = f"{site}:{node_path}"
    with _LOCK:
        item = _SCHEMA_CACHE.get(key)
    if item and time.time() - item[0] <= _CACHE_TTL:
        return item[1]
    schema = fetch_schema(node_path, site)
    with _LOCK:
        _SCHEMA_CACHE[key] = (time.time(), schema)
    return schema


def _fmt_value(field: Dict[str, Any], value: Any) -> str:
    """枚举/布尔值翻译成页面上的日文选项文案"""
    labels = field.get("optionLabels") or {}
    if isinstance(value, bool):
        return labels.get("true" if value else "false") or ("是" if value else "否")
    text = str(value)
    opts = [str(o) for o in (field.get("options") or [])]
    if text in opts:
        return labels.get(text) or text
    return text


def attr_rows(node_path: str, attrs: Dict[str, Any], site: str = "JP") -> List[Dict[str, Any]]:
    """已保存的 category_attrs → 可展示的行（中文标签 + 友好值）

    - 单位字段并到数值行：`1.2 kilograms(キログラム)`
    - 跳过 marketplace_id / language_tag（系统字段）
    - 跳过「产品信息」区属性（标题/品牌/五点/描述/主图，详情页已有专门区块）
    """
    if not node_path or not attrs:
        return []
    try:
        schema = schema_of(node_path, site)
    except Exception:          # 网络/登录态异常时退化为原始键名展示，不影响详情页打开
        schema = {"fields": {}, "metadata": {}}
    fields = schema.get("fields") or {}
    metadata = schema.get("metadata") or {}
    attrs = {k: v for k, v in attrs.items() if v not in (None, "")}
    if not attrs:
        return []

    def skip(path: str) -> bool:
        if path.endswith((".marketplace_id", ".language_tag")):
            return True
        if fields.get(path, {}).get("hidden") or fields.get(path, {}).get("forbidden"):
            return True
        return path.split(".")[0] in INFO_ATTRS

    rows: List[Dict[str, Any]] = []
    used = set()
    ordered = [p for p in fields if p in attrs] + [p for p in attrs if p not in fields]
    for path in ordered:
        if path in used or skip(path):
            continue
        field = fields.get(path) or {}
        meta = metadata.get(path) or {}
        display = _fmt_value(field, attrs[path]) if field else str(attrs[path])
        # 数值 + 单位合并展示
        if path.endswith(".value"):
            unit_path = path[:-6] + ".unit"
            if unit_path in attrs:
                unit_field = fields.get(unit_path) or {}
                unit_label = (unit_field.get("optionLabels") or {}).get(str(attrs[unit_path]), "")
                display = f"{display} {attrs[unit_path]}" + (f"（{unit_label}）" if unit_label else "")
                used.add(unit_path)
        rows.append({
            "path": path,
            "label_zh": meta.get("tTitle") or "",
            "label": meta.get("title") or path.split(".")[0],
            "value": attrs[path],
            "display": display,
        })
    return rows


# ══════════════════════════════════════════════════════════════════════
# 类目属性下拉选项: 日文标签 → 中文翻译 (WorkBuddy 批量翻译 + SQLite 持久缓存)
# ══════════════════════════════════════════════════════════════════════
_LABEL_JA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")   # 含日文假名/汉字才翻译
_LABEL_MAX_TEXTS = 1000
_LABEL_MAX_LEN = 80
_LABEL_BATCH_ITEMS = 40
_LABEL_BATCH_CHARS = 700
_LABEL_PROMPT_TMPL = (
    "你是专业的日文到简体中文翻译，负责翻译亚马逊日本站商品分类属性的下拉选项名称。\n"
    "请把下面 JSON 数组里的每个日文选项翻译成简洁、准确、常用的简体中文名称（专有名词用通用译名，不要带括号说明或解释）。\n"
    "严格只输出一个 JSON 对象：键为输入数组中的原始日文文本（必须逐字一致，不可改动、增删键），值为对应的简体中文译文；"
    "不要输出任何解释、前缀或 markdown 代码块。\n\n"
)


def _label_norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _label_needs_translation(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and len(t) <= _LABEL_MAX_LEN and bool(_LABEL_JA_RE.search(t))


def _label_cache_get(texts: List[str]) -> Dict[str, str]:
    """从 SQLite 缓存读取已有译文 (读取异常不影响翻译流程)"""
    out: Dict[str, str] = {}
    try:
        from server.database import get_db_connection
        conn = get_db_connection()
        try:
            for i in range(0, len(texts), 400):
                chunk = texts[i:i + 400]
                marks = ",".join("?" for _ in chunk)
                for row in conn.execute(
                    f"SELECT source_text, zh_text FROM label_translations WHERE source_text IN ({marks})", chunk
                ):
                    out[row["source_text"]] = row["zh_text"]
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ 读取选项翻译缓存失败(忽略): {exc}")
    return out


def _label_cache_put(pairs: Dict[str, str]) -> None:
    """把新译文写入 SQLite 缓存 (失败不影响本次返回)"""
    if not pairs:
        return
    try:
        from server.database import get_db_connection
        conn = get_db_connection()
        try:
            conn.executemany(
                "INSERT INTO label_translations (source_text, zh_text, updated_at) "
                "VALUES (?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(source_text) DO UPDATE SET zh_text=excluded.zh_text, updated_at=CURRENT_TIMESTAMP",
                list(pairs.items())
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ 写入选项翻译缓存失败(忽略): {exc}")


def _label_batches(items: List[str]) -> List[List[str]]:
    batches, cur, chars = [], [], 0
    for t in items:
        add = len(t) + 4
        if cur and (len(cur) >= _LABEL_BATCH_ITEMS or chars + add > _LABEL_BATCH_CHARS):
            batches.append(cur)
            cur, chars = [], 0
        cur.append(t)
        chars += add
    if cur:
        batches.append(cur)
    return batches


def _label_translate_batch(batch: List[str]) -> Dict[str, str]:
    """WorkBuddy 批量翻译一批日文标签; 该批失败直接返回空(不阻断页面)"""
    import json as _json
    from server.services.workbuddy_service import chat as wb_chat, _extract_json

    prompt = _LABEL_PROMPT_TMPL + _json.dumps(batch, ensure_ascii=False)
    try:
        text, _usage = wb_chat(prompt, temperature=0.1, timeout=180)
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ WorkBuddy 翻译选项标签失败(本批跳过): {exc}")
        return {}
    obj = _extract_json(text) or {}
    out: Dict[str, str] = {}
    for src in batch:
        val = obj.get(src)
        if isinstance(val, str):
            val = _label_norm(val).strip('“”"\'「」『』')
            if val:
                out[src] = val
    return out


def translate_labels(texts: List[Any]) -> Dict[str, str]:
    """日文选项标签批量翻译成中文; 返回 {原始日文: 中文译文}

    - 仅处理含日文(假名/汉字)且未命中缓存的标签, 其余标签不返回(前端保持原文)
    - 未命中缓存的标签按批并发调用 WorkBuddy, 译文写回 SQLite 缓存
    """
    from concurrent.futures import ThreadPoolExecutor

    uniq: List[str] = []
    seen = set()
    for raw in texts or []:
        t = _label_norm(raw)
        if not _label_needs_translation(t) or t in seen:
            continue
        seen.add(t)
        uniq.append(t)
        if len(uniq) >= _LABEL_MAX_TEXTS:
            break
    if not uniq:
        return {}

    cached = _label_cache_get(uniq)
    missing = [t for t in uniq if t not in cached]
    if missing:
        batches = _label_batches(missing)
        found: Dict[str, str] = {}
        if batches:
            with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
                for part in pool.map(_label_translate_batch, batches):
                    found.update(part)
        # 模型偶发漏译个别标签: 对少量漏译项缩小批次补译一次
        still_missing = [t for t in missing if t not in found]
        if still_missing and len(still_missing) <= 30:
            retry_batches = [still_missing[i:i + 8] for i in range(0, len(still_missing), 8)]
            with ThreadPoolExecutor(max_workers=min(2, len(retry_batches))) as pool:
                for part in pool.map(_label_translate_batch, retry_batches):
                    found.update(part)
        if found:
            _label_cache_put(found)
            cached.update(found)
    return {t: cached[t] for t in uniq if t in cached}
