"""
国内物流轨迹查询 (百度搜索 + Playwright 无头浏览器)

百度搜索结果页展示快递轨迹卡片, 数据由页面 JS 请求:
  PC:    https://alayn.baidu.com/express/appdetail/pc_express?...&tokenV2=...
  Mobile:https://alayn.baidu.com/express/appdetail/wise_express?...&tokenV2=...
返回 JSONP:
  PC:     {"status":0,"data":{"context":[{"time":...,"desc":"..."}], ...}}
  Mobile: {"status":0,"data":{"info":{"context":[{"time":...,"desc":"..."}], ...}, ...}}
纯 HTTP 直连百度易触发安全验证码, 这里用 headless Chromium 打开搜索页并拦截该响应,
直接解析结构化轨迹, 不依赖页面 DOM 结构。

说明: 桌面版百度搜索页容易对无头请求限流/不返回轨迹卡片; 移动版 (m.baidu.com) 返回更快更稳,
因此默认走移动版, 遇到验证码/无响应时自动换新上下文重试。
"""
import json
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List
from urllib.parse import quote

_UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
              "Mobile/15E148 Safari/604.1")
_MAX_NUMBERS = 5
_MAX_ATTEMPTS = 3
_CAPTURE_TIMEOUT_SEC = 8
_GOTO_TIMEOUT_MS = 15000
_QUERY_SEM = threading.BoundedSemaphore(1)   # 串行查询, 避免并发触发百度风控
_MIN_INTERVAL_SEC = 2.0                      # 两次百度搜索最小间隔
_LAST_QUERY_TS = 0.0
_JSONP_RE = re.compile(r"^[^(]*\((.*)\)\s*;?\s*$", re.S)
_KD100_COM_NAMES = {
    "yuantong": "圆通速递", "yunda": "韵达速递", "zhongtong": "中通快递",
    "shentong": "申通快递", "shunfeng": "顺丰速运", "jtexpress": "极兔速递",
    "jd": "京东物流", "youzhengguonei": "中国邮政", "ems": "EMS",
    "debangwuliu": "德邦快递", "huitongkuaidi": "百世快递",
}
_PROGRESS_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$", re.S)



_CN_UNDELIVERED_RE = re.compile(r"未签收|待签收|待代收|待送达|预计送达|将送达|派送中|运输中")
_CN_DELIVERED_RE = re.compile(
    r"已签收|签收成功|签收人|已送达|已投递|投递成功|本人签收|代签收|代收"
    r"|已由.{0,40}收取|已收取|已妥投|妥投|delivered", re.I | re.S)


def is_cn_track_delivered(desc: str) -> bool:
    """国内轨迹最新描述是否已送达 (与前端规则保持一致)"""
    s = str(desc or "")
    if _CN_UNDELIVERED_RE.search(s):
        return False
    return bool(_CN_DELIVERED_RE.search(s))


def split_tracking_nos(raw: str) -> List[str]:
    """拆分国内单号 (支持 、,，;；/ 空格分隔的多个单号)"""
    text = str(raw or "").strip()
    if not text:
        return []
    out: List[str] = []
    for part in re.split(r"[、,，;；/\s]+", text):
        no = part.strip()
        if len(no) >= 6 and re.fullmatch(r"[A-Za-z0-9-]+", no) and no not in out:
            out.append(no)
        if len(out) >= _MAX_NUMBERS:
            break
    return out


def _parse_jsonp(body: str) -> Dict[str, Any]:
    text = str(body or "").strip()
    m = _JSONP_RE.match(text)
    js = m.group(1) if m else text
    if not m:
        i, j = text.find("{"), text.rfind("}")
        if i < 0 or j <= i:
            raise ValueError("百度轨迹返回格式异常")
        js = text[i:j + 1]
    try:
        return json.loads(js)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"百度轨迹返回解析失败: {exc}")


def _format_ts(ts: Any) -> str:
    try:
        val = int(float(ts))
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    if val > 10_000_000_000:   # 兼容毫秒时间戳
        val = val // 1000
    try:
        return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


def _pace_baidu() -> None:
    """全局最小间隔, 避免连续请求触发百度风控"""
    global _LAST_QUERY_TS
    now = time.time()
    wait = _MIN_INTERVAL_SEC - (now - _LAST_QUERY_TS)
    if wait > 0:
        time.sleep(min(wait, _MIN_INTERVAL_SEC))
    _LAST_QUERY_TS = time.time()


def _query_one(browser, number: str) -> Dict[str, Any]:
    """无头打开百度移动版搜索单号, 拦截轨迹接口 JSONP 并解析轨迹节点 (最新在前)"""
    context = browser.new_context(
        user_agent=_UA_MOBILE, locale="zh-CN",
        viewport={"width": 390, "height": 844},
        is_mobile=True, has_touch=True)
    page = context.new_page()
    captured: Dict[str, str] = {}

    def _on_response(resp):
        try:
            url = resp.url or ""
            if "alayn.baidu.com/express/appdetail/" not in url:
                return
            if captured:
                return
            body = resp.text()
            if body and ('"data"' in body or '"status"' in body or "context" in body):
                captured["body"] = body
        except Exception:  # noqa: BLE001
            pass

    try:
        page.on("response", _on_response)
        _pace_baidu()
        page.goto(f"https://m.baidu.com/s?wd={quote(number)}",
                  wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS)
        deadline = time.time() + _CAPTURE_TIMEOUT_SEC
        while not captured.get("body") and time.time() < deadline:
            cur = (page.url or "").lower()
            if "captcha" in cur or "wappass" in cur or "seccaptcha" in cur:
                raise RuntimeError("百度触发安全验证，请稍后重试")
            page.wait_for_timeout(150)
        if not captured.get("body"):
            cur_url = page.url or ""
            title = ""
            html = ""
            try:
                title = page.title() or ""
                html = page.content() or ""
            except Exception:  # noqa: BLE001
                pass
            head = html[:8000]
            if ("captcha" in cur_url.lower() or "wappass" in cur_url.lower()
                    or "安全验证" in title or "安全验证" in head
                    or "验证码" in title or "captcha" in head.lower()):
                raise RuntimeError("百度触发安全验证，请稍后重试")
            raise ValueError(f"百度未返回单号 {number} 的物流轨迹")

        payload = _parse_jsonp(captured["body"])
        status = payload.get("status")
        if status not in (0, "0", None):
            msg = str(payload.get("msg") or "").strip()
            raise ValueError(msg or f"百度轨迹查询失败（status={status}）")
        data = payload.get("data") or {}
        info = data.get("info") or {}
        wise = data.get("wiseInfo") or {}
        raw_ctx = data.get("context") or info.get("context") or []
        details: List[Dict[str, Any]] = []
        seen = set()
        for idx, item in enumerate(raw_ctx):
            if not isinstance(item, dict):
                continue
            desc = str(item.get("desc") or "").strip()
            if not desc:
                continue
            ts = str(item.get("time") or "").strip()
            time_text = _format_ts(ts)
            key = (time_text, desc)
            if key in seen:
                continue
            seen.add(key)
            try:
                ts_num = int(float(ts)) if ts else 0
            except (TypeError, ValueError):
                ts_num = 0
            if ts_num > 10_000_000_000:
                ts_num = ts_num // 1000
            details.append({"time": time_text, "desc": desc,
                            "_ts": ts_num, "_idx": idx})
        # 无完整节点列表时退回「最新进展」单节点
        if not details:
            latest_prog = str(info.get("latest_progress") or wise.get("latest_progress") or "").strip()
            if latest_prog:
                latest_time = str(info.get("latest_time_new") or wise.get("latest_time") or "").strip()
                m = _PROGRESS_TIME_RE.match(latest_prog)
                if m:
                    latest_time, latest_prog = m.group(1), m.group(2).strip()
                details.append({"time": latest_time, "desc": latest_prog, "_ts": 0, "_idx": 0})
        if not details:
            raise ValueError(f"单号 {number} 暂无物流轨迹")
        details.sort(key=lambda x: (x["_ts"], -x["_idx"]), reverse=True)
        for d in details:
            d.pop("_idx", None)
            d.pop("_ts", None)
        carrier = str(((data.get("officalService") or {}).get("comName")) or "").strip()
        return {"no": number, "details": details, "carrier": carrier}
    finally:
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            context.close()
        except Exception:  # noqa: BLE001
            pass


def _query_kuaidi100(browser, number: str) -> Dict[str, Any]:
    """备选数据源: 快递100 移动版 (百度被限流/未返回卡片时使用)"""
    context = browser.new_context(
        user_agent=("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/119.0.0.0 Mobile Safari/537.36"),
        locale="zh-CN", viewport={"width": 390, "height": 844})
    page = context.new_page()
    captured: Dict[str, str] = {}

    def _on_response(resp):
        try:
            if "m.kuaidi100.com/query" not in (resp.url or ""):
                return
            if captured:
                return
            body = resp.text()
            if body:
                captured["body"] = body
        except Exception:  # noqa: BLE001
            pass

    try:
        page.on("response", _on_response)
        page.goto(f"https://m.kuaidi100.com/result.jsp?nu={quote(number)}",
                  wait_until="domcontentloaded", timeout=20000)
        deadline = time.time() + 10
        while not captured.get("body") and time.time() < deadline:
            page.wait_for_timeout(150)
        if not captured.get("body"):
            raise ValueError("快递100未返回轨迹")
        payload = json.loads(captured["body"])
        status = payload.get("status")
        data = payload.get("data") or []
        if str(status) != "200" or not data:
            msg = str(payload.get("message") or "").strip()
            raise ValueError(msg or "快递100未查询到轨迹")
        details: List[Dict[str, Any]] = []
        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                continue
            desc = str(item.get("context") or "").strip()
            if not desc:
                continue
            time_text = str(item.get("ftime") or item.get("time") or "").strip()[:19]
            details.append({"time": time_text, "desc": desc, "_idx": idx})
        if not details:
            raise ValueError("快递100暂无物流轨迹")
        details.sort(key=lambda x: (x.get("time") or "", -x["_idx"]), reverse=True)
        for d in details:
            d.pop("_idx", None)
        com = str(payload.get("com") or "").strip().lower()
        return {"no": number, "details": details,
                "carrier": _KD100_COM_NAMES.get(com, "")}
    finally:
        try:
            page.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            context.close()
        except Exception:  # noqa: BLE001
            pass


def _query_number_with_fallback(browser, number: str) -> Dict[str, Any]:
    """先查百度移动版 (2 次尝试), 失败后自动降级快递100"""
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            return _query_one(browser, number)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt < 1:
                time.sleep(1.2)
    baidu_msg = str(last_err or "百度未返回物流轨迹")
    try:
        res = _query_kuaidi100(browser, number)
        res["source"] = "kuaidi100"
        if last_err is not None:
            res["fallback_reason"] = baidu_msg
        return res
    except Exception as fb_exc:  # noqa: BLE001
        raise ValueError(f"{baidu_msg}；快递100备用查询也失败: {fb_exc}")


def fetch_domestic_track(raw_no: str) -> Dict[str, Any]:
    """按国内单号查询百度物流轨迹 (无头浏览器), 返回最新节点 + 完整轨迹路径"""
    numbers = split_tracking_nos(raw_no)
    if not numbers:
        raise ValueError("未找到有效的国内单号")

    from playwright.sync_api import sync_playwright

    results: List[Dict[str, Any]] = []
    warnings: List[str] = []
    errors: List[str] = []
    with _QUERY_SEM:
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    for no in numbers:
                        try:
                            res = _query_number_with_fallback(browser, no)
                            results.append(res)
                            if res.get("source") == "kuaidi100":
                                warnings.append(f"{no}: 百度受限，已改用快递100备用查询")
                        except Exception as exc:  # noqa: BLE001
                            msg = str(exc)
                            errors.append(f"{no}: {msg}")
                            warnings.append(f"{no}: {msg}")
                        # 多单号之间稍微错峰, 降低百度风控概率
                        if len(numbers) > 1:
                            time.sleep(0.8)
                finally:
                    try:
                        browser.close()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"无头浏览器启动/查询失败: {exc}")

    if not results:
        raise ValueError(errors[0] if errors else "未查询到国内物流轨迹")

    multi = len(numbers) > 1
    carrier = results[0].get("carrier") or ""
    combined: List[Dict[str, Any]] = []
    for res in results:
        for d in res.get("details") or []:
            desc = d.get("desc") or ""
            if multi:
                desc = f"[{res['no']}] {desc}"
            combined.append({"time": d.get("time") or "", "desc": desc})
    # 保持最新在前 (多个单号时按时间重排; 同一单号已由百度返回倒序)
    if multi:
        combined.sort(key=lambda x: x.get("time") or "", reverse=True)
    latest = combined[0]
    return {
        "tracking_no": str(raw_no or "").strip(),
        "numbers": numbers,
        "carrier": carrier,
        "details": combined,
        "latest_desc": latest["desc"],
        "latest_time": latest["time"],
        "refreshed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "warnings": warnings,
    }
