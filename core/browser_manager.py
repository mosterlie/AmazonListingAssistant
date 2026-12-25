"""
浏览器生命周期管理与 CDP 接管核心模块（多线程安全调度架构）
"""
import os
import sys
import time
import queue
import threading
import subprocess
import urllib.request
import json
from typing import List, Dict, Optional, Tuple, Any, Callable

from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page

try:
    from .. import config
    from .tab_matcher import TabInfo, TabMatcher
except (ImportError, ValueError):
    try:
        from browser_toolkit import config
        from browser_toolkit.core.tab_matcher import TabInfo, TabMatcher
    except (ImportError, ValueError):
        try:
            import config
            from core.tab_matcher import TabInfo, TabMatcher
        except (ImportError, ValueError):
            import config
            from tab_matcher import TabInfo, TabMatcher


# ---------------------------------------------------------------------------
# Playwright Node 驱动进程登记表: 记录本进程内所有已启动的 playwright 驱动 PID,
# 用于上件异常卡死后的僵尸进程清理 (Node.js JavaScript Runtime 残留问题)
# ---------------------------------------------------------------------------
_DRIVER_PIDS: set = set()
_DRIVER_LOCK = threading.Lock()


def _get_driver_pid(playwright) -> Optional[int]:
    """从 playwright 实例提取底层 Node 驱动进程 PID (兼容新旧版本内部结构)"""
    # 旧版: pw._connection...; 新版 (>=1.6x): 包装层移到 pw._impl_obj._connection...
    for obj in (playwright, getattr(playwright, "_impl_obj", None)):
        if obj is None:
            continue
        try:
            return obj._connection._transport._proc.pid
        except Exception:
            continue
    return None


def _register_driver_pid(playwright):
    pid = _get_driver_pid(playwright)
    if pid:
        with _DRIVER_LOCK:
            _DRIVER_PIDS.add(pid)


def _unregister_driver_pid(playwright):
    pid = _get_driver_pid(playwright)
    if pid:
        with _DRIVER_LOCK:
            _DRIVER_PIDS.discard(pid)


def _kill_driver_proc(playwright):
    """强杀 playwright Node 驱动进程树 (解除工作线程卡死)"""
    pid = _get_driver_pid(playwright)
    _unregister_driver_pid(playwright)
    if not pid:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/PID", str(pid), "/T"],
                           capture_output=True, timeout=5)
        else:
            subprocess.run(["kill", "-9", str(pid)],
                           capture_output=True, timeout=5)
    except Exception:
        pass


def cleanup_stale_drivers():
    """清理本进程内所有遗留的 Playwright Node 驱动进程 (上次上件卡死残留)"""
    with _DRIVER_LOCK:
        pids = list(_DRIVER_PIDS)
        _DRIVER_PIDS.clear()
    for pid in pids:
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/PID", str(pid), "/T"],
                               capture_output=True, timeout=5)
            else:
                subprocess.run(["kill", "-9", str(pid)],
                               capture_output=True, timeout=5)
        except Exception:
            pass
    return len(pids)


class PlaywrightStuckError(TimeoutError):
    """Playwright 协议操作超过硬上限。

    典型根因: node 驱动进程死亡后, sync API dispatcher fiber 的主循环
    (loop.run_until_complete(...)) 已结束, 此后每次 fiber.switch() 立即返回,
    `while not task.done()` 退化为纯 CPU 无限自旋 (100% CPU 占满 GIL),
    任务永不完成、调用线程永久挂死。此错误用于解除该卡死。
    """


# 单次 Playwright 协议操作 (new_page/goto/evaluate 等) 的硬上限秒数。
# 正常操作均自带 <=40s 超时, 超过该上限基本可断定连接已死 (自旋空转)。
PW_OP_DEADLINE_SECONDS = float(os.environ.get("PW_OP_DEADLINE_SECONDS", "120"))

# 派发到浏览器线程的单个作业的默认上限秒数 (兜底解除无超时协议调用的内核永久等待)
PW_DISPATCH_TIMEOUT_SECONDS = float(os.environ.get("PW_DISPATCH_TIMEOUT_SECONDS", "300"))


def _install_pw_sync_deadline() -> bool:
    """给 playwright sync API 的 _sync 自旋等待加装墙钟硬上限 (上游缺陷防御)。

    上游缺陷: node 驱动/管道死亡后, 任务在已停转的事件循环上永不完成,
    `while not task.done(): self._dispatcher_fiber.switch()` 无限自旋。
    这里在自旋循环中加入超时检测, 超时抛 PlaywrightStuckError 解除卡死。
    """
    try:
        import asyncio
        import greenlet
        import traceback as _traceback
        from playwright._impl import _sync_base
        from playwright._impl._connection import _capture_stack_trace
        from playwright._impl._helper import Error as _PwError

        def _sync_with_deadline(self, coro):
            __tracebackhide__ = True
            if self._loop.is_closed():
                coro.close()
                raise _PwError("Event loop is closed! Is Playwright already stopped?")

            g_self = greenlet.getcurrent()
            task = self._loop.create_task(coro)
            setattr(task, "__pw_stack__", _capture_stack_trace())
            setattr(task, "__pw_stack_trace__", _traceback.extract_stack(limit=10))

            task.add_done_callback(lambda _: g_self.switch())
            deadline = time.monotonic() + PW_OP_DEADLINE_SECONDS
            while not task.done():
                self._dispatcher_fiber.switch()
                if time.monotonic() >= deadline:
                    try:
                        task.cancel()
                    except Exception:
                        pass
                    # 关键: 关闭已停转的事件循环, 让同一连接上的后续操作立即失败
                    # (否则作业内 except-continue 循环会逐页再各空转 120s)
                    try:
                        self._loop.close()
                    except Exception:
                        pass
                    raise PlaywrightStuckError(
                        f"Playwright 操作超过 {PW_OP_DEADLINE_SECONDS:.0f}s 未完成"
                        " (疑似 node 驱动进程死亡导致的空转), 已强制中断"
                    )
            asyncio._set_running_loop(self._loop)
            return task.result()

        _sync_base.SyncBase._sync = _sync_with_deadline

        # 同类防御: expect_*/wait_for_event 走 EventInfo.value, 也有相同的自旋循环
        from playwright._impl._impl_to_api_mapping import ImplToApiMapping
        _mapping = ImplToApiMapping()

        def _value_with_deadline(self):
            __tracebackhide__ = True
            deadline = time.monotonic() + PW_OP_DEADLINE_SECONDS
            while not self._future.done():
                self._sync_base._dispatcher_fiber.switch()
                if time.monotonic() >= deadline:
                    try:
                        self._sync_base._loop.close()
                    except Exception:
                        pass
                    raise PlaywrightStuckError(
                        f"Playwright 事件等待超过 {PW_OP_DEADLINE_SECONDS:.0f}s 未完成"
                        " (疑似 node 驱动进程死亡导致的空转), 已强制中断"
                    )
            asyncio._set_running_loop(self._sync_base._loop)
            exception = self._future.exception()
            if exception:
                raise exception
            return _mapping.from_maybe_impl(self._future.result())

        _sync_base.EventInfo.value = property(_value_with_deadline)
        return True
    except Exception as e:
        print(f"[BrowserManager] Playwright 自旋超时防御安装失败(保持上游原生行为): {e}",
              file=sys.stderr)
        return False


_install_pw_sync_deadline()


_DEFAULT_CHROME_MACOS = [
    # 9222 专用副本(带 CTRL 黄标图标)，优先于系统原版 Chrome
    os.path.expanduser("~/Applications/Chrome CTRL.app/Contents/MacOS/Google Chrome"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]
_DEFAULT_CHROME_WINDOWS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
]


def _default_user_data_dir() -> str:
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/BrowserToolkit/UserData")
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                            "BrowserToolkit", "UserData")
    return os.path.expanduser("~/.config/BrowserToolkit/UserData")


def _cfg(name: str, default):
    """读取根 config 字段; 跨项目进程内复用时 config 可能缺少字段, 回退默认值"""
    return getattr(config, name, default)


class BrowserManager:
    """
    负责启动 Chrome/Edge 实例、探测 CDP 端口、管理 Playwright 连接与标签页识别。
    内部维护常驻工作线程，确保所有 Playwright 调用都在同一原生线程中执行，彻底杜绝跨线程异常。
    """

    def __init__(self, port: Optional[int] = None, user_data_dir: str = ""):
        self.port = int(port or _cfg("DEFAULT_CDP_PORT", 9222))
        self.cdp_url = f"http://127.0.0.1:{self.port}"
        self.user_data_dir = user_data_dir or _cfg("USER_DATA_DIR", "") or _default_user_data_dir()
        self.playwright = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None

        self._task_queue = queue.Queue()
        self._thread = threading.Thread(target=self._worker_loop, daemon=True, name="BrowserWorkerThread")
        self._thread.start()

    def _worker_loop(self):
        """Playwright 专属常驻工作线程循环"""
        try:
            self.playwright = sync_playwright().start()
            _register_driver_pid(self.playwright)
        except Exception as e:
            print(f"[BrowserManager] Playwright init failed: {e}", file=sys.stderr)

        while True:
            item = self._task_queue.get()
            if item is None:
                break
            func, args, kwargs, fut = item
            try:
                result = func(*args, **kwargs)
                fut["result"] = result
                fut["success"] = True
            except Exception as e:
                fut["error"] = e
                fut["success"] = False
                if isinstance(e, PlaywrightStuckError) or (
                        self.playwright is not None
                        and not self._driver_proc_alive(self.playwright)):
                    # 单操作硬超时/驱动已死: 连接不可复用, 立即硬重置, 下次任务自动全新连接
                    self._hard_reset_connection(str(e) or "node 驱动进程已死亡")
            finally:
                fut["event"].set()
                self._task_queue.task_done()

    def run_on_browser_thread(self, func: Callable, *args, timeout: Optional[float] = None, **kwargs) -> Any:
        """安全派发函数到 Playwright 专属常驻线程中同步执行

        默认 300s 派发超时: 若作业卡在无超时协议调用的内核等待上 (如冻结页面的
        evaluate, greenlet switch 阻塞在 kevent 永不返回, 单操作死循环超时无从触发),
        超时后强杀 node 驱动解除等待——管道 EOF 会唤醒 switch → 循环内的死循环
        超时接管 → 工作线程硬重置自愈, 队列恢复流转。
        """
        fut = {"result": None, "error": None, "success": False, "event": threading.Event()}
        self._task_queue.put((func, args, kwargs, fut))
        wait = PW_DISPATCH_TIMEOUT_SECONDS if timeout is None else timeout
        if not fut["event"].wait(timeout=wait):
            _kill_driver_proc(self.playwright)
            raise TimeoutError(
                f"浏览器线程任务超过 {wait:.0f}s 未完成, 已强制中断并触发自愈")
        if not fut["success"]:
            raise fut["error"]
        return fut["result"]

    @staticmethod
    def detect_browser_executable() -> Optional[str]:
        """跨平台自动探测系统中已安装的 Chrome 或 Edge 浏览器绝对路径"""
        if sys.platform == "darwin":
            for p in _cfg("CHROME_PATHS_MACOS", _DEFAULT_CHROME_MACOS):
                if os.path.exists(p):
                    return p
        elif sys.platform == "win32":
            for p in _cfg("CHROME_PATHS_WINDOWS", _DEFAULT_CHROME_WINDOWS):
                if os.path.exists(p):
                    return p
            try:
                import winreg
                keys = [
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
                    (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                ]
                for root_k, sub_k in keys:
                    try:
                        with winreg.OpenKey(root_k, sub_k) as k:
                            val, _ = winreg.QueryValueEx(k, "")
                            if val and os.path.exists(val):
                                return val
                    except Exception:
                        continue
            except Exception:
                pass
        return None

    def is_port_open(self) -> bool:
        """检测 CDP 远程调试端口是否可访问"""
        try:
            req = urllib.request.Request(f"{self.cdp_url}/json/version", headers={"User-Agent": "BrowserToolkit"})
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                return resp.status == 200
        except Exception:
            return False

    def _kill_profile_chrome(self) -> int:
        """终止所有使用本 user_data_dir 的 Chrome 进程 (优雅终止→超时强杀)。

        残留未死透的 chrome 会让新 launcher 把参数转交后退出 (无 CDP 监听),
        表现为"启动后立即退出 code=21/0"。返回终止的进程数。
        """
        killed = 0
        try:
            import psutil
            targets = []
            for p in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    if (p.info.get("name") or "").lower() not in ("chrome.exe", "msedge.exe"):
                        continue
                    cmd = " ".join(p.info.get("cmdline") or [])
                    if self.user_data_dir.lower() in cmd.lower() or f"--remote-debugging-port={self.port}" in cmd:
                        targets.append(p)
                except Exception:
                    continue
            for p in targets:
                try:
                    p.terminate()
                except Exception:
                    continue
            _, alive = psutil.wait_procs(targets, timeout=5)
            for p in alive:
                try:
                    p.kill()
                except Exception:
                    continue
            killed = len(targets)
        except Exception:
            pass
        return killed

    def launch_browser(self, target_url: str = "about:blank") -> Tuple[bool, str]:
        """以 CDP 调试模式启动独立 Chrome 浏览器 (失败自动清残留重试, 最多3次)"""
        if self.is_port_open():
            ok, msg = self.connect()
            if ok:
                return True, "已连接至正在运行的浏览器实例！"

        browser_exe = self.detect_browser_executable()
        if not browser_exe:
            return False, "未能在系统中找到 Google Chrome 或 Edge 浏览器，请确认已安装！"

        os.makedirs(self.user_data_dir, exist_ok=True)

        last_msg = ""
        for attempt in range(1, 4):
            if attempt > 1:
                # 重试前清掉该 profile 的残留 chrome (转交退出/端口未监听的元凶)
                self._kill_profile_chrome()
                time.sleep(1.5)
            ok, msg = self._launch_once(browser_exe, target_url)
            if ok:
                return True, msg
            last_msg = msg
        return False, f"{last_msg} (已自动清残留重试 3 次)"

    def _launch_once(self, browser_exe: str, target_url: str) -> Tuple[bool, str]:
        """单次启动 Chrome 并等待 CDP 端口就绪"""

        args = [
            browser_exe,
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-features=Translate,OptimizationHints",
            "--disable-popup-blocking",
            # 服务进程环境下 Chromium launcher 的 sandbox 初始化可能失败 (退出码 21,
            # browser 子进程降级存活但 CDP 端口不监听); 自动化专用实例禁用 sandbox。
            "--no-sandbox",
        ]

        if target_url and target_url != "about:blank":
            args.append(target_url)

        try:
            # Chrome 自身报错 (profile 锁/策略/崩溃) 会写 stderr, 落盘以便诊断启动超时
            err_path = os.path.join(self.user_data_dir, "chrome_launch_stderr.log")
            err_file = open(err_path, "ab")
            proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=err_file,
                start_new_session=True
            )
        except Exception as e:
            return False, f"启动浏览器进程失败: {e}"

        # 等待端口就绪; 超时时区分三种死因 (进程秒退/进程在但端口未开/进程消失)
        for _ in range(30):
            time.sleep(0.3)
            if self.is_port_open():
                break
            rc = proc.poll()
            if rc is not None:
                tail = ""
                try:
                    with open(err_path, "rb") as f:
                        tail = f.read()[-300:].decode("utf-8", "ignore")
                except Exception:
                    pass
                return False, (f"浏览器进程启动后立即退出 (code={proc.returncode})。"
                               f"Chrome stderr: {tail or '无输出'}")
        else:
            alive = proc.poll() is None
            return False, (f"浏览器启动超时，无法在 {self.port} 端口建立 CDP 连接！"
                           f"(Chrome 进程{'仍在运行' if alive else '已消失'})")

        time.sleep(0.5)
        ok, msg = self.connect()
        if ok:
            return True, "浏览器已成功启动并完成 CDP 接管！"
        return False, msg

    def connect(self, activate: bool = True) -> Tuple[bool, str]:
        """连接并接管已开启 CDP 调试端口的 Chrome 浏览器"""
        return self.run_on_browser_thread(self._connect_impl, activate)

    def _connect_impl(self, activate: bool = True) -> Tuple[bool, str]:
        if not self.is_port_open():
            return False, f"端口 {self.port} 未开启 CDP 调试模式，请先启动浏览器！"

        try:
            if (self.playwright and self.browser and self.browser.is_connected()
                    and self._driver_proc_alive(self.playwright)):
                if activate:
                    self.bring_browser_to_front()
                return True, "已连接至 Chrome 浏览器"

            # 防御: node 驱动进程已死但连接对象未失效 → 硬重置后走全新连接
            # (否则后续操作会在已停转的事件循环上空转卡死)
            if self.playwright and not self._driver_proc_alive(self.playwright):
                self._hard_reset_connection("node 驱动进程已死亡, 旧连接对象不可复用")

            if not self.playwright:
                self.playwright = sync_playwright().start()
                _register_driver_pid(self.playwright)

            self.browser = self.playwright.chromium.connect_over_cdp(
                endpoint_url=self.cdp_url,
                timeout=_cfg("DEFAULT_TIMEOUT_MS", 15000)
            )

            if not self.browser.contexts:
                return False, "浏览器未初始化完成任何上下文"

            self.context = self.browser.contexts[0]
            self.context.on("page", lambda p: self._bind_dialog_handler(p))
            for p in self.context.pages:
                self._bind_dialog_handler(p)

            if activate:
                self.bring_browser_to_front()
            return True, "成功接管 Chrome 浏览器！"
        except Exception as e:
            return False, f"连接 Chrome 失败: {str(e)}"

    @staticmethod
    def _driver_proc_alive(playwright) -> bool:
        """检测 playwright node 驱动进程是否仍存活 (无法判定时保守返回 True)"""
        pid = _get_driver_pid(playwright)
        if not pid:
            return True
        try:
            import psutil
            return psutil.pid_exists(pid)
        except Exception:
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False

    def _hard_reset_connection(self, reason: str):
        """硬重置 Playwright 连接 (仅在工作线程内调用): 杀驱动+清引用, 下次任务自动重连"""
        print(f"[BrowserManager] 硬重置 Playwright 连接: {reason}", file=sys.stderr)
        try:
            _kill_driver_proc(self.playwright)
        except Exception:
            pass
        self.playwright = None
        self.browser = None
        self.context = None

    def _bind_dialog_handler(self, page: Page):
        """自动绑定弹窗处理器，避免重复绑定与未捕获协议异常"""
        try:
            if getattr(page, "_has_dialog_bound", False):
                return
            page._has_dialog_bound = True
            page.on("dialog", lambda dialog: self._safe_handle_dialog(dialog))
        except Exception:
            pass

    @staticmethod
    def _safe_handle_dialog(dialog):
        """安全处理网页原生弹窗 (alert/confirm/prompt)"""
        try:
            dialog.accept()
        except Exception:
            try:
                dialog.dismiss()
            except Exception:
                pass

    def get_tabs(self) -> List[TabInfo]:
        """获取当前浏览器中打开的所有标签页列表"""
        return self.run_on_browser_thread(self._get_tabs_impl)

    def _get_tabs_impl(self) -> List[TabInfo]:
        if not self.context:
            ok, _ = self._connect_impl(activate=False)
            if not ok or not self.context:
                return []

        active_page = self._probe_front_active_page_impl()
        tabs: List[TabInfo] = []

        for idx, page in enumerate(self.context.pages):
            try:
                url = page.url
                try:
                    title = page.title()
                except Exception:
                    title = "加载中..."

                is_active = (active_page is not None and page == active_page)
                tabs.append(TabInfo(
                    index=idx,
                    title=title,
                    url=url,
                    page=page,
                    is_active=is_active
                ))
            except Exception:
                continue

        return tabs

    def get_active_page(self) -> Optional[Page]:
        """获取当前正在前台显示的活动标签页"""
        return self.run_on_browser_thread(self._get_active_page_impl)

    def _get_active_page_impl(self) -> Optional[Page]:
        if not self.context:
            ok, _ = self._connect_impl(activate=False)
            if not ok or not self.context:
                return None

        # 优先使用 macOS AppleScript + Hash 探针
        active_p = self._probe_front_active_page_impl()
        if active_p:
            return active_p

        # 兜底探测：页面 visibilityState
        for p in reversed(self.context.pages):
            try:
                state = p.evaluate("() => document.visibilityState")
                if state == "visible":
                    return p
            except Exception:
                continue

        # 再次兜底：返回最新打开的标签页
        if self.context.pages:
            return self.context.pages[-1]
        return None

    def _probe_front_active_page_impl(self) -> Optional[Page]:
        """macOS 高精度探针：通过 AppleScript 标记当前 Chrome 前台活动页签"""
        if sys.platform != "darwin":
            return None

        script = '''
        tell application "Google Chrome"
            if not (exists front window) then return ""
            set activeTab to active tab of front window
            set currentUrl to URL of activeTab
            if currentUrl starts with "chrome://" or currentUrl starts with "chrome-extension://" then return ""
            set probeToken to "agyp_" & (do shell script "date +%s%N")
            execute activeTab javascript "(() => { try { location.hash = '" & probeToken & "'; } catch(e){} })();"
            return probeToken
        end tell
        '''
        try:
            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=1.5)
            token = res.stdout.strip()
            if not token or not token.startswith("agyp_"):
                return None

            for p in self.context.pages:
                try:
                    if f"#{token}" in p.url:
                        # 恢复 hash
                        p.evaluate("() => { history.replaceState(null, null, ' '); }")
                        return p
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def open_or_focus_url(self, target_url: str) -> Optional[Page]:
        """在 Chrome 中打开目标网址或激活已有相同域名的标签页"""
        return self.run_on_browser_thread(self._open_or_focus_url_impl, target_url)

    def _open_or_focus_url_impl(self, target_url: str) -> Optional[Page]:
        if not self.context:
            ok, _ = self._connect_impl()
            if not ok or not self.context:
                return None

        norm_target = TabMatcher.normalize_url(target_url)

        # 1. 检索已有相同 URL/域名的标签页直接激活
        for p in self.context.pages:
            try:
                if TabMatcher.normalize_url(p.url) == norm_target or (target_url != "about:blank" and target_url in p.url):
                    p.bring_to_front()
                    self.bring_browser_to_front()
                    return p
            except Exception:
                continue

        # 2. 复用空白页
        for p in self.context.pages:
            try:
                if p.url in ("about:blank", "") or "newtab" in p.url:
                    self._bind_dialog_handler(p)
                    p.goto(target_url, wait_until="commit", timeout=_cfg("DEFAULT_TIMEOUT_MS", 15000))
                    p.bring_to_front()
                    self.bring_browser_to_front()
                    return p
            except Exception:
                continue

        # 3. 新建标签页直达
        try:
            new_p = self.context.new_page()
            self._bind_dialog_handler(new_p)
            new_p.goto(target_url, wait_until="commit", timeout=_cfg("DEFAULT_TIMEOUT_MS", 15000))
            new_p.bring_to_front()
            self.bring_browser_to_front()
            return new_p
        except Exception:
            return None

    def bring_browser_to_front(self):
        """将 Chrome 浏览器窗口唤起并置顶到操作系统前台"""
        try:
            if sys.platform == "darwin":
                subprocess.run(
                    ["osascript", "-e", 'tell application "Google Chrome" to activate'],
                    capture_output=True, timeout=2.0
                )
            elif sys.platform == "win32":
                pass
        except Exception:
            pass

    def close(self):
        """关闭 Playwright 连接与后台调度线程"""
        try:
            self._task_queue.put(None)
            if self.browser:
                self.browser.close()
            if self.playwright:
                _unregister_driver_pid(self.playwright)
                self.playwright.stop()
        except Exception:
            pass

    def hard_reset(self):
        """工作线程卡死时的暴力恢复: 杀掉 Playwright Node 驱动进程并重建调度线程"""
        old_pw = self.playwright
        old_queue = self._task_queue
        self.playwright = None
        self.browser = None
        self.context = None
        if old_pw is not None:
            _kill_driver_proc(old_pw)
        try:
            old_queue.put(None)  # 老线程执行完卡死任务(抛错)后自行退出
        except Exception:
            pass
        self._task_queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="BrowserWorkerThread-reset"
        )
        self._thread.start()

    def is_healthy(self, timeout: float = 5.0) -> bool:
        """探测调度线程是否还能响应任务 (卡死返回 False)"""
        try:
            self.run_on_browser_thread(lambda: True, timeout=timeout)
            return True
        except Exception:
            return False
