"""
商品维护 API 路由
"""
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, HTTPException, Query, Request, Depends, File, Form, UploadFile
from server.models.product_schemas import ProductCreateSchema, GenerateMatrixRequest
from server.services.product_service import ProductService
from server.dependencies import get_current_user, get_current_user_from_request
from server.services.rbac_service import require_perm

router = APIRouter(prefix="/api/products", tags=["商品维护"])


@router.post("/generate-matrix", summary="自动生成多变体笛卡尔积矩阵")
async def generate_matrix(req: GenerateMatrixRequest):
    """根据提交的颜色与尺寸选项，实时计算笛卡尔积变体组合矩阵"""
    matrix = ProductService.generate_variation_matrix(req)
    return {"code": 0, "msg": "生成成功", "data": matrix}


@router.get("/seq-numbers", summary="获取当前用户与品牌的自动编号 (Parent SKU / 型号 / 型号名称)")
async def get_seq_numbers(request: Request, brand: Optional[str] = Query(None)):
    """
    自动生成编号规则：
    1. Parent SKU = 登录用户名 + 用户创建的第几个品 (数字)
    2. 品番・型番 = 品牌
    3. モデル名 = 品牌 + 该品牌下的第几个品 (数字)
    """
    user = get_current_user_from_request(request)
    username = user.get("username", "admin") if user else "admin"
    seq_data = ProductService.get_next_sequence_numbers(username, brand or "")
    return {"code": 0, "msg": "获取成功", "data": seq_data}


@router.get("/filter-options", summary="获取商品列表筛选下拉可选项")
async def get_product_filter_options():
    """返回已录入商品的店铺、品牌与维护人列表，用于前端筛选器下拉菜单"""
    opts = ProductService.get_filter_options()
    return {"code": 0, "msg": "获取成功", "data": opts}


@router.post("/category-attributes", summary="按产品分类加载该类目的动态属性表单 (店小秘 schema)")
async def load_category_attributes(request: Request,
                                     user: Dict[str, Any] = Depends(get_current_user)):
    """录入页输入/修改「产品分类」时调用：解析分类 → 拉取店小秘该类目的属性定义

    请求体: {"category_name": "产业›物流›…›はしご", "site": "JP"}
    返回:   {"code":0,"data":{"category":{...},"groups":[...],"suggested":[...]}}
    """
    from server.services.dxm_category_service import describe as describe_category

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    name = (body.get("category_name") or "").strip()
    node_path = (body.get("node_path") or "").strip()
    site = (body.get("site") or "JP").strip()
    if not name and not node_path:
        return {"code": 400, "msg": "请先填写产品分类", "data": None}
    try:
        data = describe_category(name, site, node_path=node_path)
    except ValueError as ve:
        return {"code": 400, "msg": str(ve), "data": None}
    except Exception as exc:  # noqa: BLE001 - 网络/登录态/引擎问题统一提示
        return {"code": 500, "msg": f"类目属性加载失败: {exc}", "data": None}
    return {"code": 0, "msg": "加载成功", "data": data}


@router.post("/ai-prompt", summary="查看 AI 字段当前使用的 Ollama 提示词")
async def get_ai_prompt(request: Request):
    """根据模式与当前输入内容, 返回实际发送给本地 Ollama 的提示词 (供前端查看按钮展示)"""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    mode = (body.get("mode") or "").strip()
    title = (body.get("title") or "").strip()
    content = (body.get("content") or "").strip()

    if mode == "title_translation":
        text = title
    elif mode == "identifier":
        text = content
    elif mode == "identifier_translation":
        text = content
    elif mode == "bullets":
        # 五点描述生成: 仅依赖标题
        text = title
    else:
        raise HTTPException(status_code=400, detail=f"未知的处理模式: {mode}")

    if not text:
        raise HTTPException(status_code=400, detail="请先填写对应字段内容，再查看提示词！")

    if mode == "bullets":
        prompt = build_bullets_prompt(title)
    else:
        prompt = build_ai_prompt(mode, title, content)
    return {"code": 0, "msg": "获取成功", "data": {"mode": mode, "prompt": prompt}}


def build_ai_prompt(mode: str, title: str, content: str) -> str:
    """构建各模式的 Ollama 提示词 (与实际调用保持一致)"""
    if mode == "title_translation":
        return f"将如下标题内容翻译成对应的中文标题：\n{title}"
    if mode == "identifier":
        # 该小模型易输出思考链, 采用 JSON 强制输出模式 (实测稳定)
        return (
            "从商品标题中提炼一个核心商品名词，去掉品牌、尺寸、数量、材质等修饰词。"
            "例：JoJoMaman 婴儿浴巾 带帽 纯棉 75x75cm→婴儿浴巾，犬用厕所垫 4个套装 42x34cm→犬用厕所垫。"
            '以JSON格式输出：{"noun": "提炼词"}\n\n'
            f"标题：{content}"
        )
    if mode == "identifier_translation":
        # 中文指令翻译效果差, 改用英文指令 (实测输出更稳定); 与提炼规则同步: 保留用途对象, 只去品牌/尺寸/数量/材质
        return (
            "Translate the following Chinese product name into an English product name. "
            "Keep the purpose/object prefix (e.g. baby/dog/pet), only remove brand, size, quantity and material words. "
            "Examples: 婴儿浴巾→Baby Bath Towel, 犬用厕所垫→Dog Toilet Pad. "
            "Output ONLY the English name (Title Case, separated by spaces), nothing else.\n\n"
            f"Product name: {content}"
        )
    return ""


@router.post("/extract-identifier", summary="AI 提取标题翻译/商品标识/标识英文翻译 (本地 Ollama)")
async def extract_identifier_ai(request: Request):
    """
    本地 Ollama AI 文本处理, 支持三种模式 (mode):
    1. title_translation: 将商品标题翻译成中文标题 (prompt: 将如下标题内容翻译成对应的中文标题：)
    2. identifier: 将标题翻译内容提炼成一个中文词表述
    3. identifier_translation: 将商品标识翻译成英文
    """
    import json as _json
    import re as _re
    import urllib.request
    import asyncio

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    mode = (body.get("mode") or "title_translation").strip()
    title = (body.get("title") or "").strip()
    content = (body.get("content") or "").strip()

    if mode == "title_translation":
        if not title:
            raise HTTPException(status_code=400, detail="请先填写产品标题！")
    elif mode == "identifier":
        if not content:
            raise HTTPException(status_code=400, detail="请先完成标题翻译，再提炼商品标识！")
    elif mode == "identifier_translation":
        if not content:
            raise HTTPException(status_code=400, detail="请先填写商品标识，再翻译成英文！")
    else:
        raise HTTPException(status_code=400, detail=f"未知的处理模式: {mode}")

    prompt = build_ai_prompt(mode, title, content)

    OLLAMA_BASE = "http://127.0.0.1:11434"

    # 本地模型优先取管理台配置 (默认 qwen2.5:1.5b-instruct-q4_K_M), 未安装时回退自动识别
    from server.database import get_setting as _get_setting
    configured_model = (_get_setting("ai_ollama_model", "") or "").strip()
    model = ""
    def _probe_ollama_tags():
        with urllib.request.urlopen(f"{OLLAMA_BASE}/api/tags", timeout=5) as resp:
            return _json.loads(resp.read().decode("utf-8"))

    try:
        # 探测请求放入线程池: Ollama 未启动时同步等待 5s 会卡死事件循环
        tags = await asyncio.to_thread(_probe_ollama_tags)
        models = [m.get("name", "") for m in tags.get("models", []) if m.get("name")]
        if configured_model:
            matched = [m for m in models if m.lower() == configured_model.lower() or m.split(":")[0].lower() == configured_model.lower()]
            model = matched[0] if matched else configured_model
        else:
            preferred = [m for m in models if "qwen2.5:1.5b" in m.lower()]
            model = (preferred or models)[0] if models else ""
    except Exception:
        model = configured_model  # Ollama 不可达时仍尝试用配置的模型名调用, 由后续请求报错
    if not model:
        raise HTTPException(status_code=503, detail="本地 Ollama 服务不可用或未安装任何模型，请先启动 Ollama！")

    payload = _json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": False,
        # 商品标识提炼用 JSON 强制输出, 避免小模型输出思考链
        **({"format": "json"} if mode == "identifier" else {}),
        "options": {"temperature": 0.1, "num_predict": 512}
    }).encode("utf-8")

    try:
        req = urllib.request.Request(
            f"{OLLAMA_BASE}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"}
        )

        def _call_ollama():
            with urllib.request.urlopen(req, timeout=90) as resp:
                return _json.loads(resp.read().decode("utf-8"))

        # 阻塞式 HTTP 调用放入线程池, 避免卡死 FastAPI 事件循环 (否则整个服务无法响应其他请求)
        result = await asyncio.to_thread(_call_ollama)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"调用本地 Ollama 失败: {str(e)}")

    raw = result.get("response", "") or ""
    # 思考型模型: 优先取 </think> 之后的内容, 再去除成对 <think> 标签
    if "</think>" in raw:
        raw = raw.split("</think>", 1)[1]
    raw = _re.sub(r"<think>.*?</think>", "", raw, flags=_re.S)

    answer = ""
    # JSON 强制输出模式: 直接解析 noun 字段
    if mode == "identifier":
        try:
            parsed = _json.loads(raw)
            noun = str(parsed.get("noun") or "").strip()
            if noun:
                answer = noun
        except Exception:
            pass

    # 解析答案: 取最后一个非空行 (模型可能先解释后作答), 去除引号与装饰符
    if not answer:
        candidate_lines = [
            l.strip().strip('"“”\'「」『』').strip("-•* ").strip()
            for l in raw.splitlines() if l.strip()
        ]
        answer = candidate_lines[-1] if candidate_lines else ""
    if not answer:
        # 兜底: 提取末尾引号内的短语
        m = _re.findall(r'"([^"]{2,60})"', raw)
        answer = m[-1].strip() if m else ""
    if len(answer) > 200:
        answer = answer[:200].rstrip()

    if not answer:
        raise HTTPException(status_code=500, detail="AI 未返回有效结果，请手动填写")
    # 商品标识英文翻译: 仅保留英文字母并 Title Case 连写 (如 Dog-Shaped Toilet -> DogShapedToilet)
    if mode == "identifier_translation":
        answer = _re.sub(r"[^A-Za-z]", "", answer.title())

    return {"code": 0, "msg": "处理成功", "data": {"result": answer, "mode": mode, "model": model}}


def build_bullets_prompt(title: str) -> str:
    """构建五点描述生成提示词 (与录入页 DeepSeek 助手 buildJapaneseDescAiPrompt 保持一致)"""
    return (
        "你是一位资深亚马逊日本的卖家文案专家，擅长撰写详实、有说服力的日文商品五点描述。"
        "请基于这个品的日文标题，生成标准的5条日语五点描述，要求如下：\n"
        "1. 【条数硬性约束】日文版必须且只能输出 5 条（编号 1. 2. 3. 4. 5.），中文翻译同样必须且只能输出 5 条，与日文版一一对应，严禁少于 5 条、多于 5 条或输出任何额外说明文字；\n"
        "2. 每条围绕一个不同的卖点，从材质、设计、功能、清洁保养、使用场景等角度分别展开，内容不得重复；\n"
        "3. 每条以「【卖点】」开头（如【素材】【設計】【機能】【お手入れ】【シーン】），后接一段完整、详实的日文描述；\n"
        "4. 【内容质量硬性约束】每条必须是 50-100 字的完整日文句子（含标点），要包含：具体的功能/材质说明 + 带给买家的实际好处。"
        "严禁只输出几个词或短语！例如「【素材】人工芝」是不合格的，合格示例："
        "「【素材】丈夫で通気性の良い人工芝を採用しており、ペットの足元にやさしく、匂いが残りにくく、長期間清潔にご使用いただけます。」；\n"
        "5. 除以下指定格式外，不要输出任何其他内容（包括开场白、结尾、解释）。\n"
        "输出格式（严格遵守，日文版 5 条、中文翻译 5 条，共 10 行）：\n"
        "一、日文版\n"
        "&&&&&&&&&&&&&&&&&&&\n"
        "1. xxx\n2. xxx\n3. xxx\n4. xxx\n5. xxx\n"
        "&&&&&&&&&&&&&&&&&&&\n"
        "二、中文翻译\n"
        "1. xxx\n2. xxx\n3. xxx\n4. xxx\n5. xxx\n"
        f"具体标题如下：{title}"
    )


@router.post("/generate-bullets", summary="AI 生成日文五点描述 (管理台配置的大模型)")
async def generate_bullets_ai(request: Request):
    """输入标题后自动调用大模型生成日文五点描述与中文翻译, 提示词与 DeepSeek 助手一致"""
    import json as _json
    import urllib.request

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    title = (body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="请先填写产品标题！")

    # 读取管理台 AI 配置 (与管理台默认值保持一致)
    from server.database import get_setting
    bullets_enabled = bool(get_setting("ai_generate_bullets_enabled", False))
    if not bullets_enabled:
        raise HTTPException(status_code=400, detail="系统管理未开启大模型生成五点描述配置 (默认为否)，请先前往「系统管理」开启后再使用！")

    source = (get_setting("ai_bullets_source", "") or "").strip().lower()
    if source not in ("local", "public"):
        source = "public"
    ollama_model = (get_setting("ai_ollama_model", "") or "").strip() or "qwen2.5:1.5b-instruct-q4_K_M"
    base_url = ((get_setting("ai_api_base_url", "") or "").strip() or "https://api.deepseek.com").rstrip("/")
    model = (get_setting("ai_model_name", "") or "").strip() or "deepseek-v4-flash"
    api_key = (get_setting("ai_api_key", "") or "").strip() or "sk-44d5b47efaa64e3a967efc0c8fc05ce2"
    if source == "public" and not api_key:
        raise HTTPException(status_code=503, detail="未配置大模型 API Key，请前往管理台配置！")

    # 提示词与录入页 DeepSeek 助手 (buildJapaneseDescAiPrompt) 保持一致
    prompt = build_bullets_prompt(title)

    import asyncio as _asyncio
    import time as _time

    def _call_llm():
        """阻塞式调用大模型 (在独立线程中执行, 避免卡死事件循环); 返回 (回复文本, 模型名, token用量dict)"""
        if source == "local":
            ollama_payload = _json.dumps({
                "model": ollama_model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.7, "num_predict": 1024}
            }).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                data=ollama_payload,
                headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=180) as resp:
                result = _json.loads(resp.read().decode("utf-8"))
            # Ollama token 统计字段
            usage = {
                "prompt_tokens": int(result.get("prompt_eval_count") or 0),
                "completion_tokens": int(result.get("eval_count") or 0)
            }
            usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
            return result.get("response", "") or "", ollama_model, usage
        # 公共大模型 API (OpenAI 兼容); deepseek-v4 系列默认开启思考模式且思考 token 计入 completion_tokens,
        # 五点描述为固定模板任务无需深度推理, 显式关闭 thinking 以大幅降低 token 消耗
        payload = _json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.7,
            "stream": False,
            "thinking": {"type": "disabled"}
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            result = _json.loads(resp.read().decode("utf-8"))
        content = (result.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
        usage = result.get("usage") or {}
        return content, model, {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0)
        }

    started_at = _time.monotonic()
    status, error_detail, usage = "success", "", {}
    try:
        raw, model_used, usage = await _asyncio.to_thread(_call_llm)
    except Exception as e:
        status, error_detail = "error", str(e)[:2000]
        raw, model_used = "", model
    duration_ms = int((_time.monotonic() - started_at) * 1000)

    # 记录本次大模型调用日志 (成功与失败均记录, 用于 token 统计与排查)
    try:
        from server.database import get_db_connection
        user = get_current_user_from_request(request)
        username = user.get("username", "") if user else ""
        log_conn = get_db_connection()
        try:
            log_conn.execute("""
                INSERT INTO llm_call_logs (scene, source, model, title, prompt, response, status, error_detail,
                                           prompt_tokens, completion_tokens, total_tokens, duration_ms, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                "bullets", source, model_used, title, prompt, raw[:20000] if raw else "",
                status, error_detail,
                usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), usage.get("total_tokens", 0),
                duration_ms, username
            ))
            log_conn.commit()
        finally:
            log_conn.close()
    except Exception as log_err:
        print(f"[LLM日志] 写入失败(不影响主流程): {log_err}")

    if status == "error":
        raise HTTPException(status_code=502, detail=f"调用大模型失败: {error_detail}")

    if not raw.strip():
        raise HTTPException(status_code=500, detail="大模型未返回有效内容，请重试或手动生成")

    return {"code": 0, "msg": "生成成功", "data": {"raw": raw, "model": model_used, "source": source}}


# ──────────────────────────────────────────────────────────────
# 描述信息「自动生成」: 用「生成提示词」的提示词调用 WorkBuddy 大模型生成 5 条五点描述,
# 并逐条调用 WorkBuddy 翻译成中文
# ──────────────────────────────────────────────────────────────
def _parse_bullets_and_translations(raw: str) -> Dict[str, Any]:
    """从大模型回复中提取日文五点描述与中文翻译段 (与前端 extractAmpersandSection 规则兼容)"""
    import re

    text = (raw or "").strip()
    if not text:
        return {"bullets": [], "chinese_translations": []}

    lines = [l.strip() for l in text.splitlines()]

    def _clean_item(line: str) -> str:
        s = re.sub(r'^\d+[\.、\s\-]+', '', (line or "").strip()).strip()
        return s.strip('“”"\'「」『』')

    def _is_sep(line: str) -> bool:
        s = re.sub(r"\s+", "", line or "")
        return bool(re.fullmatch(r"[&\-=*]{2,}", s)) or s.startswith("&")

    # 1. 优先解析 &&&& 包围的日文段
    bullets = []
    in_amp = False
    for line in lines:
        s = re.sub(r"\s+", "", line)
        if re.fullmatch(r"&{2,}", s):
            if not in_amp:
                in_amp = True
                continue
            break
        if in_amp and line:
            item = _clean_item(line)
            if item:
                bullets.append(item)

    # 2. 备选: 「一、日文版」到「二、中文翻译」之间的段落
    if not bullets and any(("日文版" in l or "日本語版" in l) for l in lines):
        in_jp = False
        for line in lines:
            if "日文版" in line or "日本語版" in line:
                in_jp = True
                continue
            if in_jp and ("中文翻译" in line or "二、" in line or "翻訳" in line):
                break
            if in_jp:
                if not line or _is_sep(line):
                    continue
                item = _clean_item(line)
                if item:
                    bullets.append(item)

    # 3. 兜底: 普通多行文本
    if not bullets:
        for line in lines:
            if not line or _is_sep(line):
                continue
            if any(tag in line for tag in ("日文版", "日本語版", "中文翻译", "一、", "二、", "翻訳")):
                continue
            item = _clean_item(line)
            if item:
                bullets.append(item)

    # 中文翻译段
    chinese = []
    split_match = None
    for pat in (r"二[、.·\s]*中文翻译", r"中文翻译[:：]?", r"翻訳[:：]?"):
        m = re.search(pat, text)
        if m:
            split_match = m
            break
    if split_match:
        cn_part = text[split_match.end():]
        for line in cn_part.splitlines():
            line = line.strip()
            if not line or _is_sep(line):
                continue
            item = _clean_item(line)
            if item:
                chinese.append(item)

    return {"bullets": bullets[:5], "chinese_translations": chinese[:5]}


def _workbuddy_chat(prompt: str, *, temperature: float = 0.7, timeout: int = 180) -> Dict[str, Any]:
    """调用 WorkBuddy 大模型 (OpenAI 兼容流式网关，配置取系统设置/内置默认)，返回 {content, model, usage}"""
    from server.config import WORKBUDDY_MODEL
    from server.database import get_setting
    from server.services.workbuddy_service import chat as wb_chat, WorkBuddyError

    model = (get_setting("workbuddy_model", "") or "").strip() or WORKBUDDY_MODEL
    try:
        content, usage = wb_chat(prompt, temperature=temperature, timeout=timeout)
    except WorkBuddyError as exc:
        raise RuntimeError(f"WorkBuddy 接口调用失败: {exc}")
    return {"content": content or "", "model": model, "usage": usage or {}}


def _write_llm_call_log(scene: str, source: str, model: str, title: str, prompt: str, response: str,
                        status: str, error_detail: str, usage: Dict[str, Any], duration_ms: int,
                        created_by: str) -> None:
    """写入大模型调用日志 (失败不影响主流程)"""
    try:
        from server.database import get_db_connection
        conn = get_db_connection()
        try:
            conn.execute("""
                INSERT INTO llm_call_logs (scene, source, model, title, prompt, response, status, error_detail,
                                           prompt_tokens, completion_tokens, total_tokens, duration_ms, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                scene, source, model, title, prompt, (response or "")[:20000],
                status, error_detail,
                int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)),
                int(usage.get("total_tokens", 0)), duration_ms, created_by
            ))
            conn.commit()
        finally:
            conn.close()
    except Exception as log_err:
        print(f"[LLM日志] 写入失败(不影响主流程): {log_err}")


def _translate_bullets_via_workbuddy(bullets, title: str, username: str):
    """逐条调用 WorkBuddy 把每条日文五点描述翻译成中文 (并发执行、按原顺序返回结果列表)"""
    import re
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    def _translate_one(item):
        idx, bullet = item
        prompt = (
            "你是专业的日中翻译。请将下面这条日文商品五点描述完整、准确地翻译成简体中文。\n"
            "要求：只输出中文译文本身，不要序号、引号、前缀、解释或其他多余文字。\n\n"
            f"{bullet}"
        )
        started = _time.monotonic()
        try:
            res = _workbuddy_chat(prompt, temperature=0.3, timeout=150)
            content = res.get("content") or ""
            text = " ".join(l.strip() for l in content.splitlines() if l.strip())
            text = re.sub(r'^\d+[\.、\s\-]+', '', text).strip().strip('“”"\'「」『』')
            return {
                "index": idx, "text": text,
                "status": "success" if text else "error",
                "error": "" if text else "模型未返回中文译文",
                "usage": res.get("usage") or {}, "model": res.get("model") or "",
                "duration_ms": int((_time.monotonic() - started) * 1000), "prompt": prompt,
            }
        except Exception as exc:
            return {
                "index": idx, "text": "", "status": "error", "error": str(exc)[:2000],
                "usage": {}, "model": "", "prompt": prompt,
                "duration_ms": int((_time.monotonic() - started) * 1000),
            }

    if not bullets:
        return []
    with ThreadPoolExecutor(max_workers=min(5, len(bullets))) as pool:
        results = list(pool.map(_translate_one, list(enumerate(bullets))))
    results.sort(key=lambda r: r["index"])
    for r in results:
        _write_llm_call_log(
            "bullets_translate", "workbuddy", r.get("model") or "", title, r.get("prompt", ""),
            r.get("text", ""), r["status"], r.get("error", ""),
            r.get("usage") or {}, int(r.get("duration_ms", 0)), username
        )
    return results


def _generate_bullets_and_translate(prompt: str, title: str, username: str) -> Dict[str, Any]:
    """调用 WorkBuddy 生成五点描述，再逐条翻译成中文"""
    import time

    started = time.monotonic()
    raw, model_used, usage = "", "", {}
    try:
        gen = _workbuddy_chat(prompt, temperature=0.7, timeout=180)
        raw = gen.get("content") or ""
        model_used = gen.get("model") or ""
        usage = gen.get("usage") or {}
        if not raw.strip():
            raise RuntimeError("WorkBuddy 未返回有效内容，请重试或手动生成")
    except Exception as exc:
        error_detail = str(exc)[:2000]
        _write_llm_call_log(
            "bullets_auto", "workbuddy", model_used, title, prompt, raw, "error", error_detail,
            usage, int((time.monotonic() - started) * 1000), username
        )
        raise RuntimeError(f"调用 WorkBuddy 生成五点描述失败: {error_detail}")

    _write_llm_call_log(
        "bullets_auto", "workbuddy", model_used, title, prompt, raw, "success", "",
        usage, int((time.monotonic() - started) * 1000), username
    )

    parsed = _parse_bullets_and_translations(raw)
    bullets = parsed["bullets"]
    if not bullets:
        raise RuntimeError("WorkBuddy 返回结果中未解析到五点描述，请重试或手动生成")
    fallback_cn = parsed["chinese_translations"]

    translated = _translate_bullets_via_workbuddy(bullets, title, username)
    chinese = []
    for i, r in enumerate(translated):
        text = (r.get("text") or "").strip()
        if not text and i < len(fallback_cn):
            text = fallback_cn[i]
        chinese.append(text)

    return {
        "bullets": bullets,
        "chinese_translations": chinese,
        "raw": raw,
        "model": model_used,
        "source": "workbuddy",
    }


@router.post("/generate-bullets-auto", summary="描述信息自动生成: 用提示词调用 WorkBuddy 生成 5 条五点描述并逐条翻译中文")
async def generate_bullets_auto(request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    """录入页「描述信息 → 自动生成」按钮调用:

    1. 接收前端「生成提示词」按钮取得的提示词 (未传时服务端按标题回退生成同一提示词)
    2. 调用 WorkBuddy 大模型 (配置取系统管理 → WorkBuddy 大模型) 生成 5 条日文五点描述
    3. 逐条调用 WorkBuddy 将日文描述翻译成中文，返回与五点一一对应的中文译文
    """
    import asyncio

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    title = (body.get("title") or "").strip()
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        if not title:
            raise HTTPException(status_code=400, detail="请先填写产品标题！")
        prompt = build_bullets_prompt(title)

    username = (user or {}).get("username", "")
    try:
        data = await asyncio.to_thread(_generate_bullets_and_translate, prompt, title, username)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"code": 0, "msg": "生成成功", "data": data}


@router.post("/translate-option-labels", summary="类目属性下拉选项: 日文标签批量翻译中文（WorkBuddy，带持久缓存）")
async def translate_option_labels(request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    """录入页加载类目属性后调用: 把下拉选项中的日文标签批量翻译成中文

    请求体: {"texts": ["いいえ", "はい", ...]}
    返回:   {"code":0,"data":{"いいえ":"否","はい":"是",...}}
    - 仅翻译含日文(假名/汉字)的标签，纯英文/代码不返回，由前端保持原文
    - 译文写入 label_translations 表永久缓存，同一标签全站只调用一次 WorkBuddy
    """
    import asyncio

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    texts = body.get("texts")
    if not isinstance(texts, list):
        raise HTTPException(status_code=400, detail="texts 必须为字符串数组")

    from server.services.dxm_category_service import translate_labels
    try:
        data = await asyncio.to_thread(translate_labels, texts)
    except Exception as exc:  # noqa: BLE001 - 翻译失败不阻断表单渲染
        return {"code": 0, "msg": f"翻译失败，保持原文显示: {exc}", "data": {}}
    return {"code": 0, "msg": "获取成功", "data": data}


# ──────────────────────────────────────────────────────────────
# 类目属性「材料/素材」: 基于商品标题由大模型分析主要材质 (日文) + 中文解释
# ──────────────────────────────────────────────────────────────
_MATERIAL_ANALYSIS_CACHE: Dict[str, Dict[str, str]] = {}


def _analyze_material_by_title(title: str, candidates: list, username: str) -> Dict[str, str]:
    """WorkBuddy 根据商品标题判断主要材质: 返回 {material_ja, material_zh} (同标题结果进程内缓存)"""
    import time
    from server.services.workbuddy_service import _extract_json

    key = f"{title}\x00{'|'.join(candidates[:60])}"
    cached = _MATERIAL_ANALYSIS_CACHE.get(key)
    if cached:
        return dict(cached)

    prompt = (
        "你是亚马逊日本站商品信息助手。请根据下面的商品标题，判断该商品的主要材质"
        "（用于亚马逊日本站类目属性「素材 / 材料」）。\n\n"
        f"商品标题：{title}\n\n"
    )
    if candidates:
        prompt += (
            "可选标准材质（日文）：" + "、".join(candidates) + "\n"
            "优先从上述标准材质中选出最贴切的一项，并原样使用其日文写法；"
            "若标题明显属于其它材质且列表中没有，可使用常见日文材质词。\n"
        )
    prompt += (
        "要求：\n"
        "1. material_ja：只填写日文材质名称（一个主要材质，不要数量词、颜色、品牌或解释）。\n"
        "2. material_zh：对应的简体中文解释（材质中文名 + 简短说明，不超过 40 字）。\n"
        '严格只输出一个 JSON 对象：{"material_ja":"...","material_zh":"..."}，'
        "不要输出任何额外文字或 markdown 代码块。"
    )

    started = time.monotonic()
    raw, model_used, usage = "", "", {}
    status, error_detail = "success", ""
    try:
        gen = _workbuddy_chat(prompt, temperature=0.1, timeout=150)
        raw = gen.get("content") or ""
        model_used = gen.get("model") or ""
        usage = gen.get("usage") or {}
        obj = _extract_json(raw) or {}
        material_ja = str(obj.get("material_ja") or "").strip()
        material_zh = str(obj.get("material_zh") or "").strip()
        if not material_ja:
            raise RuntimeError("WorkBuddy 未返回有效的日文材质")
        data = {"material_ja": material_ja[:80], "material_zh": material_zh[:200]}
        _MATERIAL_ANALYSIS_CACHE[key] = data
        if len(_MATERIAL_ANALYSIS_CACHE) > 500:
            for old_key in list(_MATERIAL_ANALYSIS_CACHE)[:100]:
                _MATERIAL_ANALYSIS_CACHE.pop(old_key, None)
        return dict(data)
    except Exception as exc:
        status, error_detail = "error", str(exc)[:2000]
        raise RuntimeError(f"分析商品材质失败: {error_detail}")
    finally:
        _write_llm_call_log(
            "material_analyze", "workbuddy", model_used, title, prompt, raw, status, error_detail,
            usage, int((time.monotonic() - started) * 1000), username
        )


@router.post("/analyze-material", summary="类目属性「材料/素材」: 基于商品标题分析主要材质（日文 + 中文解释）")
async def analyze_material(request: Request, user: Dict[str, Any] = Depends(get_current_user)):
    """录入页类目属性加载「材料/素材」字段后调用

    请求体: {"title": "商品标题", "candidates": ["アクリル", ...]}  (candidates 可选，为该类目标准材质列表)
    返回:   {"code":0,"data":{"material_ja":"日文材质","material_zh":"中文解释"}}
    """
    import asyncio

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须为 JSON")

    title = (body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="请先填写产品标题！")

    candidates = []
    candidates_raw = body.get("candidates") or []
    if isinstance(candidates_raw, list):
        for item in candidates_raw:
            s = str(item or "").strip()
            if s and len(s) <= 60 and s not in candidates:
                candidates.append(s)
            if len(candidates) >= 100:
                break

    username = (user or {}).get("username", "")
    try:
        data = await asyncio.to_thread(_analyze_material_by_title, title, candidates, username)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc))
    return {"code": 0, "msg": "分析成功", "data": data}


# ──────────────────────────────────────────────────────────────
# 变体明细「智能解析 SKU 尺寸」: 从聊天记录文本/图片中由 WorkBuddy 解析
# 各 SKU 的商品本身尺寸重量 + 打包后尺寸重量
# ──────────────────────────────────────────────────────────────
_SKU_SPEC_SYSTEM_PROMPT = "你是跨境电商与物流数据整理专家，只输出合法 JSON，不输出任何解释或 markdown 代码块。"
_SKU_SPEC_PROMPT_PREFIX = """请从下面提供的聊天记录文本和/或图片中，解析出所有出现的 SKU（商品规格/编码/款式），并提取每个 SKU 的两组尺寸与重量：
1. 商品本身（未打包 / 裸品 / 单品 / 净重）的长、宽、高、重量；
2. 打包后（含包装 / 外箱 / 发货打包 / 毛重）的长、宽、高、重量。

规则：
- 所有长度统一换算为厘米(cm)：mm÷10、m×100、cm保持、英寸×2.54；重量统一换算为千克(kg)：g÷1000、斤×0.5、磅×0.4536、盎司×0.02835、kg保持。
- 每个 SKU 输出一条；如果多个 SKU 共用同一组尺寸，也要拆分为每个 SKU 分别输出完整记录。
- sku 字段填写 SKU 编码/货号本身（保留原文大小写和符号）；如果原文没有 SKU 编码、只有颜色/尺码/规格名称，则用规格名称作为 sku；不要把颜色、尺码等修饰混进已有的 SKU 编码中。同一 SKU 多处出现时合并为一条，优先采用更完整/更新的数值。
- 区分「商品本身尺寸」和「打包后尺寸」：带有 打包/包装/外箱/发货/纸箱/含包装/package 的描述归入 package；带有 裸品/单品/商品本身/未包装/净重 的归入 product。只有一组数据时，另一组字段填 null。
- 原文未提及或无法确定的字段填 null，不要编造。
- notes 记录无法归属到具体 SKU 的补充信息或换算说明，没有则为空数组。

严格只输出一个 JSON 对象，格式如下（不要 markdown 代码块）：
{"items":[{"sku":"SKU编码/名称","product":{"length_cm":null,"width_cm":null,"height_cm":null,"weight_kg":null},"package":{"length_cm":null,"width_cm":null,"height_cm":null,"weight_kg":null}}],"notes":[]}

聊天记录/文本：
"""


def _sku_spec_num(value: Any) -> Optional[float]:
    """解析模型返回的数值 (允许数字字符串，非正数/无效返回 None)"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
    else:
        import re
        s = str(value).strip().replace(",", ".")
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        if not m:
            return None
        f = float(m.group(0))
    if f != f or f <= 0:
        return None
    return round(f, 3)


def _sku_spec_norm_dims(node: Any) -> Dict[str, Optional[float]]:
    node = node if isinstance(node, dict) else {}

    def pick(*keys):
        for k in keys:
            if k in node and node.get(k) not in (None, ""):
                return node.get(k)
        return None

    return {
        "length_cm": _sku_spec_num(pick("length_cm", "length", "l", "长", "长度")),
        "width_cm": _sku_spec_num(pick("width_cm", "width", "w", "宽", "宽度")),
        "height_cm": _sku_spec_num(pick("height_cm", "height", "h", "高", "高度")),
        "weight_kg": _sku_spec_num(pick("weight_kg", "weight", "wt", "重", "重量")),
    }


def _normalize_sku_spec_result(obj: Any, raw: str) -> Dict[str, Any]:
    """校验并规范化 WorkBuddy 返回的 SKU 尺寸 JSON (按 SKU 合并去重)"""
    if not isinstance(obj, dict):
        raise RuntimeError("模型返回内容不是合法 JSON")
    rows = obj.get("items")
    if not isinstance(rows, list):
        raise RuntimeError("模型返回 JSON 缺少 items 数组")

    merged: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    def ensure(sku: str) -> Dict[str, Any]:
        if sku not in merged:
            merged[sku] = {
                "sku": sku,
                "product": {"length_cm": None, "width_cm": None, "height_cm": None, "weight_kg": None},
                "package": {"length_cm": None, "width_cm": None, "height_cm": None, "weight_kg": None},
            }
            order.append(sku)
        return merged[sku]

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        sku = str(row.get("sku") or row.get("SKU") or row.get("code") or row.get("name") or "").strip()
        prod_node = row.get("product")
        if not isinstance(prod_node, dict):
            prod_node = row.get("product_size") or row.get("item") or row.get("裸品") or {}
        pack_node = row.get("package")
        if not isinstance(pack_node, dict):
            pack_node = row.get("packaged") or row.get("package_size") or row.get("packaging") or row.get("打包") or {}
        product = _sku_spec_norm_dims(prod_node)
        package = _sku_spec_norm_dims(pack_node)
        has_data = any(v is not None for v in product.values()) or any(v is not None for v in package.values())
        if not sku:
            if not has_data:
                continue
            sku = f"未识别SKU#{idx + 1}"
        rec = ensure(sku)
        for grp, dims in (("product", product), ("package", package)):
            for k, v in dims.items():
                if v is not None and rec[grp][k] is None:
                    rec[grp][k] = v

    items = [merged[s] for s in order]
    if not items:
        raise RuntimeError("未从内容中解析到任何 SKU 尺寸信息，请补充更清晰的文本或图片后重试")

    notes_raw = obj.get("notes")
    notes: List[str] = []
    if isinstance(notes_raw, str) and notes_raw.strip():
        notes = [notes_raw.strip()]
    elif isinstance(notes_raw, list):
        notes = [str(x).strip() for x in notes_raw if str(x or "").strip()]
    return {"items": items, "notes": notes[:20], "raw": raw}


def _parse_sku_specs_via_workbuddy(text: str, image_items: list, username: str) -> Dict[str, Any]:
    """调用 WorkBuddy (文本 / 图片多模态) 解析 SKU 尺寸并规范化返回"""
    import time
    from server.config import WORKBUDDY_MODEL
    from server.database import get_setting
    from server.services.workbuddy_service import chat_with_image_items, _extract_json

    model = (get_setting("workbuddy_model", "") or "").strip() or WORKBUDDY_MODEL
    prompt = _SKU_SPEC_PROMPT_PREFIX + (text if text else "（无文本，仅根据附图解析）")
    if image_items:
        prompt += f"\n\n（另附 {len(image_items)} 张图片，请结合图片中的文字/表格/聊天记录一起解析）"

    started = time.monotonic()
    raw, usage = "", {}
    status, error_detail = "success", ""
    title_for_log = text[:120] if text else f"图片解析({len(image_items)}张)"
    try:
        raw, usage = chat_with_image_items(
            prompt, image_items, system=_SKU_SPEC_SYSTEM_PROMPT, temperature=0.1, timeout=240
        )
        obj = _extract_json(raw)
        normalized = _normalize_sku_spec_result(obj, raw)
        return {"items": normalized["items"], "notes": normalized["notes"], "raw": raw, "model": model}
    except Exception as exc:  # noqa: BLE001
        status, error_detail = "error", str(exc)[:2000]
        raise RuntimeError(f"解析 SKU 尺寸失败: {error_detail}")
    finally:
        _write_llm_call_log(
            "sku_spec_parse", "workbuddy", model, title_for_log, prompt, raw, status, error_detail,
            usage or {}, int((time.monotonic() - started) * 1000), username
        )


@router.post("/parse-sku-specs", summary="解析聊天记录/图片中的 SKU 商品尺寸与打包尺寸（WorkBuddy 大模型）")
async def parse_sku_specs(
    text: str = Form(""),
    images: Optional[List[UploadFile]] = File(None),
    user: Dict[str, Any] = Depends(get_current_user),
):
    """变体明细表格区域「智能解析 SKU 尺寸」弹框调用

    请求: multipart/form-data
      - text: 聊天记录 / 文本 (可选)
      - images: 图片文件 (可选，可多张，最多 6 张，单张 <= 8MB)
    返回: {"code":0,"data":{"items":[{"sku","product":{length_cm,width_cm,height_cm,weight_kg},
                                                   "package":{length_cm,width_cm,height_cm,weight_kg}}],
                            "notes":[],"raw":...,"model":...}}
    """
    import asyncio
    import mimetypes

    text = (text or "").strip()
    if len(text) > 50000:
        raise HTTPException(status_code=400, detail="文本内容过长（最多 50000 字符），请精简后重试")

    image_items = []
    files = list(images or [])
    if len(files) > 6:
        raise HTTPException(status_code=400, detail="最多上传 6 张图片")
    for f in files:
        raw_bytes = await f.read()
        if not raw_bytes:
            continue
        fname = f.filename or "image"
        if len(raw_bytes) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail=f"图片「{fname}」超过 8MB 上限，请压缩后重试")
        mime = (f.content_type or "").split(";")[0].strip().lower()
        if not mime.startswith("image/"):
            mime = (mimetypes.guess_type(fname)[0] or "").lower()
        if not mime.startswith("image/"):
            raise HTTPException(status_code=400, detail=f"「{fname}」不是有效的图片文件")
        image_items.append((raw_bytes, mime))

    if not text and not image_items:
        raise HTTPException(status_code=400, detail="请粘贴聊天记录文本或上传图片后再解析！")

    username = (user or {}).get("username", "")
    try:
        data = await asyncio.to_thread(_parse_sku_specs_via_workbuddy, text, image_items, username)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc))
    return {"code": 0, "msg": "解析成功", "data": data}


@router.post("", summary="保存/创建商品与变体信息 (需「商品新建」按钮权限)")
async def create_product(data: ProductCreateSchema, request: Request,
                         user: Dict[str, Any] = Depends(require_perm("product:create"))):
    """保存商品完整信息至本地数据库，维护人取当前登录账号"""
    username = user.get("username", "admin") if user else "admin"
    try:
        product = ProductService.create_product(data, created_by=username)
    except ValueError as ve:
        # 标题重复 / 标题为空 等业务校验失败: 文件与数据库均已回滚
        return {"code": 400, "msg": str(ve), "data": None}
    except Exception as e:
        return {"code": 500, "msg": f"商品录入失败: {str(e)}", "data": None}
    return {"code": 0, "msg": "商品录入成功", "data": product}


@router.put("/{product_id}", summary="更新修改商品与变体信息 (需「商品编辑」按钮权限, 普通用户仅可修改自己的品)")
async def update_product(product_id: int, data: ProductCreateSchema, request: Request,
                         perm_user: Dict[str, Any] = Depends(require_perm("product:edit"))):
    """更新修改已有商品及变体完整信息 (维护人不可修改, 归属校验: 普通用户仅能改自己的品)"""
    user = perm_user
    if user and user.get("role") != "admin":
        existing = ProductService.get_product_by_id(product_id)
        if not existing or (existing.get("created_by") or "") != user.get("username", ""):
            raise HTTPException(status_code=404, detail=f"ID 为 {product_id} 的商品不存在")
    try:
        product = ProductService.update_product(product_id, data)
    except ValueError as ve:
        # 标题重复 / 标题为空 等业务校验失败: 文件与数据库均已回滚
        return {"code": 400, "msg": str(ve), "data": None}
    except Exception as e:
        # 归档目录迁移失败等异常: 服务层已回滚文件, 数据库事务未提交
        return {"code": 500, "msg": f"商品更新失败: {str(e)}", "data": None}
    if not product:
        raise HTTPException(status_code=404, detail=f"ID 为 {product_id} 的商品不存在")
    return {"code": 0, "msg": "商品更新成功", "data": product}


@router.delete("/{product_id}", summary="彻底删除商品及本地图片 (需「商品删除」按钮权限)")
async def delete_product(product_id: int, admin: Dict[str, Any] = Depends(require_perm("product:delete"))):
    """彻底删除指定商品，级联删除所有变体、条码映射、日志、任务以及本地图片文件夹"""
    ok, msg = ProductService.delete_product(product_id)
    if not ok:
        raise HTTPException(status_code=404, detail=msg)
    return {"code": 0, "msg": msg}


@router.get("/by-parent-sku/{parent_sku}", summary="按 Parent SKU 获取商品完整数据（用于录入页面导入回填）")
async def get_product_by_parent_sku(parent_sku: str):
    """按 Parent SKU 查询商品父节点及全部变体，用于录入工作台导入已保存商品数据"""
    from server.database import get_db_connection
    import json as _json
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT * FROM product_items WHERE parent_sku = ? AND is_parent = 1 LIMIT 1",
            (parent_sku,)
        )
        p_row = cursor.fetchone()
        if not p_row:
            raise HTTPException(status_code=404, detail=f"Parent SKU '{parent_sku}' 不存在")
        product = dict(p_row)
        # 反序列化 JSON 字段
        for json_field, alias in [
            ("extra_images_json", "extra_images"),
            ("color_options_json", "color_options"),
            ("size_options_json", "size_options"),
            ("variant_dimension_images_json", "variant_dimension_images"),
            ("bullet_points_json", "bullet_points"),
            ("chinese_translations_json", "chinese_translations"),
        ]:
            try:
                product[alias] = _json.loads(product.get(json_field) or ("[]" if alias != "variant_dimension_images" else "{}"))
            except Exception:
                product[alias] = [] if alias != "variant_dimension_images" else {}

        # 查询子变体
        cursor.execute(
            "SELECT * FROM product_items WHERE parent_sku = ? AND is_parent = 0 ORDER BY id ASC",
            (parent_sku,)
        )
        v_rows = cursor.fetchall()
        product["variations"] = [dict(v) for v in v_rows]
        product["variation_count"] = len(product["variations"])
        return {"code": 0, "msg": "获取成功", "data": product}
    finally:
        conn.close()


@router.get("/list-parent-skus", summary="获取所有父级商品 Parent SKU 列表（用于录入页面导入选择）")
async def list_parent_skus():
    """返回所有 is_parent=1 的商品简要信息列表，供录入工作台导入下拉框使用"""
    from server.database import get_db_connection
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT id, parent_sku, sku, title, brand, store_account, status, created_by, main_image
            FROM product_items
            WHERE is_parent = 1
            ORDER BY id DESC
            LIMIT 200
        """)
        rows = cursor.fetchall()
        return {"code": 0, "msg": "获取成功", "data": [dict(r) for r in rows]}
    finally:
        conn.close()


@router.get("/{product_id}/category-attributes", summary="商品已保存的类目属性 (中文标签, 详情页展示)")
async def get_product_category_attributes(product_id: int,
                                          user: Dict[str, Any] = Depends(get_current_user)):
    """读取商品保存的 category_node_path / category_attrs，用类目 schema 翻译成中文标签"""
    from server.services.dxm_category_service import attr_rows

    product = ProductService.get_product_by_id(product_id)
    if not product:
        raise HTTPException(status_code=404, detail=f"ID 为 {product_id} 的商品不存在")
    node_path = product.get("category_node_path") or ""
    attrs = product.get("category_attrs") or {}
    return {"code": 0, "msg": "获取成功",
            "data": {"node_path": node_path, "rows": attr_rows(node_path, attrs)}}


@router.get("/{product_id}", summary="获取商品详情")
async def get_product_detail(product_id: int):
    """获取指定商品的完整结构化数据 (所有人可查看)"""
    product = ProductService.get_product_by_id(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    return {"code": 0, "msg": "获取成功", "data": product}


@router.get("", summary="获取商品列表 (支持多条件组合检索与模糊查询, 所有人可见全部)")
async def list_products(
    keyword: Optional[str] = Query(None, description="搜索标题/Parent SKU/型号/关键词"),
    store_account: Optional[str] = Query(None, description="店铺账号筛选"),
    brand: Optional[str] = Query(None, description="品牌筛选"),
    created_by: Optional[str] = Query(None, description="维护人筛选"),
    sale_type: Optional[str] = Query(None, description="售卖形式筛选 (variation / single)"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0)
):
    """获取录入的商品列表与变体总数看板 (所有人可见全部商品, 编辑权限另行控制)"""
    products = ProductService.list_products(
        limit=limit,
        offset=offset,
        keyword=keyword,
        store_account=store_account,
        brand=brand,
        created_by=created_by,
        sale_type=sale_type
    )
    return {"code": 0, "msg": "获取成功", "data": products}
