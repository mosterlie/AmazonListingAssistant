"""
每日自动发货 - 独立调度器
后台心跳协程, 每 60s 检查一次: 开关开启 + 到达设定时间 (默认每天 20:30) + 今天未执行 →
后台线程执行自动发货 (待发货且剩余发货时间 <= 5 小时的订单逐单发货并记录日志)。
到期判定与执行逻辑见 AutoShipService.maybe_trigger_scheduled / run_once。
"""
import asyncio

from server.services import auto_ship_service


async def auto_ship_scheduler():
    while True:
        try:
            triggered = await asyncio.to_thread(
                auto_ship_service.AutoShipService.maybe_trigger_scheduled)
            if triggered:
                print("⏰ 每日自动发货任务已触发 (默认 20:30)")
        except Exception as e:
            print(f"⚠️ 每日自动发货调度心跳异常: {e}")
        await asyncio.sleep(60)


def start_auto_ship_scheduler() -> asyncio.Task:
    return asyncio.create_task(auto_ship_scheduler())
