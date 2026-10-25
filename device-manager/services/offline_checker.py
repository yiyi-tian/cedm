import asyncio
from services.device_service import DeviceService
from storage.redis_client import RedisClient

CHECK_INTERVAL = 5


async def offline_checker(app):
    print("🚀 offline checker started")

    r = RedisClient.get()

    try:
        while not app.ctx.stop_event.is_set():

            try:
                device_ids = await r.smembers("online_devices")
            except Exception as e:
                print(f"❌ Redis error: {e}")
                await asyncio.sleep(2)
                continue

            for device_id in device_ids:
                try:
                    key = f"device:{device_id}:heartbeat"

                    exists = await r.exists(key)

                    if not exists:
                        print(f"⚠️ Device {device_id} offline")

                        await DeviceService.change_status(
                            device_id,
                            "OFFLINE",
                            reason="heartbeat timeout"
                        )

                        await r.srem("online_devices", device_id)

                except Exception as e:
                    print(f"❌ offline check error: {e}")

            try:
                await asyncio.wait_for(
                    app.ctx.stop_event.wait(),
                    timeout=CHECK_INTERVAL
                )
            except asyncio.TimeoutError:
                pass

    except asyncio.CancelledError:
        print("⚠️ Offline checker force cancelled")

    finally:
        print("✅ Offline checker stopped")