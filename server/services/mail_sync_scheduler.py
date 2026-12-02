"""
邮件自动同步 - 独立调度器

每 60s 心跳, 到期 (默认每日 02:30) 自动抓取「指定发件人」近 20 天的邮件, 解析后只落库新邮件。
到期判定与执行逻辑见 MailIngestService.maybe_trigger_scheduled / run。
"""
import asyncio

from server.services import mail_ingest_service


async def mail_sync_scheduler():
    while True:
        try:
            triggered = await asyncio.to_thread(
                mail_ingest_service.MailIngestService.maybe_trigger_scheduled)
            if triggered:
                print("⏰ 邮件自动同步已触发 (近 20 天)")
        except Exception as e:
            print(f"⚠️ 邮件自动同步心跳异常: {e}")
        await asyncio.sleep(60)


def start_mail_sync_scheduler() -> asyncio.Task:
    return asyncio.create_task(mail_sync_scheduler())
