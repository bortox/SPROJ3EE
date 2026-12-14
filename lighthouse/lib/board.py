import gc
import os
import sys
import esp32
from asyncio import sleep_ms
from machine import I2C, Pin, const, unique_id
from neopixel import NeoPixel # Onboard RGB led


# Identifier for HW
def get_machine() -> str:
    return os.uname().machine


def get_firmware() -> str:
    return sys.version.split(";")[0]


def get_chip_id() -> str:
    return unique_id().hex()


def get_idf_heap_data() -> list:
    if hasattr(esp32, "idf_heap_info"):
        return esp32.idf_heap_info(esp32.HEAP_DATA)
    return []


class Board:
    DEFAULT_I2C_ID = const(0)
    DEFAULT_SDA = const(8)
    DEFAULT_SCL = const(9)
    DEFAULT_FREQ = const(100000)
    ONBOARD_LED = const(48)

    def __init__(self, i2c: I2C = None, led_pin : int = ONBOARD_LED) -> None:
        self.i2c = i2c or I2C(
            self.DEFAULT_I2C_ID,
            scl=Pin(self.DEFAULT_SCL),
            sda=Pin(self.DEFAULT_SDA),
            freq=self.DEFAULT_FREQ,
        )
        self._led = NeoPixel(Pin(led_pin), 1)
        self.clear_led()

    # Temperature sensor

    def get_temp(self):
        if hasattr(esp32, "mcu_temperature"):
            return round(esp32.mcu_temperature(), 1)
        return None

    # Memory & flash primitives

    def get_ram_kb(self) -> tuple:
        gc.collect()
        free = gc.mem_free()
        total = free + gc.mem_alloc()
        return round(free / 1024, 1), round(total / 1024, 1)

    # Return tuple of free and total kb
    def get_flash_kb(self, path: str = "/") -> tuple:
        st = os.statvfs(path)
        free_kb = (st[0] * st[2]) // 1024 # Total number blocks * free // 1024
        total_kb = (st[0] * (st[2] + st[3])) // 1024 # Total blocks * (free + written) / 1024
        return free_kb, total_kb

    def scan_i2c(self) -> list:
        return self.i2c.scan() # List of 7bit addresses


    def set_led(self, r: int, g: int, b: int) -> None:
        self._led[0] = (r, g, b)
        self._led.write()

    def clear_led(self) -> None:
        self.set_led(0, 0, 0)

    async def test_led(self, delay_ms: int = 250, brightness: int = 32) -> None:
        """Cycle Red -> Green -> Blue -> Off to verify the WS2812 RGB LED."""
        for color in ((brightness, 0, 0), (0, brightness, 0), (0, 0, brightness)):
            self.set_led(*color)
            await sleep_ms(delay_ms)
        self.clear_led()

