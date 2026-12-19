# -*- coding: utf-8 -*-
"""广告分析服务 (adsAutoAna) 单端口合并接入

ERP 服务 (默认端口 8000) 是唯一对外端口, 在本进程内通过 ASGI 反向代理把广告分析
服务的页面/API/静态资源并入同源访问:

  * 广告平台入口: /adsauto/ (落地页) 及原有页面路径 /agent、/campaign-analysis、
    /rank-monitor、/asin-scan、/campaign-groups、/search-ops、/amz-media/...
  * 广告平台 API: /api/... 按广告服务 OpenAPI 路由表自动归属; 与 ERP 冲突的
    /api/settings 仍由 ERP 处理, 广告前端改用 /adsauto/api/settings 别名
  * 静态资源: /static/... 若 adsAutoAna/frontend 下存在同名文件则转发给广告服务,
    其余 (如 /static/css、/static/js、/static/vendor/pdfjs) 仍由 ERP 提供
  * adsAutoAna 后端进程由 ERP 启动时自动拉起, 仅监听 127.0.0.1:<内部端口>
    (默认 8320, 可用环境变量 ADS_AUTOANA_INTERNAL_PORT 调整), 不对外暴露;
    ERP 关闭时自动终止 (若 8320 上已有外部启动的广告服务则直接复用, 不重复拉起)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional, Pattern, Tuple

import httpx

from server.config import BASE_DIR

logger = logging.getLogger("ads_integration")

ADS_PREFIX = "/adsauto"
_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "proxy-connection",
    "content-length", "host", "accept-encoding",
}
_RESP_SKIP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "proxy-connection",
    "content-length", "content-encoding",
}


# ───────────────────────── 路径模板匹配 ─────────────────────────

def _compile_path_template(tpl: str) -> Pattern:
    """把 FastAPI/OpenAPI 路径模板编译成正则 (支持 {param} 与 {param:path})"""
    parts = re.split(r"(\{[^}]+\})", tpl or "")
    out: List[str] = []
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            inner = part[1:-1]
            out.append(".*" if inner.endswith(":path") else "[^/]+")
        else:
            out.append(re.escape(part))
    return re.compile("^" + "".join(out) + "$")


def _norm_path(path: str) -> str:
    p = path or "/"
    if not p.startswith("/"):
        p = "/" + p
    if len(p) > 1:
        p = p.rstrip("/") or "/"
    return p


def _match_any(patterns: List[Pattern], path: str) -> bool:
    return any(p.match(path) for p in patterns)


# ───────────────────────── adsAutoAna 运行时 ─────────────────────────

class AdsAutoAnaRuntime:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.ads_dir = ""
        self.frontend_dir = ""
        self.port = int(os.environ.get("ADS_AUTOANA_INTERNAL_PORT") or 8320)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc: Optional[subprocess.Popen] = None
        self.owned = False
        self.enabled = False
        self.client: Optional[httpx.AsyncClient] = None
        self.erp_patterns: List[Pattern] = []
        self.ads_api_patterns: List[Pattern] = []
        self.ads_page_patterns: List[Pattern] = []

    # ───────── 路径解析 ─────────
    @staticmethod
    def resolve_ads_dir() -> str:
        candidates: List[str] = []
        env_dir = (os.environ.get("ADS_AUTOANA_DIR") or "").strip()
        if env_dir:
            candidates.append(env_dir)
        try:
            from server.database import get_setting
            db = (get_setting("ads_autoana_db") or "").strip()
            if db:
                candidates.append(os.path.dirname(os.path.dirname(os.path.expanduser(db))))
        except Exception:
            pass
        try:
            from server.services.online_product_service import OnlineProductService
            db = OnlineProductService.db_path()
            if db:
                candidates.append(os.path.dirname(os.path.dirname(os.path.abspath(db))))
        except Exception:
            pass
        candidates += [
            os.path.join(BASE_DIR, "..", "adsAutoAna"),
            os.path.join(BASE_DIR, "adsauto"),
            os.path.expanduser("~/Desktop/mypro/adsAutoAna"),
        ]
        for d in candidates:
            d = os.path.abspath(os.path.expanduser(d or ""))
            if (d and os.path.isfile(os.path.join(d, "run.py"))
                    and os.path.isdir(os.path.join(d, "backend"))):
                return d
        return ""

    # ───────── 启动 / 停止 ─────────
    @staticmethod
    def _http_json(url: str, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _fetch_openapi(self) -> Optional[Dict[str, Any]]:
        return self._http_json(f"{self.base_url}/openapi.json", timeout=3.0)

    def start_service(self, erp_app) -> None:
        """同步启动广告服务 (由 lifespan 通过线程调用)"""
        if os.environ.get("ADS_AUTOANA_DISABLE", "").strip() in ("1", "true", "yes"):
            logger.info("ADS_AUTOANA_DISABLE=1, 广告分析服务嵌入已禁用")
            return
        with self._lock:
            if self.enabled:
                return
            if not os.environ.get("ADS_AUTOANA_INTERNAL_PORT"):
                self.port = 8320
                self.base_url = f"http://127.0.0.1:{self.port}"
            self.ads_dir = self.resolve_ads_dir()
            if not self.ads_dir:
                logger.warning("未找到 adsAutoAna 项目目录, 同端口广告模块未启用")
                return
            self.frontend_dir = os.path.join(self.ads_dir, "frontend")

            # 1) 端口已有广告服务 (例如之前单独启动的 adsAutoAna): 直接复用
            openapi = self._fetch_openapi()
            if not openapi:
                if _port_in_use(self.port, "127.0.0.1"):
                    logger.warning(
                        "内部端口 %s 已被其他服务占用且不是 adsAutoAna, 尝试改用空闲端口",
                        self.port)
                    free_port = _find_free_port()
                    if not free_port:
                        logger.error("找不到可用的内部端口, 广告分析服务嵌入未启用")
                        return
                    self.port = free_port
                    self.base_url = f"http://127.0.0.1:{self.port}"
                # 2) 拉起 adsAutoAna 子进程 (仅监听回环地址)
                cmd = [sys.executable, "run.py", "--host", "127.0.0.1",
                       "--port", str(self.port)]
                env = os.environ.copy()
                env.pop("PORT", None)
                env["PYTHONUNBUFFERED"] = "1"
                env["PYTHONIOENCODING"] = "utf-8"
                env["ADS_AUTOANA_EMBEDDED"] = "1"
                try:
                    kwargs: Dict[str, Any] = {"cwd": self.ads_dir, "env": env}
                    if os.name == "nt":
                        kwargs["creationflags"] = getattr(
                            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    self.proc = subprocess.Popen(cmd, **kwargs)
                    self.owned = True
                except Exception as exc:        # noqa: BLE001
                    logger.error("广告分析服务启动失败: %s", exc)
                    return
                openapi = self._wait_ready()
                if not openapi:
                    logger.error("广告分析服务未在预期时间内就绪 (内部端口 %s)", self.port)
                    return
            else:
                self.owned = False
            self.enabled = True
            logger.info("广告分析服务已就绪(内部 %s, 对外 %s/): %s",
                        self.base_url, ADS_PREFIX, self.ads_dir)
            # 3) 记录路由模板, 供代理归属判定
            self._load_route_patterns(erp_app, openapi)

    def _wait_ready(self, timeout: float = 25.0) -> Optional[Dict[str, Any]]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                logger.error("广告分析服务进程提前退出, exit=%s", self.proc.returncode)
                return None
            data = self._fetch_openapi()
            if data:
                return data
            time.sleep(0.3)
        return None

    def _load_route_patterns(self, erp_app, ads_openapi: Dict[str, Any]) -> None:
        """按两边 OpenAPI 路径表生成归属正则 (ERP 优先, 冲突路径不归广告)"""
        ads_paths = set((ads_openapi.get("paths") or {}).keys())
        erp_paths = set((erp_app.openapi().get("paths") or {}).keys())
        ads_only = sorted(p for p in ads_paths if p not in erp_paths)
        self.erp_patterns = [_compile_path_template(p) for p in sorted(erp_paths)]
        self.ads_api_patterns = [_compile_path_template(p) for p in ads_only
                                 if p.startswith("/api/")]
        self.ads_page_patterns = [_compile_path_template(p) for p in ads_only
                                  if not p.startswith("/api/") and p != "/"]
        logger.info("广告路由归属: ads API %d 条, ads 页面 %d 条, ERP %d 条",
                    len(self.ads_api_patterns), len(self.ads_page_patterns),
                    len(self.erp_patterns))

    def stop_service(self) -> None:
        with self._lock:
            proc, owned = self.proc, self.owned
            self.proc = None
            self.owned = False
            self.enabled = False
            if owned and proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:               # noqa: BLE001
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:               # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:           # noqa: BLE001
                        pass
                logger.info("已停止内置广告分析服务 (pid=%s)", proc.pid)

    # ───────── 代理客户端 ─────────
    def get_client(self) -> httpx.AsyncClient:
        if self.client is None or self.client.is_closed:
            self.client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=5.0, read=None, write=60.0, pool=10.0),
                follow_redirects=False,
                limits=httpx.Limits(max_connections=200, max_keepalive_connections=40),
            )
        return self.client

    async def close_client(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            try:
                await client.aclose()
            except Exception:                   # noqa: BLE001
                pass


_RUNTIME = AdsAutoAnaRuntime()


def _port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _find_free_port() -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])
    except Exception:
        return 0


# ───────────────────────── 生命周期钩子 ─────────────────────────

async def startup_ads_integration(app) -> None:
    """ERP lifespan 启动时: 拉起广告分析服务并加载路由归属表"""
    try:
        await asyncio.to_thread(_RUNTIME.start_service, app)
    except Exception as exc:                    # noqa: BLE001
        logger.error("初始化广告分析服务嵌入失败: %s", exc)


async def shutdown_ads_integration() -> None:
    await _RUNTIME.close_client()
    try:
        await asyncio.to_thread(_RUNTIME.stop_service)
    except Exception as exc:                    # noqa: BLE001
        logger.error("停止广告分析服务嵌入失败: %s", exc)


# ───────────────────────── 路径归属与代理 ─────────────────────────

def resolve_proxy_target(path_raw: str, method: str = "GET") -> Optional[str]:
    """返回需要转发给广告服务的上游路径; None 表示交给 ERP 自己处理"""
    rt = _RUNTIME
    if not rt.enabled and not rt.ads_page_patterns:
        return None
    path = _norm_path(path_raw)

    # /adsauto/... 前缀别名: 去掉前缀后原样转发给广告服务
    if path == ADS_PREFIX or path.startswith(ADS_PREFIX + "/"):
        return path[len(ADS_PREFIX):] or "/"

    # 静态资源: 广告前端目录下存在的文件才归广告服务
    if path_raw.startswith("/static/"):
        rel = path_raw[len("/static/"):]
        if rel and ".." not in rel.split("/"):
            full = os.path.join(rt.frontend_dir, *rel.split("/"))
            if os.path.isfile(full):
                return path_raw
        return None

    # API: ERP 路由优先, 其次广告服务路由
    if path.startswith("/api/"):
        if _match_any(rt.erp_patterns, path):
            return None
        if _match_any(rt.ads_api_patterns, path):
            return path_raw
        return None

    # 广告独立页面 (含 /amz-media 等)
    if _match_any(rt.ads_page_patterns, path):
        return path_raw
    return None


class AdsAutoAnaProxyMiddleware:
    """纯 ASGI 反向代理中间件: 命中广告服务路径则转发到内部 adsAutoAna"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or "/"
        target = resolve_proxy_target(path, scope.get("method") or "GET")
        if target is None:
            await self.app(scope, receive, send)
            return
        await _proxy_request(scope, receive, send, target)


async def _read_body(receive) -> Optional[bytes]:
    body = b""
    while True:
        msg = await receive()
        if msg.get("type") == "http.disconnect":
            return None
        if msg.get("type") != "http.request":
            continue
        body += msg.get("body") or b""
        if not msg.get("more_body"):
            return body


async def _proxy_request(scope, receive, send, target_path: str) -> None:
    rt = _RUNTIME
    body = await _read_body(receive)
    if body is None:
        return
    headers: List[Tuple[str, str]] = []
    for k, v in scope.get("headers") or []:
        kl = k.decode("latin-1").lower()
        if kl in _HOP_BY_HOP:
            continue
        headers.append((k.decode("latin-1"), v.decode("latin-1")))
    headers.append(("accept-encoding", "identity"))
    qs = (scope.get("query_string") or b"").decode("latin-1")
    url = f"{rt.base_url}{target_path}" + (f"?{qs}" if qs else "")
    method = scope.get("method") or "GET"
    client = rt.get_client()
    try:
        req = client.build_request(method, url, headers=headers,
                                   content=body if body else None)
        resp = await client.send(req, stream=True)
    except Exception as exc:                    # noqa: BLE001
        await _proxy_error(send, exc)
        return
    try:
        resp_headers = [
            (k, v) for k, v in resp.headers.raw
            if k.decode("latin-1").lower() not in _RESP_SKIP_HEADERS
        ]
        await send({"type": "http.response.start", "status": resp.status_code,
                    "headers": resp_headers})
        async for chunk in resp.aiter_raw():
            if chunk:
                await send({"type": "http.response.body", "body": chunk,
                            "more_body": True})
        await send({"type": "http.response.body", "body": b"",
                    "more_body": False})
    except Exception as exc:                    # noqa: BLE001
        logger.warning("广告分析服务响应流中断: %s", exc)
        try:
            await send({"type": "http.response.body", "body": b"",
                        "more_body": False})
        except Exception:                       # noqa: BLE001
            pass
    finally:
        try:
            await resp.aclose()
        except Exception:                       # noqa: BLE001
            pass


async def _proxy_error(send, exc: Exception) -> None:
    logger.warning("转发广告分析服务失败: %s: %s", type(exc).__name__, exc)
    payload = json.dumps({
        "detail": f"广告分析服务暂不可用: {type(exc).__name__}: {exc}",
    }, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 502,
        "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(payload)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": payload})
