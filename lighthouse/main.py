import asyncio

from default_values import RADAR_LOOP_MS
from system import LighthouseSystem
from web import start_web_server
from wifi import create_network, start_captive_dns


async def _loop(interval_ms: int, fn, sys, name: str, await_result: bool = False) -> None:
    code = f"LOOP_{name.upper()}"
    while True:
        try:
            result = fn()
            if await_result:
                await result
            sys.fault(code, False, "ERROR", "", None)
        except Exception as exc:
            sys.fault(code, True, "ERROR", f"{name}: {exc}", name)
        await asyncio.sleep_ms(interval_ms)


async def _main() -> None:
    ap, sta, ntp_synced, ntp_err = create_network()
    sys = LighthouseSystem(ap=ap, sta=sta, ntp_synced=ntp_synced, ntp_err=ntp_err)
    await start_web_server(sys, port=80)
    async def _dns_task():
        try:
            await start_captive_dns()
        except OSError as exc:
            print("Captive DNS unavailable:", exc)
    asyncio.create_task(_dns_task())

    await asyncio.gather(
        _loop(RADAR_LOOP_MS, lambda: (sys.tick_radar(), sys.poll_emitter()), sys, "radar_emitter"),
        _loop(500, lambda: (sys.poll_env(), sys.lcd_ui.render(sys)), sys, "env_lcd"),
        _loop(5000, sys.poll_board_and_wifi, sys, "board_wifi"),
        _loop(120000, lambda: sys.root.flush_all_async(force=True), sys, "flush_all", await_result=True),
    )


def run() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    run()
