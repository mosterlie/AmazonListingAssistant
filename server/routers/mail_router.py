"""
邮箱收件 API (IMAP)

页面/脚本可通过这些接口拉取指定邮箱的邮件:
  GET  /api/mail/config            当前配置 (授权码打码)
  POST /api/mail/config            保存配置 (管理员)
  POST /api/mail/test              连接测试 (文件夹 / 邮件数)
  GET  /api/mail/messages          邮件列表 (按 UID 倒序)
  GET  /api/mail/messages/{uid}    单封正文 + 附件名
"""
from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from server.database import get_setting
from server.dependencies import get_current_user, require_admin_user
from server.services.mail_fetch_service import MailFetchService
from server.services.sync_login_service import sync_activity_dep

router = APIRouter(prefix="/api/mail", tags=["邮箱收件"])


@router.get("/config", summary="邮箱收件配置 (授权码打码)")
def get_mail_config(user: dict = Depends(get_current_user)):
    from server.services.local_mail_service import LocalMailService
    raw = MailFetchService.get_config()
    cfg = MailFetchService.mask_config(raw)
    lcfg = LocalMailService.get_config()
    st = LocalMailService.status(raw.get("user") or "")
    cfg["local"] = {"enabled": lcfg["enabled"], "db_path": lcfg["db_path"],
                    "detected": st.get("path", ""), "ok": bool(st.get("ok")),
                    "total": st.get("total", 0), "error": st.get("error", "")}
    from server.services.mail_ingest_service import MailIngestService
    cfg["sync"] = MailIngestService.get_sync_config()
    cfg["sync"]["last"] = get_setting("mail_sync_last") or {}
    return {"code": 0, "msg": "success", "data": cfg}


@router.post("/config", summary="保存邮箱收件配置 (管理员)")
def save_mail_config(payload: Dict[str, Any] = Body(...),
                     user: dict = Depends(require_admin_user)):
    from server.services.local_mail_service import LocalMailService
    from server.services.mail_ingest_service import MailIngestService
    data = dict(payload or {})
    local = data.pop("local", None)
    sync = data.pop("sync", None)
    cfg = MailFetchService.save_config(data)
    if isinstance(sync, dict):
        MailIngestService.save_sync_config(sync)
        cfg["sync"] = MailIngestService.get_sync_config()
    if isinstance(local, dict):
        LocalMailService.save_config(local)
        raw = MailFetchService.get_config()
        st = LocalMailService.status(raw.get("user") or "")
        cfg["local"] = {"enabled": LocalMailService.get_config()["enabled"],
                        "db_path": LocalMailService.get_config()["db_path"],
                        "detected": st.get("path", ""), "ok": bool(st.get("ok")),
                        "total": st.get("total", 0), "error": st.get("error", "")}
    return {"code": 0, "msg": "配置已保存", "data": cfg}


@router.post("/test", summary="邮箱连接测试 (IMAP 登录 + 文件夹列表)")
def test_mail(user: dict = Depends(get_current_user)):
    data = MailFetchService.test()
    return {"code": 0 if data.get("ok") else 1,
            "msg": "连接成功" if data.get("ok") else (data.get("error") or "连接失败"),
            "data": data}


@router.post("/test-senders", summary="测试「仅获取指定发件人」配置 (拉最近几封看是否命中)")
def test_mail_senders(limit: int = Query(5, ge=1, le=20),
                      user: dict = Depends(get_current_user)):
    data = MailFetchService.test_senders(limit=limit)
    return {"code": 0 if data.get("ok") else 1,
            "msg": "命中 %s 封" % data.get("matched") if data.get("ok")
                   else (data.get("error") or data.get("note") or "未命中"),
            "data": data}


@router.get("/sync/status", summary="邮件自动同步状态 (配置 + 上次结果)")
def mail_sync_status(user: dict = Depends(get_current_user)):
    from server.services.mail_ingest_service import MailIngestService
    return {"code": 0, "msg": "success", "data": MailIngestService.get_status()}


@router.post("/ingest", summary="抓取指定发件人邮件并结构化落库")
def ingest_mail(limit: int = Query(200, ge=1, le=500),
                with_local: bool = Query(True, description="是否同时读取本地缓存历史邮件"),
                force: bool = Query(False, description="true=已存在的邮件也重新解析覆盖"),
                task_id: str = Query("", max_length=64, description="同步任务日志 id"),
                user: dict = Depends(get_current_user),
                _sync_act=Depends(sync_activity_dep)):
    from server.services.mail_ingest_service import MailIngestService
    from server.services import sync_log_service as sl

    def log(m: str) -> None:
        if task_id:
            sl.add_log(task_id, m)

    log("⑤ 同步邮件：抓取指定发件人邮件并解析落库…")
    data = MailIngestService.run(limit=limit, with_local=with_local, force=force)
    if not data.get("ok"):
        log(f"⑤ 邮件同步失败：{str(data.get('error') or '未知错误')[:160]}")
        return {"code": 1, "msg": data.get("error") or "同步失败", "data": data}
    msg = (f"同步完成: 新增 {data.get('inserted', 0)} 封"
           f"（服务器 {((data.get('imap') or {}).get('inserted')) or 0} / "
           f"本地 {((data.get('local') or {}).get('inserted')) or 0}），"
           f"跳过已存在 {data.get('skipped', 0)} 封")
    log(f"⑤ 邮件同步完成：新增 {data.get('inserted', 0)} 封，跳过 {data.get('skipped', 0)} 封")
    return {"code": 0, "msg": msg, "data": data}


@router.get("/orders", summary="邮件订单列表 (已落库, 结构化查询)")
def list_mail_orders(page: int = Query(1, ge=1),
                     page_size: int = Query(20, ge=1, le=200),
                     keyword: str = Query("", max_length=120),
                     sender: str = Query("", max_length=120),
                     sku: str = Query("", max_length=120),
                     order_sn: str = Query("", max_length=60),
                     date_from: str = Query("", max_length=20),
                     date_to: str = Query("", max_length=20),
                     user: dict = Depends(get_current_user)):
    from server.services.mail_ingest_service import MailIngestService
    data = MailIngestService.list(page=page, page_size=page_size, keyword=keyword,
                                  sender=sender, sku=sku, order_sn=order_sn,
                                  date_from=date_from, date_to=date_to)
    return {"code": 0, "msg": "success", "data": data}


@router.post("/backfill-orders", summary="按已落库邮件回填订单收益/税费/积分/佣金")
def mail_backfill_orders(user: dict = Depends(get_current_user)):
    from server.services.mail_ingest_service import MailIngestService
    data = MailIngestService.backfill_orders()
    return {"code": 0, "msg": f"已回填 {data['orders_updated']} 个订单", "data": data}


@router.get("/by-order/{order_sn}", summary="按订单号查关联邮件 (订单详情联动)")
def mail_by_order(order_sn: str, user: dict = Depends(get_current_user)):
    from server.services.mail_ingest_service import MailIngestService
    return {"code": 0, "msg": "success", "data": MailIngestService.by_order(order_sn)}


@router.get("/orders/{msg_id}", summary="邮件订单详情 (含正文)")
def get_mail_order(msg_id: int, user: dict = Depends(get_current_user)):
    from server.services.mail_ingest_service import MailIngestService
    try:
        data = MailIngestService.get(msg_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"code": 0, "msg": "success", "data": data}


@router.get("/local/status", summary="本地邮件库 (网易邮箱大师) 状态")
def local_mail_status(user: dict = Depends(get_current_user)):
    from server.services.local_mail_service import LocalMailService
    cfg = MailFetchService.get_config()
    return {"code": 0, "msg": "success",
            "data": LocalMailService.status(cfg.get("user") or "")}


@router.get("/local/messages", summary="从本地邮件库拉取邮件 (服务器已清理的旧邮件)")
def local_mail_messages(limit: int = Query(20, ge=1, le=200),
                        mailbox: str = Query("收件箱", max_length=60),
                        keyword: str = Query("", max_length=120),
                        since: str = Query("", max_length=20, description="起始日期 YYYY-MM-DD"),
                        senders: bool = Query(True, description="true=应用设置里的发件人过滤"),
                        user: dict = Depends(get_current_user)):
    from server.services.local_mail_service import LocalMailService
    cfg = MailFetchService.get_config()
    try:
        data = LocalMailService.list_messages(
            limit=limit, mailbox=mailbox, keyword=keyword,
            senders=(cfg.get("senders") or []) if senders else [],
            since=since, account=cfg.get("user") or "")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"读取失败: {exc}")
    return {"code": 0, "msg": "success", "data": data}


@router.get("/messages", summary="拉取邮件列表 (按 UID 倒序)")
def list_mail_messages(limit: int = Query(20, ge=1, le=100),
                       mailbox: str = Query("", max_length=120, description="文件夹原始名, 空=配置的默认"),
                       keyword: str = Query("", max_length=120, description="按主题/发件人模糊搜索"),
                       unseen_only: bool = Query(False, description="只看未读"),
                       user: dict = Depends(get_current_user)):
    try:
        data = MailFetchService.list_messages(limit=limit, mailbox=mailbox,
                                              keyword=keyword, unseen_only=unseen_only)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"拉取失败: {exc}")
    return {"code": 0, "msg": "success", "data": data}


@router.get("/messages/{uid}", summary="查看单封邮件 (正文 + 附件名)")
def get_mail_message(uid: str, mailbox: str = Query("", max_length=120),
                     user: dict = Depends(get_current_user)):
    try:
        data = MailFetchService.get_message(uid, mailbox=mailbox)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"读取失败: {exc}")
    return {"code": 0, "msg": "success", "data": data}
