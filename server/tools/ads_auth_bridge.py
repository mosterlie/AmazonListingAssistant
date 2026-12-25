# -*- coding: utf-8 -*-
"""adsAutoAna 登录态桥接脚本 (由 browser_toolkit 的同步流程以子进程方式调用)

为什么用子进程: adsAutoAna 与 browser_toolkit 各有一个顶层 `config.py`, 在同一个
Python 进程里直接 import adsAutoAna 的 backend.* 会命中错误的 config 模块。
子进程以 adsAutoAna 目录为工作目录运行, 复用它现成的「系统管理 → 登陆账号配置」
自动化任务逻辑:

  login  强制全新打开登录页 (fresh=True: 清旧 Cookie/缓存/站点存储 + 关旧标签 +
         新标签绕过 Service Worker/缓存打开带 _fresh 参数的登录页, 校验无旧会话残留)
         → 模拟登录赛狐/店小秘(OCR 验证码, 不接受"已登录"旧会话)
         → 同步登录态 (直接调用 adsAutoAna auth_flow.sync_login_states:
           赛狐 → adsAutoAna/data/cookies.json,
           店小秘 → ERP system_settings.dxm_http_accounts) → 设为默认账号
  logout 调用两站退出接口, 清理浏览器与本地保存的登录态（含清空旧单值键）

调用方式 (stdin 传 JSON 参数, stdout 最后一行输出 JSON 结果):
  python ads_auth_bridge.py login   <<< '{"sellfox_user":..., "label":...}'
  python ads_auth_bridge.py logout
"""
import json
import os
import sys
import time
from typing import Any, Dict, List


SITES = ("sellfox", "dianxiaomi")
SITE_LABELS = {"sellfox": "赛狐", "dianxiaomi": "店小秘"}


def _set_site_title(open_res: Dict[str, Any]) -> Dict[str, Any]:
    """仅保留打开登录页结果中的关键验证字段 (fresh / 清理数量 / 标签关闭)"""
    sites = {}
    for site, info in (open_res.get("sites") or {}).items():
        if isinstance(info, dict):
            sites[site] = {"login_form_ready": bool(info.get("login_form_ready"))}
    return {
        "ok": bool(open_res.get("ok")),
        "fresh": bool(open_res.get("fresh")),
        "browser_started": bool(open_res.get("browser_started")),
        "cookies_cleared": int(open_res.get("cookies_cleared") or 0),
        "tabs_closed": int(open_res.get("tabs_closed") or 0),
        "sites": sites,
    }


def _old_session_sites() -> List[str]:
    """检查调试 Chrome 中是否仍残留两站的登录会话 Cookie (强制全新登录校验)"""
    from backend.cookies import has_session, sync_sites_from_browser

    sites, _ua, _exp = sync_sites_from_browser()
    return [site for site in SITES
            if has_session(site, sites.get(site) or {})]


def _open_fresh_pages(auth_flow) -> tuple:
    """强制全新登录: 清旧 Cookie/缓存/站点存储 + 关旧标签 + 新标签打开登录页

    与 adsAutoAna 最新 auth_flow.open_login_pages(fresh=True) 保持一致;
    打开后再校验一次没有残留会话 Cookie, 有残留则重清一次, 仍残留则拒绝继续。
    返回 (open_res, error_message)。
    """
    try:
        open_res = auth_flow.open_login_pages(fresh=True)
    except Exception as exc:        # noqa: BLE001
        return {}, f"打开登录页失败: {type(exc).__name__}: {str(exc)[:240]}"
    if not open_res.get("fresh"):
        return open_res, "打开登录页未处于强制全新登录(fresh)模式"
    result = {"open": _set_site_title(open_res)}
    leftovers = _old_session_sites()
    if leftovers:
        # 仍有旧登录态残留: 再按最新逻辑强制清一次并重开全新登录页
        try:
            open_retry = auth_flow.open_login_pages(fresh=True)
        except Exception as exc:    # noqa: BLE001
            return result, f"清理旧登录态失败: {type(exc).__name__}: {str(exc)[:240]}"
        result["open_retry"] = _set_site_title(open_retry)
        result["old_session_retry"] = True
        leftovers = _old_session_sites()
        if leftovers:
            names = "、".join({"sellfox": "赛狐", "dianxiaomi": "店小秘"}[s]
                              for s in leftovers)
            return result, f"强制全新登录失败：仍残留旧登录态（{names}），已中止"
    return result, ""


def _cleanup_partial(auth_flow, logged: List[str],
                     synced_keys: Dict[str, str]) -> Dict[str, Any]:
    """登录流程未全部成功时, 只清理本次产生的登录态 (不碰原有已保存账号)

    已同步保存的站点: 用本次新账号 key 调退出接口并删除该账号;
    仅登录成功但未保存的站点: 只清浏览器侧 cookie, 不调退出接口/不删库。
    """
    cleanup: Dict[str, Any] = {}
    for site in SITES:
        if site in synced_keys:
            try:
                cleanup[site] = auth_flow.logout_site(
                    site, clear_browser=True, key=synced_keys[site], forget=True)
            except Exception as exc:    # noqa: BLE001
                try:
                    auth_flow._clear_browser_site(site)
                except Exception:       # noqa: BLE001
                    pass
                cleanup[site] = {"ok": False,
                                 "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        elif site in logged:
            try:
                auth_flow._clear_browser_site(site)
                cleanup[site] = {"ok": True,
                                 "message": "未保存登录态，仅清理浏览器侧登录"}
            except Exception as exc:    # noqa: BLE001
                cleanup[site] = {"ok": False, "error": str(exc)[:200]}
    return cleanup


def _clear_browser(auth_flow) -> Dict[str, Any]:
    """只清理浏览器侧两站登录态 (异常中断时兜底, 不动库中已保存账号)"""
    out: Dict[str, Any] = {}
    for site in SITES:
        try:
            auth_flow._clear_browser_site(site)
            out[site] = {"ok": True, "message": "已清理浏览器侧登录态"}
        except Exception as exc:        # noqa: BLE001
            out[site] = {"ok": False, "error": str(exc)[:200]}
    return {"ok": all(v.get("ok") for v in out.values()), "sites": out}


def _refresh_login_tab(auth_flow, site: str) -> None:
    """重新加载单个站点登录页 (清本站 Cookie + 带 fresh 参数重开)

    用于强制全新打开后出现验证码图片未加载等瞬时异常时重试该站,
    不影响另一站已经完成的登录。
    """
    tab = auth_flow._find_tab(site)
    if not tab:
        tab = auth_flow._new_tab("about:blank")
    with auth_flow._Page(tab["webSocketDebuggerUrl"]) as page:
        page.send("Network.enable")
        try:
            cookies = page.send("Network.getAllCookies").get("cookies") or []
            for ck in cookies:
                dom = str(ck.get("domain") or "")
                if auth_flow.SITE_DOMAINS[site] in dom:
                    try:
                        page.send("Network.deleteCookies", {
                            "name": ck.get("name"), "domain": dom,
                            "path": ck.get("path") or "/",
                        })
                    except Exception:       # noqa: BLE001
                        pass
        except Exception:               # noqa: BLE001
            pass
        sep = "&" if "?" in auth_flow.LOGIN_URLS[site] else "?"
        page.goto(f"{auth_flow.LOGIN_URLS[site]}{sep}_fresh={int(time.time() * 1000)}")
    auth_flow._wait_login_ready(site, timeout=20)


def _login_site_fresh(auth_flow, site: str, account: str, password: str,
                      retries: int = 2) -> Dict[str, Any]:
    """强制全新登录单个站点

    - 若页面仍是已登录状态(already) → 判为旧登录态未清除, 不接受
    - 验证码图片未加载/登录页未就绪/表单填写失败等页面级瞬时异常 → 刷新该站登录页重试
    """
    last: Dict[str, Any] = {}
    for attempt in range(1, max(1, int(retries)) + 1):
        try:
            res = auth_flow.login_site(site, account, password)
        except Exception as exc:        # noqa: BLE001
            res = {"ok": False,
                   "error": f"{type(exc).__name__}: {str(exc)[:240]}"}
        if res.get("ok"):
            if res.get("already"):
                # 强制全新登录: 不接受用旧会话直接判为已登录
                return {"ok": False, "already": True,
                        "error": "仍处于已登录状态（疑似旧登录态未清除），已中止"}
            if attempt > 1:
                res["retry"] = attempt
            return res
        last = res
        err = str(res.get("error") or "")
        transient = any(k in err for k in ("验证码", "登录页未就绪",
                                           "未找到对应标签页", "填写登录表单失败"))
        if attempt < retries and transient:
            try:
                _refresh_login_tab(auth_flow, site)
            except Exception as exc:    # noqa: BLE001
                res["refresh_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
                last = res
            continue
        break
    return last


def _progress(msg: str) -> None:
    """向父进程输出可读进度 (stderr, 父进程转写同步任务日志)"""
    try:
        print(f"@@PROGRESS {msg}", file=sys.stderr, flush=True)
    except Exception:      # noqa: BLE001
        pass


def do_login(payload: Dict[str, Any]) -> Dict[str, Any]:
    from backend import auth_flow
    from backend.cookies import set_default_account

    label = str(payload.get("label") or "").strip()[:40]
    creds = {
        "sellfox": (str(payload.get("sellfox_user") or ""),
                    str(payload.get("sellfox_pass") or "")),
        "dianxiaomi": (str(payload.get("dxm_user") or ""),
                       str(payload.get("dxm_pass") or "")),
    }
    result: Dict[str, Any] = {"ok": False, "steps": {}}
    _progress("打开两站登录页并清理旧登录态…")
    fresh_info, open_err = _open_fresh_pages(auth_flow)
    for key in ("open", "open_retry"):
        if fresh_info.get(key):
            result["steps"][key] = fresh_info[key]
    if fresh_info.get("old_session_retry"):
        result["steps"]["old_session_retry"] = True
    if open_err:
        _progress(f"打开登录页失败：{str(open_err)[:100]}")
        result["error"] = open_err
        return result
    _progress("全新登录页已就绪，开始依次登录赛狐 / 店小秘…")

    login_res: Dict[str, Any] = {}
    for site, (account, password) in creds.items():
        sname = SITE_LABELS.get(site, site)
        if not account or not password:
            login_res[site] = {"ok": False, "error": "账号或密码为空"}
            _progress(f"{sname} 账号或密码为空，跳过")
            continue
        _progress(f"正在登录{sname}（{account}）…")
        r = _login_site_fresh(auth_flow, site, account, password)
        login_res[site] = r
        if (r or {}).get("ok"):
            _progress(f"{sname} 登录成功")
        else:
            _progress(f"{sname} 登录失败：{str((r or {}).get('error') or '')[:100]}")
    result["steps"]["login"] = login_res

    logged = [s for s in SITES if (login_res.get(s) or {}).get("ok")]
    if not logged:
        result["steps"]["sync"] = {"saved": False, "sites": [],
                                   "error": "两站均未登录成功"}
        return result

    _progress("同步两站登录态到本地…")
    try:
        # 直接用 adsAutoAna 的「同步登录态」实现, 跟随其规则更新
        sync_res = auth_flow.sync_login_states(label)
    except Exception as exc:        # noqa: BLE001
        sync_res = {"saved": False, "sites": [],
                    "error": f"{type(exc).__name__}: {str(exc)[:240]}"}
    result["steps"]["sync"] = sync_res

    synced: List[str] = []
    synced_keys: Dict[str, str] = {}
    for item in sync_res.get("sites") or []:
        site = str(item.get("key") or "")
        acc_key = str((item.get("account") or {}).get("key") or "")
        if item.get("saved") and site in logged and acc_key:
            synced_keys[site] = acc_key
            try:
                set_default_account(site, acc_key)
                synced.append(site)
            except Exception as exc:    # noqa: BLE001
                item["set_default_error"] = str(exc)
    result["synced_sites"] = synced
    both_login = all((login_res.get(s) or {}).get("ok") for s in SITES)
    result["ok"] = bool(both_login and set(synced) == set(SITES))
    _progress("登录与同步登录态完成" if result["ok"] else "登录未完全成功，正在清理…")
    if not result["ok"]:
        # 未完全成功: 只清理本次新产生的登录态, 避免残留本次登录或误删既有账号
        result["cleanup"] = _cleanup_partial(auth_flow, logged, synced_keys)
    return result


def _probe_saved_site(auth_flow, ck, site: str) -> Dict[str, Any]:
    """检查本地已保存默认账号的登录态是否仍有效 (调站点账号接口验证)"""
    acc = ck.get_default_account(site) or {}
    cookies = acc.get("cookies") or {}
    info = {"label": SITE_LABELS[site], "has_cookie": bool(cookies),
            "account_key": acc.get("key") or "",
            "account_label": acc.get("label") or "",
            "ok": False, "account": "", "source": "saved", "error": ""}
    if not cookies:
        info["error"] = "未保存登录态"
        return info
    try:
        label = auth_flow._probe_account_label(site, cookies, acc.get("ua") or "")
    except Exception as exc:        # noqa: BLE001
        label = ""
        info["error"] = f"{type(exc).__name__}: {exc}"[:160]
    if label:
        info["ok"] = True
        info["account"] = label
    else:
        info["error"] = info["error"] or "登录态已失效"
    return info


def do_check() -> Dict[str, Any]:
    """检查当前登录态: 已保存 Cookie 有效性; 若无效且 9222 浏览器已登录则顺便同步保存

    不启动浏览器、不清任何 Cookie; 仅只读探测。返回两站登录态是否有效。
    """
    from backend import auth_flow
    from backend import cookies as ck

    sites = {site: _probe_saved_site(auth_flow, ck, site) for site in SITES}
    browser_checked = False
    synced_from_browser: List[str] = []
    if not all(info.get("ok") for info in sites.values()):
        try:
            import config as _ads_cfg
            from backend.amazon import cdp_alive
            if cdp_alive(_ads_cfg.CDP_URL, timeout=1.5):
                browser_checked = True
                bcookies, bua, bexp = ck.sync_sites_from_browser()
                missing = [s for s in SITES if not sites[s].get("ok")]
                browser_ok: Dict[str, Dict[str, Any]] = {}
                for site in missing:
                    cookies = bcookies.get(site) or {}
                    if not ck.has_session(site, cookies):
                        continue
                    try:
                        label = auth_flow._probe_account_label(site, cookies, bua or "")
                    except Exception:   # noqa: BLE001
                        label = ""
                    if label:
                        browser_ok[site] = {"account": label, "cookies": cookies}
                if missing and all(s in browser_ok for s in missing):
                    # 浏览器里两站都已登录: 只把浏览器里有效的缺失站点保存并设为默认, 无需重新登录
                    for site in missing:
                        cookies = browser_ok[site]["cookies"]
                        name = str(browser_ok[site].get("account") or "")
                        try:
                            acc = ck.upsert_account(
                                site, cookies, name, bua or "", dedupe_label=True,
                                expires_at=(bexp or {}).get(site, ""))
                        except Exception as exc:    # noqa: BLE001
                            sites[site]["browser_error"] = str(exc)[:160]
                            continue
                        if acc.get("error"):
                            sites[site]["browser_error"] = str(acc.get("error"))[:160]
                            continue
                        key = str(acc.get("key") or "")
                        if key:
                            try:
                                ck.set_default_account(site, key)
                            except Exception:   # noqa: BLE001
                                pass
                        sites[site] = {
                            "label": SITE_LABELS[site], "has_cookie": True,
                            "account_key": key,
                            "account_label": str(acc.get("label") or ""),
                            "ok": True,
                            "account": browser_ok[site]["account"],
                            "source": "browser_synced", "error": "",
                        }
                        synced_from_browser.append(site)
        except Exception as exc:        # noqa: BLE001
            return {"ok": False, "sites": sites, "browser_checked": browser_checked,
                    "synced_from_browser": synced_from_browser,
                    "error": f"检查浏览器登录态失败: {type(exc).__name__}: {exc}"[:240]}
    ok = all(bool(info.get("ok")) for info in sites.values())
    return {"ok": ok, "sites": sites, "browser_checked": browser_checked,
            "synced_from_browser": synced_from_browser, "error": ""}


def do_clear() -> Dict[str, Any]:
    from backend import auth_flow
    return _clear_browser(auth_flow)


def do_logout() -> Dict[str, Any]:
    from backend import auth_flow

    res: Dict[str, Any] = {"ok": True, "sites": {}}
    for site in SITES:
        try:
            r = auth_flow.logout_site(site, clear_browser=True, forget=True)
            res["sites"][site] = r
            if not r.get("ok"):
                res["ok"] = False
        except Exception as exc:    # noqa: BLE001
            msg = str(exc)
            if "没有已保存的登录态" in msg:
                res["sites"][site] = {"ok": True, "skipped": True,
                                      "message": "无已保存登录态，跳过退出"}
            else:
                res["sites"][site] = {"ok": False,
                                      "error": f"{type(exc).__name__}: {msg[:240]}"}
                res["ok"] = False
    return res


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    raw = ""
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read()
    except Exception:               # noqa: BLE001
        raw = ""
    try:
        payload = json.loads(raw or "{}")
    except Exception:               # noqa: BLE001
        payload = {}

    ads_dir = os.path.abspath(os.environ.get("ADS_AUTOANA_DIR") or os.getcwd())
    script_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != script_dir]
    if ads_dir not in sys.path:
        sys.path.insert(0, ads_dir)

    if not os.path.isfile(os.path.join(ads_dir, "backend", "auth_flow.py")):
        out: Dict[str, Any] = {"ok": False,
                               "error": f"工作目录不是 adsAutoAna 项目: {ads_dir}"}
    elif action == "login":
        out = do_login(payload)
    elif action == "logout":
        out = do_logout()
    elif action == "check":
        out = do_check()
    elif action == "clear":
        out = do_clear()
    else:
        out = {"ok": False, "error": f"未知动作: {action}"}

    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
